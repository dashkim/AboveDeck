"""Above-deck probability from a valley forecast and a summit elevation."""

from __future__ import annotations

import math
from dataclasses import dataclass

from services.cloud_base import lifting_condensation_level_m

# rules-v3: valley air mass, deck thickness, cloud amount, wind, sunrise window.
MODEL_VERSION = "rules-v3"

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
