"""Tests for valley-anchor forecasts and sunrise scoring."""

from datetime import datetime, timezone

from services.anchors import VALLEY_ANCHORS, choose_valley_anchor
from services.predictions import select_display_forecast
from services.scoring import (
    deck_factor,
    inversion_strength_from_prob,
    score_above_deck,
)
from services.weather_forecast import (
    MODEL_VERSION,
    AnchorSample,
    HourSample,
    PeakLocation,
    parse_anchor_payload,
    score_peak_hour,
)


def _hour(**overrides) -> HourSample:
    base = dict(
        valid_at=datetime(2026, 12, 14, 15, tzinfo=timezone.utc),
        lead_hours=6.0,
        temp_c=8.0,
        dewpoint_c=7.0,
        cloud_cover_low=90.0,
        cloud_cover_mid=5.0,
        wind_ms=3.0,
    )
    base.update(overrides)
    return HourSample(**base)


def _valley() -> AnchorSample:
    return AnchorSample(
        name="Hood River",
        lat=45.71,
        lon=-121.52,
        elevation_m=30.0,
        hours=(),
    )


def test_clear_sky_is_not_a_deck():
    scored = score_above_deck(
        elevation_m=3000,
        temp_c=10.0,
        dewpoint_c=2.0,
        surface_elevation_m=100,
        cloud_cover_low=2,
        cloud_cover_mid=0,
        wind_ms=2,
    )
    assert scored.probability == 0.0
    assert scored.cloud_base_m is None
    assert scored.above_deck is False


def test_low_cloud_ramps_instead_of_flipping():
    """20% is not a deck; 45% is partial; 80% can be a full deck."""
    assert deck_factor(15) == 0.0
    assert deck_factor(20) == 0.0
    mid = deck_factor(45)
    assert 0.3 < mid < 0.8
    assert deck_factor(80) == 1.0

    common = dict(
        elevation_m=2500,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=100,
        cloud_cover_mid=0,
        wind_ms=2,
    )
    partial = score_above_deck(**common, cloud_cover_low=45)
    full = score_above_deck(**common, cloud_cover_low=80)
    assert partial.probability < full.probability
    assert full.probability > 0.85
    assert inversion_strength_from_prob(partial.probability) != "excellent"


def test_high_peak_above_valley_deck():
    scored = score_above_deck(
        elevation_m=3000,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=100,
        cloud_cover_low=85,
        cloud_cover_mid=10,
        wind_ms=3,
    )
    assert scored.cloud_base_m is not None
    assert scored.probability > 0.85
    assert inversion_strength_from_prob(scored.probability) == "excellent"
    # Standing on the cloud base is still inside the deck.
    inside = score_above_deck(
        elevation_m=scored.cloud_base_m,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=100,
        cloud_cover_low=85,
        cloud_cover_mid=10,
        wind_ms=3,
    )
    assert inside.probability < 0.35


def test_summit_temperature_is_not_moved_downhill():
    """A saturated reading at the summit means the summit is in cloud."""
    scored = score_above_deck(
        elevation_m=3424,
        temp_c=5.0,
        dewpoint_c=4.9,
        surface_elevation_m=3424,
        cloud_cover_low=90,
        cloud_cover_mid=10,
        wind_ms=2,
    )
    assert scored.probability < 0.35
    assert scored.above_deck is False


def test_strong_wind_and_mid_cloud_lower_the_score():
    calm = score_above_deck(
        elevation_m=2200,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=80,
        cloud_cover_low=90,
        cloud_cover_mid=0,
        wind_ms=2,
    )
    windy = score_above_deck(
        elevation_m=2200,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=80,
        cloud_cover_low=90,
        cloud_cover_mid=0,
        wind_ms=16,
    )
    socked_in = score_above_deck(
        elevation_m=2200,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=80,
        cloud_cover_low=90,
        cloud_cover_mid=100,
        wind_ms=2,
    )
    assert calm.probability > 0.85
    assert windy.probability < 0.55
    assert socked_in.probability < calm.probability


def test_nearby_peaks_share_the_valley_sample():
    valley = _valley()
    hour = _hour()
    lower = PeakLocation(id=1, lat=45.37, lon=-121.70, elevation_m=2000, prominence_m=400)
    higher = PeakLocation(id=2, lat=45.38, lon=-121.69, elevation_m=2100, prominence_m=1800)
    a = score_peak_hour(lower, valley, hour, distance_km=40)
    b = score_peak_hour(higher, valley, hour, distance_km=42)
    assert a["above_cloud_prob"] > 0.85
    assert b["above_cloud_prob"] > 0.85
    assert abs(a["above_cloud_prob"] - b["above_cloud_prob"]) < 0.1
    assert a["model_version"] == "rules-v3"
    assert a["confidence"] == "high"


def test_foothill_inside_the_deck_scores_low():
    scored = score_peak_hour(
        PeakLocation(id=3, lat=45.52, lon=-122.68, elevation_m=180),
        _valley(),
        _hour(),
        distance_km=20,
    )
    assert scored["above_cloud_prob"] < 0.35


def test_hood_uses_the_gorge_not_spokane():
    anchor, distance = choose_valley_anchor(45.3736, -121.6959, 3429, VALLEY_ANCHORS)
    assert anchor.name == "Hood River"
    assert distance < 50
    spokane, _ = choose_valley_anchor(47.66, -117.40, 1800, VALLEY_ANCHORS)
    assert spokane.name == "Spokane"


def test_parse_keeps_only_the_target_date():
    payload = {
        "elevation": 42,
        "hourly": {
            "time": ["2026-12-14T15:00", "2026-12-15T15:00"],
            "temperature_2m": [8.0, 9.0],
            "dewpoint_2m": [7.0, 1.0],
            "cloud_cover_low": [80, 0],
            "cloud_cover_mid": [10, 0],
            "wind_speed_10m": [3.0, 12.0],
        },
    }
    sample = parse_anchor_payload(
        payload,
        VALLEY_ANCHORS[0],
        fetched_at=datetime(2026, 12, 14, 12, tzinfo=timezone.utc),
        target_date=datetime(2026, 12, 14, tzinfo=timezone.utc).date(),
    )
    assert sample.elevation_m == 42
    assert len(sample.hours) == 1
    assert sample.hours[0].wind_ms == 3.0
    assert sample.hours[0].lead_hours == 3.0


def test_display_forecast_prefers_sunrise_over_overnight():
    class Row:
        def __init__(self, hour: int, prob: float):
            self.valid_at = datetime(2026, 12, 14, hour, tzinfo=timezone.utc)
            self.above_cloud_prob = prob

    rows = [
        Row(3, 0.95),
        Row(14, 0.72),
        Row(15, 0.8),
        Row(16, 0.4),
        Row(22, 0.99),
    ]
    best, start, end = select_display_forecast(rows)
    assert best.valid_at.hour == 15
    assert start.hour == 14
    assert end.hour == 15


def test_model_version_is_rules_v3():
    assert MODEL_VERSION == "rules-v3"
