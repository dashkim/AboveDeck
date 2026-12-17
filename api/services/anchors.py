"""Valley and basin sample points for cloud-deck forecasts.

Open-Meteo temperature and dew point apply at the model terrain of the
coordinate you ask for. Sampling a summit and then treating that cold,
near-saturated air as if it were in the valley places the deck thousands
of feet too low, so every tall peak looks "above the clouds."

These anchors are lowlands where a marine layer or basin inversion
actually forms. One forecast request is shared by every peak.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence, TypeVar


@dataclass(frozen=True)
class ValleyAnchor:
    name: str
    lat: float
    lon: float
    elevation_m: float


class _AnchorLike(Protocol):
    lat: float
    lon: float
    elevation_m: float


_T = TypeVar("_T", bound=_AnchorLike)

_ANCHOR_PATH = Path(__file__).with_name("valley_anchors.json")


def load_valley_anchors() -> tuple[ValleyAnchor, ...]:
    raw = json.loads(_ANCHOR_PATH.read_text())
    return tuple(
        ValleyAnchor(
            name=item["name"],
            lat=float(item["lat"]),
            lon=float(item["lon"]),
            elevation_m=float(item["elevation_m"]),
        )
        for item in raw
    )


VALLEY_ANCHORS: tuple[ValleyAnchor, ...] = load_valley_anchors()


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6371.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    a = math.sin(d_phi / 2) ** 2 + math.cos(phi1) * math.cos(phi2) * math.sin(d_lon / 2) ** 2
    return 2 * radius * math.asin(math.sqrt(min(1.0, a)))


# Floor the distance so two summits a couple of kilometers apart — Rainier's
# caps, Vesper and Del Campo — get essentially the same valley mix. A hard
# nearest-anchor pick was flipping the air mass across a ridge.
BLEND_FLOOR_KM = 25.0
BLEND_MAX_KM = 160.0
BLEND_COUNT = 3
BLEND_MIN_DROP_M = 400.0


def valley_blend_weights(
    lat: float,
    lon: float,
    peak_elevation_m: float,
    anchors: Sequence[_T],
    *,
    max_distance_km: float = BLEND_MAX_KM,
    min_drop_m: float = BLEND_MIN_DROP_M,
    floor_km: float = BLEND_FLOOR_KM,
    count: int = BLEND_COUNT,
) -> list[tuple[float, _T, float]]:
    """Inverse-distance weights for the valleys that describe this peak.

    Returns ``(weight, anchor, distance_km)`` summing to 1. Only anchors
    sitting well below the summit count; otherwise the nearest anchor is
    used alone and the scorer will refuse to invent a deck.
    """
    if not anchors:
        raise ValueError("no valley anchors")
    ranked = sorted(
        ((haversine_km(lat, lon, anchor.lat, anchor.lon), anchor) for anchor in anchors),
        key=lambda item: item[0],
    )
    eligible = [
        (distance, anchor)
        for distance, anchor in ranked
        if distance <= max_distance_km and anchor.elevation_m <= peak_elevation_m - min_drop_m
    ]
    pool = eligible or ranked[:1]
    chosen = pool[:count]
    raw = [1.0 / max(distance, floor_km) ** 2 for distance, _anchor in chosen]
    total = sum(raw) or 1.0
    return [
        (weight / total, anchor, distance)
        for (distance, anchor), weight in zip(chosen, raw)
    ]


def choose_valley_anchor(
    lat: float,
    lon: float,
    peak_elevation_m: float,
    anchors: Sequence[_T],
    *,
    max_distance_km: float = 160.0,
    min_drop_m: float = 150.0,
) -> tuple[_T, float]:
    """Nearest anchor that sits below the summit.

    Prefer a point at least ``min_drop_m`` lower than the peak so the
    sample is valley air, not another ridge. Fall back to the nearest
    anchor when the peak itself is in the lowlands.
    """
    if not anchors:
        raise ValueError("no valley anchors")
    ranked = sorted(
        ((haversine_km(lat, lon, anchor.lat, anchor.lon), anchor) for anchor in anchors),
        key=lambda item: item[0],
    )
    nearby = [(distance, anchor) for distance, anchor in ranked if distance <= max_distance_km]
    pool = nearby or ranked
    below = [
        (distance, anchor)
        for distance, anchor in pool
        if anchor.elevation_m <= peak_elevation_m - min_drop_m
    ]
    distance, anchor = (below or pool)[0]
    return anchor, distance
