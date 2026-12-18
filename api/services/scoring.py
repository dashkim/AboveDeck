"""Above-deck probability from a valley forecast and a summit elevation."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from services.anchors import haversine_km, valley_blend_weights
from services.cloud_base import lifting_condensation_level_m

# rules-v4: one blended valley deck for a whole mountain, scored at the
# same sunrise hour. rules-v3 still let each summit invent its own cloud
# base from its own temperature, so a lower neighbor outranked the summit.
MODEL_VERSION = "rules-v4"
# A thermometer within this many meters of the summit is summit air, not
# the valley the marine layer forms in.
MIN_VALLEY_DROP_M = 400.0
# Summits this close in height and space are the same top (Rainier, Liberty
# Cap, Point Success) and share one score.
SAME_SUMMIT_M = 250.0
SAME_SUMMIT_KM = 3.0
# A lower neighbor cannot score as more above-cloud than the higher summit.
CAP_RADIUS_KM = 8.0

# Marine stratus is a layer, not a sheet. "Above the clouds" means above
# the cloud top, not merely above the condensation level.
DECK_THICKNESS_M = 280.0
HEIGHT_UNCERTAINTY_M = 180.0
_LOW_CLOUD_NONE = 20.0
_LOW_CLOUD_FULL = 65.0


def above_cloud_probability(
    elevation_m: float,
    cloud_top_m: float,
    *,
    uncertainty_m: float = HEIGHT_UNCERTAINTY_M,
) -> float:
    """Sigmoid over meters of clearance above the cloud top."""
    margin = elevation_m - cloud_top_m
    return 1.0 / (1.0 + math.exp(-margin / max(uncertainty_m, 1.0)))


def deck_factor(cloud_cover_low: float | None) -> float:
    """How much of a sea-of-clouds is actually there.

    A few percent of low cloud is not a deck. Coverage ramps from none
    at 20% to a full deck at 65%, so neighboring grid noise cannot flip
    a peak from 0% to excellent.
    """
    if cloud_cover_low is None:
        return 0.35
    if cloud_cover_low <= _LOW_CLOUD_NONE:
        return 0.0
    if cloud_cover_low >= _LOW_CLOUD_FULL:
        return 1.0
    return (cloud_cover_low - _LOW_CLOUD_NONE) / (_LOW_CLOUD_FULL - _LOW_CLOUD_NONE)


def wind_factor(wind_ms: float | None) -> float:
    """Valley wind mixes a marine layer out. Values are meters per second."""
    if wind_ms is None:
        return 0.9
    if wind_ms <= 6.0:
        return 1.0
    if wind_ms >= 14.0:
        return 0.45
    return 1.0 - 0.55 * ((wind_ms - 6.0) / 8.0)


def overhead_factor(cloud_cover_mid: float | None) -> float:
    """Mid-level cloud means you are under another ceiling, not above the deck."""
    if cloud_cover_mid is None:
        return 0.9
    fraction = max(0.0, min(float(cloud_cover_mid), 100.0)) / 100.0
    return 1.0 - 0.55 * fraction


def inversion_strength_from_prob(prob: float) -> str:
    if prob >= 0.85:
        return "excellent"
    if prob >= 0.65:
        return "strong"
    if prob >= 0.35:
        return "possible"
    return "none"


def confidence_for_forecast(
    lead_hours: float | None,
    *,
    known: bool,
    distance_km: float | None = None,
    has_observation: bool = False,
) -> str:
    """Confidence that the score reflects the morning the hiker will see."""
    if not known:
        return "low"
    if has_observation and (lead_hours is None or lead_hours <= 24):
        return "high"
    if distance_km is not None and distance_km > 120:
        return "low"
    close = distance_km is not None and distance_km <= 70
    if close and (lead_hours is None or lead_hours <= 18):
        return "high"
    if lead_hours is None or lead_hours <= 36:
        return "medium"
    return "low"


@dataclass(frozen=True)
class DeckScore:
    probability: float
    cloud_base_m: float | None
    known: bool
    above_deck: bool


def score_above_deck(
    *,
    elevation_m: float,
    temp_c: float | None,
    dewpoint_c: float | None,
    surface_elevation_m: float,
    cloud_cover_low: float | None = None,
    cloud_cover_mid: float | None = None,
    wind_ms: float | None = None,
    observed_ceiling_m: float | None = None,
) -> DeckScore:
    """Score a summit against the cloud deck at ``surface_elevation_m``.

    Temperature and dew point must be the values at ``surface_elevation_m``
    (the valley or station), not a reading taken on the summit.
    """
    has_ceiling = observed_ceiling_m is not None and observed_ceiling_m > 0
    if not has_ceiling and elevation_m - surface_elevation_m < MIN_VALLEY_DROP_M:
        # Open-Meteo at the summit is cold and nearly saturated, so the LCL
        # lands on that summit. A lower neighbor then looks "above the clouds"
        # while the higher top looks buried. That is not a valley deck.
        return DeckScore(probability=0.0, cloud_base_m=None, known=False, above_deck=False)
    if has_ceiling:
        base = float(observed_ceiling_m)
    elif temp_c is None or dewpoint_c is None:
        return DeckScore(probability=0.0, cloud_base_m=None, known=False, above_deck=False)
    else:
        base = lifting_condensation_level_m(temp_c, dewpoint_c, surface_elevation_m)

    if has_ceiling and cloud_cover_low is None:
        deck = 1.0
    elif has_ceiling:
        deck = max(deck_factor(cloud_cover_low), 0.85)
    else:
        deck = deck_factor(cloud_cover_low)

    reference = base + DECK_THICKNESS_M
    height = above_cloud_probability(elevation_m, reference)
    probability = height * deck * wind_factor(wind_ms) * overhead_factor(cloud_cover_mid)
    probability = max(0.0, min(1.0, probability))
    known = has_ceiling or (
        temp_c is not None and dewpoint_c is not None and cloud_cover_low is not None
    )
    stored_base = base if deck > 0 else None
    above = stored_base is not None and elevation_m >= reference and probability >= 0.35
    return DeckScore(
        probability=probability,
        cloud_base_m=stored_base,
        known=known,
        above_deck=above,
    )


def _field(item: Any, key: str) -> Any:
    if isinstance(item, dict):
        return item.get(key)
    return getattr(item, key, None)


def _set_field(item: Any, key: str, value: Any) -> None:
    if isinstance(item, dict):
        item[key] = value
    else:
        setattr(item, key, value)


def blend_valley_hours(
    lat: float,
    lon: float,
    peak_elevation_m: float,
    samples: Sequence[Any],
) -> tuple[float, float, tuple[SimpleNamespace, ...]]:
    """Blend the nearest valleys into one hourly deck for this peak.

    Returns ``(surface_elevation_m, distance_km, hours)``. Distance is to the
    nearest valley and is what confidence uses, so neighbors share it.
    """
    weighted = valley_blend_weights(lat, lon, peak_elevation_m, samples)
    by_time: dict[datetime, list[tuple[float, Any, float]]] = defaultdict(list)
    for weight, sample, _distance in weighted:
        for hour in sample.hours:
            by_time[hour.valid_at].append((weight, hour, float(sample.elevation_m)))

    hours: list[SimpleNamespace] = []
    for valid_at in sorted(by_time):
        parts = by_time[valid_at]
        def average(field: str) -> float | None:
            present = [
                (weight, getattr(hour, field))
                for weight, hour, _elev in parts
                if getattr(hour, field) is not None
            ]
            if not present:
                return None
            denom = sum(weight for weight, _value in present)
            return sum(weight * value for weight, value in present) / denom

        lead_parts = [
            (weight, hour.lead_hours)
            for weight, hour, _elev in parts
            if getattr(hour, "lead_hours", None) is not None
        ]
        lead = (
            None
            if not lead_parts
            else sum(weight * value for weight, value in lead_parts) / sum(weight for weight, _value in lead_parts)
        )
        hours.append(
            SimpleNamespace(
                valid_at=valid_at,
                lead_hours=lead,
                temp_c=average("temp_c"),
                dewpoint_c=average("dewpoint_c"),
                cloud_cover_low=average("cloud_cover_low"),
                cloud_cover_mid=average("cloud_cover_mid"),
                wind_ms=average("wind_ms"),
            )
        )
    surface = sum(weight * float(sample.elevation_m) for weight, sample, _distance in weighted)
    distance_km = weighted[0][2]
    return surface, distance_km, tuple(hours)


def harmonize_peak_forecasts(peaks: Sequence[Any]) -> None:
    """Stop a lower summit from outranking the mountain it sits on.

    Peaks within ``SAME_SUMMIT_M`` of a higher neighbor copy that score and
    confidence, so Rainier's named tops land in one bucket. Any lower peak
    within ``CAP_RADIUS_KM`` is capped at the higher summit's probability.
    Rows that carry ``valid_at`` are harmonized per hour, not across the day.
    """
    if not peaks:
        return
    if _field(peaks[0], "valid_at") is not None:
        grouped: dict[Any, list[Any]] = defaultdict(list)
        for peak in peaks:
            grouped[_field(peak, "valid_at")].append(peak)
        for group in grouped.values():
            _harmonize_group(group)
        return
    _harmonize_group(peaks)


def _harmonize_group(peaks: Sequence[Any]) -> None:
    ranked = sorted(peaks, key=lambda peak: float(_field(peak, "elevation_m") or 0), reverse=True)
    for index, peak in enumerate(ranked):
        peak_elev = float(_field(peak, "elevation_m") or 0)
        for higher in ranked[:index]:
            distance = haversine_km(
                float(_field(peak, "lat")),
                float(_field(peak, "lon")),
                float(_field(higher, "lat")),
                float(_field(higher, "lon")),
            )
            if distance > CAP_RADIUS_KM:
                continue
            higher_elev = float(_field(higher, "elevation_m") or 0)
            higher_prob = float(_field(higher, "above_cloud_prob") or 0)
            if higher_elev - peak_elev <= SAME_SUMMIT_M and distance <= SAME_SUMMIT_KM:
                _set_field(peak, "above_cloud_prob", higher_prob)
                _set_field(peak, "inversion_strength", _field(higher, "inversion_strength"))
                if _field(higher, "confidence") is not None:
                    _set_field(peak, "confidence", _field(higher, "confidence"))
            elif float(_field(peak, "above_cloud_prob") or 0) > higher_prob:
                _set_field(peak, "above_cloud_prob", higher_prob)
                _set_field(peak, "inversion_strength", inversion_strength_from_prob(higher_prob))
                if _field(higher, "confidence") is not None:
                    _set_field(peak, "confidence", _field(higher, "confidence"))
            break
