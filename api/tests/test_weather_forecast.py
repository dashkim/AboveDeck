"""Tests for valley-anchor forecasts and sunrise scoring."""

from datetime import date, datetime, timezone

from services.anchors import VALLEY_ANCHORS, choose_valley_anchor, valley_blend_weights
from services.scoring import blend_valley_hours, harmonize_peak_forecasts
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
    anchor_forecast_spec,
    parse_anchor_payload,
    parse_anchor_payloads,
    score_peak_hour,
    slice_anchor_samples,
    validate_meteo_locations,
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
    assert a["model_version"] == "rules-v4"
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


def test_model_version_is_rules_v4():
    assert MODEL_VERSION == "rules-v4"


def _horizon_payload() -> list[dict]:
    locations = []
    for anchor in VALLEY_ANCHORS:
        locations.append(
            {
                "latitude": anchor.lat,
                "longitude": anchor.lon,
                "elevation": anchor.elevation_m,
                "hourly": {
                    "time": ["2026-12-18T15:00", "2026-12-19T15:00"],
                    "temperature_2m": [8.0, 8.0],
                    "dewpoint_2m": [7.0, 7.0],
                    "cloud_cover_low": [90, 10],
                    "cloud_cover_mid": [5, 5],
                    "wind_speed_10m": [3.0, 3.0],
                },
            }
        )
    return locations


def test_browser_payload_uses_the_same_rules_for_a_later_day():
    """A future morning is scored with rules-v4, not zeroed for being tomorrow."""
    payload = _horizon_payload()
    validate_meteo_locations(payload)
    samples = parse_anchor_payloads(
        payload,
        VALLEY_ANCHORS,
        fetched_at=datetime(2026, 12, 17, 18, tzinfo=timezone.utc),
        target_date=None,
    )
    friday = slice_anchor_samples(samples, date(2026, 12, 18))
    saturday = slice_anchor_samples(samples, date(2026, 12, 19))
    assert friday[0].hours[0].cloud_cover_low == 90
    assert saturday[0].hours[0].cloud_cover_low == 10

    surface_m, _distance, hours = blend_valley_hours(45.3736, -121.6959, 3424, friday)
    hour = hours[0]
    blended = score_above_deck(
        elevation_m=3424,
        temp_c=hour.temp_c,
        dewpoint_c=hour.dewpoint_c,
        surface_elevation_m=surface_m,
        cloud_cover_low=hour.cloud_cover_low,
        cloud_cover_mid=hour.cloud_cover_mid,
        wind_ms=hour.wind_ms,
    )
    direct = score_above_deck(
        elevation_m=3424,
        temp_c=8.0,
        dewpoint_c=7.0,
        surface_elevation_m=surface_m,
        cloud_cover_low=90,
        cloud_cover_mid=5,
        wind_ms=3.0,
    )
    assert blended.probability == direct.probability
    assert blended.probability > 0.85

    sat_surface, _distance, sat_hours = blend_valley_hours(45.3736, -121.6959, 3424, saturday)
    clear = score_above_deck(
        elevation_m=3424,
        temp_c=sat_hours[0].temp_c,
        dewpoint_c=sat_hours[0].dewpoint_c,
        surface_elevation_m=sat_surface,
        cloud_cover_low=sat_hours[0].cloud_cover_low,
        cloud_cover_mid=sat_hours[0].cloud_cover_mid,
        wind_ms=sat_hours[0].wind_ms,
    )
    assert clear.probability == 0.0


def test_browser_payload_rejects_a_shifted_valley():
    payload = _horizon_payload()
    payload[0]["latitude"] = 0.0
    try:
        validate_meteo_locations(payload)
    except ValueError as exc:
        assert "Bellingham" in str(exc)
    else:
        raise AssertionError("shifted valley was accepted")


def test_anchor_spec_matches_the_server_fetch():
    spec = anchor_forecast_spec()
    assert spec["models"] == "best_match"
    assert spec["timezone"] == "UTC"
    assert spec["hourly"] == [
        "temperature_2m",
        "dewpoint_2m",
        "cloud_cover_low",
        "cloud_cover_mid",
        "wind_speed_10m",
    ]
    assert spec["horizon_days"] == 4
    assert [anchor["name"] for anchor in spec["anchors"]] == [anchor.name for anchor in VALLEY_ANCHORS]


def test_sunrise_hour_is_shared_not_each_peaks_best():
    """A 4am spike must not outrank the 7am sunrise hour."""

    class Row:
        def __init__(self, hour: int, prob: float):
            self.valid_at = datetime(2026, 12, 14, hour, tzinfo=timezone.utc)
            self.above_cloud_prob = prob

    rows = [Row(12, 0.99), Row(15, 0.42), Row(17, 0.2)]
    best, _start, _end = select_display_forecast(rows)
    assert best.valid_at.hour == 15
    assert best.above_cloud_prob == 0.42


def test_summit_air_is_not_a_valley_deck():
    scored = score_above_deck(
        elevation_m=3370,
        temp_c=1.0,
        dewpoint_c=0.5,
        surface_elevation_m=3300,
        cloud_cover_low=90,
        cloud_cover_mid=10,
        wind_ms=2,
    )
    assert scored.probability == 0.0
    assert scored.known is False


def test_rainier_summits_share_a_valley_mix():
    rainier = valley_blend_weights(46.8528, -121.7604, 4391, VALLEY_ANCHORS)
    liberty = valley_blend_weights(46.8630, -121.7748, 4303, VALLEY_ANCHORS)
    assert rainier[0][1].name == liberty[0][1].name == "Packwood"
    assert abs(rainier[0][0] - liberty[0][0]) < 0.05


def test_lower_neighbor_cannot_outrank_the_summit():
    peaks = [
        {
            "lat": 46.8528,
            "lon": -121.7604,
            "elevation_m": 4391,
            "above_cloud_prob": 0.30,
            "inversion_strength": "none",
            "confidence": "medium",
        },
        {
            "lat": 46.8494,
            "lon": -121.7114,
            "elevation_m": 3370,
            "above_cloud_prob": 0.65,
            "inversion_strength": "possible",
            "confidence": "high",
        },
        {
            "lat": 46.8630,
            "lon": -121.7748,
            "elevation_m": 4303,
            "above_cloud_prob": 0.58,
            "inversion_strength": "possible",
            "confidence": "low",
        },
    ]
    harmonize_peak_forecasts(peaks)
    by_name = {peak["elevation_m"]: peak for peak in peaks}
    assert by_name[3370]["above_cloud_prob"] == 0.30
    assert by_name[3370]["inversion_strength"] == "none"
    assert by_name[4303]["above_cloud_prob"] == 0.30
    assert by_name[4303]["confidence"] == "medium"
    assert by_name[4303]["inversion_strength"] == "none"
