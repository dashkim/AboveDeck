"""Fetch one shared valley forecast and score every peak against it."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from datetime import date, datetime, time as dt_time, timezone
from typing import Any, Sequence

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from services.anchors import VALLEY_ANCHORS, ValleyAnchor, haversine_km
from services.scoring import (
    MODEL_VERSION,
    blend_valley_hours,
    confidence_for_forecast,
    harmonize_peak_forecasts,
    inversion_strength_from_prob,
    score_above_deck,
)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
# Only the fields the scorer reads. Extra variables made each call slower
# and were thrown away.
HOURLY_VARIABLES = (
    "temperature_2m",
    "dewpoint_2m",
    "cloud_cover_low",
    "cloud_cover_mid",
    "wind_speed_10m",
)
DEFAULT_REFRESH_CAP = 200
# Today plus three mornings. Same window as the day pills.
HORIZON_DAYS = 4
# Open-Meteo returns the grid point nearest the coordinate we asked for.
_ANCHOR_MATCH_KM = 25.0
_FETCH_MAX_ATTEMPTS = 3
_FETCH_RETRY_BASE_SECONDS = 1.5
_CACHE_SECONDS = 45 * 60
UPSERT_BATCH_SIZE = 400


@dataclass(frozen=True)
class PeakLocation:
    id: int
    lat: float
    lon: float
    elevation_m: float
    prominence_m: float | None = None


@dataclass(frozen=True)
class HourSample:
    valid_at: datetime
    lead_hours: float | None
    temp_c: float | None
    dewpoint_c: float | None
    cloud_cover_low: float | None
    cloud_cover_mid: float | None
    wind_ms: float | None


@dataclass(frozen=True)
class AnchorSample:
    name: str
    lat: float
    lon: float
    elevation_m: float
    hours: tuple[HourSample, ...]


_anchor_cache: dict[date, tuple[float, tuple[AnchorSample, ...]]] = {}
_cache_lock = asyncio.Lock()


def _at(hourly: dict[str, Any], key: str, idx: int) -> float | None:
    values = hourly.get(key) or []
    if idx >= len(values):
        return None
    value = values[idx]
    return float(value) if value is not None else None


def parse_anchor_payload(
    payload: dict[str, Any],
    anchor: ValleyAnchor,
    *,
    fetched_at: datetime,
    target_date: date | None,
) -> AnchorSample:
    hourly = payload.get("hourly") or {}
    times = hourly.get("time") or []
    model_elevation = payload.get("elevation")
    elevation_m = float(model_elevation) if model_elevation is not None else anchor.elevation_m
    hours: list[HourSample] = []
    for idx, time_str in enumerate(times):
        valid_at = datetime.fromisoformat(str(time_str).replace("Z", "+00:00"))
        if valid_at.tzinfo is None:
            valid_at = valid_at.replace(tzinfo=timezone.utc)
        if target_date is not None and valid_at.date() != target_date:
            continue
        lead_hours = (valid_at - fetched_at).total_seconds() / 3600.0
        hours.append(
            HourSample(
                valid_at=valid_at,
                lead_hours=lead_hours if lead_hours >= 0 else None,
                temp_c=_at(hourly, "temperature_2m", idx),
                dewpoint_c=_at(hourly, "dewpoint_2m", idx),
                cloud_cover_low=_at(hourly, "cloud_cover_low", idx),
                cloud_cover_mid=_at(hourly, "cloud_cover_mid", idx),
                wind_ms=_at(hourly, "wind_speed_10m", idx),
            )
        )
    return AnchorSample(
        name=anchor.name,
        lat=anchor.lat,
        lon=anchor.lon,
        elevation_m=elevation_m,
        hours=tuple(hours),
    )


def parse_anchor_payloads(
    payload: Any,
    anchors: Sequence[ValleyAnchor],
    *,
    fetched_at: datetime,
    target_date: date | None,
) -> tuple[AnchorSample, ...]:
    payloads = payload if isinstance(payload, list) else [payload]
    if len(payloads) != len(anchors):
        raise httpx.HTTPError(
            f"Open-Meteo returned {len(payloads)} locations, expected {len(anchors)}"
        )
    samples = tuple(
        parse_anchor_payload(item, anchor, fetched_at=fetched_at, target_date=target_date)
        for item, anchor in zip(payloads, anchors)
    )
    usable = tuple(sample for sample in samples if sample.hours)
    if not usable:
        raise httpx.HTTPError("Open-Meteo returned no hourly valley data")
    return usable


def anchor_forecast_spec() -> dict[str, Any]:
    """Parameters the map must send to Open-Meteo so scoring matches the server."""
    return {
        "hourly": list(HOURLY_VARIABLES),
        "timezone": "UTC",
        "wind_speed_unit": "ms",
        "temperature_unit": "celsius",
        "models": "best_match",
        "horizon_days": HORIZON_DAYS,
        "anchors": [
            {
                "name": anchor.name,
                "lat": anchor.lat,
                "lon": anchor.lon,
                "elevation_m": anchor.elevation_m,
            }
            for anchor in VALLEY_ANCHORS
        ],
    }


def validate_meteo_locations(
    payload: Any,
    anchors: Sequence[ValleyAnchor] = VALLEY_ANCHORS,
) -> list[dict[str, Any]]:
    """Require one Open-Meteo object per valley, in anchor order."""
    payloads = payload if isinstance(payload, list) else [payload]
    if len(payloads) != len(anchors):
        raise ValueError(
            f"Weather payload has {len(payloads)} locations, expected {len(anchors)}"
        )
    for item, anchor in zip(payloads, anchors):
        if not isinstance(item, dict):
            raise ValueError("Weather payload locations must be objects")
        lat = item.get("latitude")
        lon = item.get("longitude")
        if lat is None or lon is None:
            raise ValueError(f"Missing coordinates for {anchor.name}")
        if haversine_km(float(lat), float(lon), anchor.lat, anchor.lon) > _ANCHOR_MATCH_KM:
            raise ValueError(f"Weather location does not match {anchor.name}")
    return list(payloads)


def slice_anchor_samples(
    samples: Sequence[AnchorSample],
    target_date: date,
) -> tuple[AnchorSample, ...]:
    sliced: list[AnchorSample] = []
    for sample in samples:
        hours = tuple(hour for hour in sample.hours if hour.valid_at.date() == target_date)
        if not hours:
            continue
        sliced.append(
            AnchorSample(
                name=sample.name,
                lat=sample.lat,
                lon=sample.lon,
                elevation_m=sample.elevation_m,
                hours=hours,
            )
        )
    return tuple(sliced)


async def _fetch_anchor_samples(
    client: httpx.AsyncClient,
    target_date: date,
    *,
    fetched_at: datetime,
) -> tuple[AnchorSample, ...]:
    params = {
        "latitude": ",".join(f"{anchor.lat:.4f}" for anchor in VALLEY_ANCHORS),
        "longitude": ",".join(f"{anchor.lon:.4f}" for anchor in VALLEY_ANCHORS),
        "hourly": ",".join(HOURLY_VARIABLES),
        "timezone": "UTC",
        "wind_speed_unit": "ms",
        "temperature_unit": "celsius",
        "start_date": target_date.isoformat(),
        "end_date": target_date.isoformat(),
        "models": "best_match",
    }
    last_error: Exception | None = None
    for attempt in range(_FETCH_MAX_ATTEMPTS):
        try:
            response = await client.get(OPEN_METEO_URL, params=params, timeout=30.0)
            if response.status_code == 429:
                retry_after = response.headers.get("Retry-After")
                delay = (
                    float(retry_after)
                    if retry_after and retry_after.isdigit()
                    else _FETCH_RETRY_BASE_SECONDS * (2**attempt)
                )
                await asyncio.sleep(delay)
                continue
            response.raise_for_status()
            return parse_anchor_payloads(
                response.json(),
                VALLEY_ANCHORS,
                fetched_at=fetched_at,
                target_date=target_date,
            )
        except httpx.HTTPStatusError as exc:
            last_error = exc
            status = exc.response.status_code if exc.response is not None else None
            if status == 429:
                await asyncio.sleep(_FETCH_RETRY_BASE_SECONDS * (2**attempt))
                continue
            raise
        except httpx.TransportError as exc:
            last_error = exc
            await asyncio.sleep(_FETCH_RETRY_BASE_SECONDS * (2**attempt))
    if last_error is not None:
        raise last_error
    raise httpx.HTTPError("Open-Meteo rate limited after retries")


async def load_anchor_samples(target_date: date, *, force: bool = False) -> tuple[AnchorSample, ...]:
    """Valley forecasts for one date, reused across map pans for a short while."""
    now = time.monotonic()
    if not force:
        cached = _anchor_cache.get(target_date)
        if cached is not None and now - cached[0] < _CACHE_SECONDS:
            return cached[1]

    async with _cache_lock:
        now = time.monotonic()
        if not force:
            cached = _anchor_cache.get(target_date)
            if cached is not None and now - cached[0] < _CACHE_SECONDS:
                return cached[1]
        fetched_at = datetime.now(timezone.utc)
        async with httpx.AsyncClient() as client:
            samples = await _fetch_anchor_samples(client, target_date, fetched_at=fetched_at)
        _anchor_cache[target_date] = (time.monotonic(), samples)
        return samples


def score_peak_hour(
    peak: PeakLocation,
    sample: AnchorSample,
    hour: HourSample,
    distance_km: float,
) -> dict[str, Any]:
    scored = score_above_deck(
        elevation_m=peak.elevation_m,
        temp_c=hour.temp_c,
        dewpoint_c=hour.dewpoint_c,
        surface_elevation_m=sample.elevation_m,
        cloud_cover_low=hour.cloud_cover_low,
        cloud_cover_mid=hour.cloud_cover_mid,
        wind_ms=hour.wind_ms,
    )
    return {
        "peak_id": peak.id,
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
    }


async def _peak_ids_scored(
    session: AsyncSession,
    peak_ids: Sequence[int],
    target_date: date,
) -> set[int]:
    if not peak_ids:
        return set()
    from models.predictions import Prediction

    start, end = day_bounds(target_date)
    result = await session.execute(
        select(Prediction.peak_id)
        .where(
            Prediction.peak_id.in_(list(peak_ids)),
            Prediction.model_version == MODEL_VERSION,
            Prediction.valid_at >= start,
            Prediction.valid_at <= end,
        )
        .distinct()
    )
    return set(result.scalars().all())


async def upsert_prediction_rows(session: AsyncSession, rows: list[dict[str, Any]]) -> int:
    if not rows:
        return 0
    from models.predictions import Prediction
    total = 0
    for start in range(0, len(rows), UPSERT_BATCH_SIZE):
        chunk = rows[start : start + UPSERT_BATCH_SIZE]
        stmt = insert(Prediction).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=["peak_id", "valid_at", "model_version"],
            set_={
                "lead_hours": stmt.excluded.lead_hours,
                "above_cloud_prob": stmt.excluded.above_cloud_prob,
                "inversion_strength": stmt.excluded.inversion_strength,
                "estimated_cloud_base_m": stmt.excluded.estimated_cloud_base_m,
                "confidence": stmt.excluded.confidence,
            },
        )
        await session.execute(stmt)
        total += len(chunk)
    await session.commit()
    return total


async def refresh_peak_forecasts(
    session: AsyncSession,
    peaks: Sequence[PeakLocation],
    target_date: date,
    *,
    max_peaks: int = DEFAULT_REFRESH_CAP,
    force: bool = False,
    samples: tuple[AnchorSample, ...] | None = None,
) -> int:
    """Score peaks from one valley-anchor forecast.

    Peaks that already have rules-v4 rows for this date are skipped unless
    ``force`` is set, so panning the map does not refetch Open-Meteo.
    ``samples`` skips the server-side fetch when the map already has the
    valley forecast.
    """
    if not peaks:
        return 0

    ordered = sorted(peaks, key=lambda peak: peak.elevation_m, reverse=True)[:max_peaks]
    if not force:
        already = await _peak_ids_scored(session, [peak.id for peak in ordered], target_date)
        ordered = [peak for peak in ordered if peak.id not in already]
        if not ordered:
            return 0

    if samples is None:
        samples = await load_anchor_samples(target_date, force=force)
    else:
        samples = slice_anchor_samples(samples, target_date)
    if not samples:
        return 0
    scored: list[dict[str, Any]] = []
    for peak in ordered:
        surface_m, distance_km, hours = blend_valley_hours(
            peak.lat,
            peak.lon,
            peak.elevation_m,
            samples,
        )
        sample = AnchorSample(
            name="blended",
            lat=peak.lat,
            lon=peak.lon,
            elevation_m=surface_m,
            hours=(),
        )
        for hour in hours:
            row = score_peak_hour(peak, sample, hour, distance_km)
            row["lat"] = peak.lat
            row["lon"] = peak.lon
            row["elevation_m"] = peak.elevation_m
            scored.append(row)
    harmonize_peak_forecasts(scored)
    for row in scored:
        row.pop("lat", None)
        row.pop("lon", None)
        row.pop("elevation_m", None)
    return await upsert_prediction_rows(session, scored)


async def refresh_peaks_from_meteo(
    session: AsyncSession,
    peaks: Sequence[PeakLocation],
    payload: Any,
    *,
    fetched_at: datetime,
    max_peaks: int = DEFAULT_REFRESH_CAP,
    force: bool = False,
) -> int:
    """Score every day in a browser-fetched Open-Meteo payload.

    The probability math is the same rules-v4 path as a server fetch. Days
    that already have rows are left alone unless ``force`` is set.
    """
    locations = validate_meteo_locations(payload)
    samples = parse_anchor_payloads(
        locations,
        VALLEY_ANCHORS,
        fetched_at=fetched_at,
        target_date=None,
    )
    days = sorted({hour.valid_at.date() for sample in samples for hour in sample.hours})
    total = 0
    for target_date in days[:HORIZON_DAYS]:
        total += await refresh_peak_forecasts(
            session,
            peaks,
            target_date,
            max_peaks=max_peaks,
            force=force,
            samples=samples,
        )
    return total


def day_bounds(target_date: date) -> tuple[datetime, datetime]:
    start = datetime.combine(target_date, dt_time.min, tzinfo=timezone.utc)
    end = datetime.combine(target_date, dt_time.max, tzinfo=timezone.utc)
    return start, end
