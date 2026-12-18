#!/usr/bin/env python3
"""Score peaks from one shared valley forecast.

Per-peak Open-Meteo calls were slow, rate-limited, and meteorologically
wrong: summit temperature was treated as valley air. This job fetches the
valley-anchor set once and writes rules-v4 rows for the map.
"""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from ml.clients.open_meteo import OpenMeteoClient
from ml.db import fetch_all, upsert_predictions
from ml.inversion import _api  # noqa: F401
from services.anchors import VALLEY_ANCHORS
from services.scoring import (
    MODEL_VERSION,
    blend_valley_hours,
    confidence_for_forecast,
    harmonize_peak_forecasts,
    inversion_strength_from_prob,
    score_above_deck,
)

HOURLY_VARIABLES = (
    "temperature_2m",
    "dewpoint_2m",
    "cloud_cover_low",
    "cloud_cover_mid",
    "wind_speed_10m",
)

DB_BATCH_SIZE = 5000


def load_peaks(limit: int | None) -> list[dict]:
    query = """
        SELECT id, ST_Y(geom) AS lat, ST_X(geom) AS lon, elevation_m
        FROM peaks
        WHERE elevation_m IS NOT NULL
        ORDER BY elevation_m DESC
    """
    if limit:
        query += f" LIMIT {int(limit)}"
    return fetch_all(query)


def run(*, limit: int | None = None, forecast_days: int = 4) -> int:
    peaks = load_peaks(limit)
    if not peaks:
        print("No peaks to score.")
        return 0

    fetched_at = datetime.now(timezone.utc)
    client = OpenMeteoClient()
    print(f"Fetching {len(VALLEY_ANCHORS)} valley anchors ({forecast_days} days).")
    groups = client.fetch_forecast_batch(
        [(anchor.lat, anchor.lon) for anchor in VALLEY_ANCHORS],
        forecast_days=forecast_days,
        fetched_at=fetched_at,
        hourly_variables=list(HOURLY_VARIABLES),
    )
    if len(groups) != len(VALLEY_ANCHORS):
        raise RuntimeError(
            f"Open-Meteo returned {len(groups)} locations, expected {len(VALLEY_ANCHORS)}"
        )

    samples = []
    for anchor, snapshots in zip(VALLEY_ANCHORS, groups):
        if not snapshots:
            continue
        elevation = snapshots[0].forecast_elevation_m
        samples.append(
            SimpleNamespace(
                name=anchor.name,
                lat=anchor.lat,
                lon=anchor.lon,
                elevation_m=float(elevation) if elevation is not None else anchor.elevation_m,
                hours=snapshots,
            )
        )
    if not samples:
        raise RuntimeError("Open-Meteo returned no valley hours")

    rows: list[dict] = []
    for peak in peaks:
        surface_m, distance_km, hours = blend_valley_hours(
            float(peak["lat"]),
            float(peak["lon"]),
            float(peak["elevation_m"]),
            samples,
        )
        for hour in hours:
            scored = score_above_deck(
                elevation_m=float(peak["elevation_m"]),
                temp_c=hour.temp_c,
                dewpoint_c=hour.dewpoint_c,
                surface_elevation_m=surface_m,
                cloud_cover_low=hour.cloud_cover_low,
                cloud_cover_mid=hour.cloud_cover_mid,
                wind_ms=hour.wind_ms,
            )
            rows.append(
                {
                    "peak_id": peak["id"],
                    "valid_at": hour.valid_at,
                    "lead_hours": hour.lead_hours,
                    "above_cloud_prob": scored.probability,
                    "inversion_strength": inversion_strength_from_prob(scored.probability),
                    "estimated_cloud_base_m": scored.cloud_base_m,
                    "confidence": confidence_for_forecast(
                        hour.lead_hours,
                        known=scored.known,
                        distance_km=distance_km,
                    ),
                    "model_version": MODEL_VERSION,
                    "lat": float(peak["lat"]),
                    "lon": float(peak["lon"]),
                    "elevation_m": float(peak["elevation_m"]),
                }
            )
    harmonize_peak_forecasts(rows)
    tuples = [
        (
            row["peak_id"],
            row["valid_at"],
            row["lead_hours"],
            row["above_cloud_prob"],
            row["inversion_strength"],
            row["estimated_cloud_base_m"],
            row["confidence"],
            row["model_version"],
        )
        for row in rows
    ]

    count = 0
    for start in range(0, len(tuples), DB_BATCH_SIZE):
        count += upsert_predictions(tuples[start : start + DB_BATCH_SIZE])
    print(
        f"Scored {len(peaks)} peaks from {len(samples)} valleys, "
        f"upserted {count} predictions ({MODEL_VERSION})."
    )
    return count


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Score peaks from shared valley forecasts")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--forecast-days", type=int, default=4)
    args = parser.parse_args()
    run(limit=args.limit, forecast_days=args.forecast_days)


if __name__ == "__main__":
    main()
