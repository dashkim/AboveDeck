"""Versioned inversion definition engine."""

from __future__ import annotations

from dataclasses import dataclass

from ml.config import DEFINITION_VERSION
from ml.inversion.scoring import (
    confidence_for_forecast,
    inversion_strength_from_prob,
    score_above_deck,
)


@dataclass
class InversionAssessment:
    inversion_present: bool
    above_cloud: bool
    cloud_base_m: float | None
    margin_m: float | None
    stability_index: float
    strength: str
    confidence: str
    above_cloud_prob: float
    definition_version: str = DEFINITION_VERSION


def assess_inversion(
    *,
    elevation_m: float,
    temp_c: float | None = None,
    dewpoint_c: float | None = None,
    valley_temp_c: float | None = None,
    rh: float | None = None,
    wind_ms: float | None = None,
    cloud_cover_low: float | None = None,
    cloud_cover_mid: float | None = None,
    observed_ceiling_m: float | None = None,
    lead_hours: float | None = None,
    has_observation: bool = False,
    forecast_elevation_m: float | None = None,
    prominence_m: float | None = None,
    distance_km: float | None = None,
) -> InversionAssessment:
    del prominence_m
    # Temperature applies at the model/station elevation, not at a made-up valley.
    surface_m = elevation_m if forecast_elevation_m is None else forecast_elevation_m
    scored = score_above_deck(
        elevation_m=elevation_m,
        temp_c=temp_c,
        dewpoint_c=dewpoint_c,
        surface_elevation_m=surface_m,
        cloud_cover_low=cloud_cover_low,
        cloud_cover_mid=cloud_cover_mid,
        wind_ms=wind_ms,
        observed_ceiling_m=observed_ceiling_m,
    )

    cloud_base_m = scored.cloud_base_m
    margin_m = (elevation_m - cloud_base_m) if cloud_base_m is not None else None
    strength = inversion_strength_from_prob(scored.probability)
    stable_layer = _stable_layer(valley_temp_c, temp_c, rh, cloud_cover_low)
    low_wind = wind_ms is None or wind_ms <= 8.0
    above_cloud = scored.above_deck
    inversion_present = above_cloud and stable_layer and low_wind
    stability_index = _stability_index(valley_temp_c, temp_c, rh, cloud_cover_low, wind_ms)
    confidence = _confidence(lead_hours, has_observation, scored.known, distance_km)

    return InversionAssessment(
        inversion_present=inversion_present,
        above_cloud=above_cloud,
        cloud_base_m=cloud_base_m,
        margin_m=margin_m,
        stability_index=stability_index,
        strength=strength,
        confidence=confidence,
        above_cloud_prob=scored.probability,
    )


def _stable_layer(
    valley_temp_c: float | None,
    ridge_temp_c: float | None,
    rh: float | None,
    cloud_cover_low: float | None,
) -> bool:
    if valley_temp_c is not None and ridge_temp_c is not None:
        if valley_temp_c <= ridge_temp_c + 1.0:
            return True
    if rh is not None and rh >= 85:
        return True
    if cloud_cover_low is not None and cloud_cover_low >= 50:
        return True
    return False


def _stability_index(
    valley_temp_c: float | None,
    ridge_temp_c: float | None,
    rh: float | None,
    cloud_cover_low: float | None,
    wind_ms: float | None,
) -> float:
    score = 0.0
    if valley_temp_c is not None and ridge_temp_c is not None and valley_temp_c <= ridge_temp_c:
        score += 0.35
    if rh is not None:
        score += min(rh / 100.0, 1.0) * 0.25
    if cloud_cover_low is not None:
        score += min(cloud_cover_low / 100.0, 1.0) * 0.25
    if wind_ms is not None:
        score += max(0.0, 1.0 - wind_ms / 12.0) * 0.15
    return min(score, 1.0)


def _confidence(
    lead_hours: float | None,
    has_observation: bool,
    known: bool,
    distance_km: float | None,
) -> str:
    return confidence_for_forecast(
        lead_hours,
        known=known,
        distance_km=distance_km,
        has_observation=has_observation,
    )
