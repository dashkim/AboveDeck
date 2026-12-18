"""Query helpers for peak predictions."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING, Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from schemas.peaks import HourlyPrediction, PeakSummary

if TYPE_CHECKING:
    from models.predictions import Prediction
from services.weather_forecast import MODEL_VERSION as LIVE_RULES_VERSION

# 12:00–17:00 UTC is about 4–10am Pacific year-round: the sunrise hike window.
# 15:00 UTC is about 7am Pacific. Every peak is shown at that same hour.
# Picking each summit's own best hour made a lower neighbor's afternoon
# spike look better than the high summit beside it.
MORNING_START_UTC = 12
MORNING_END_UTC = 17
SUNRISE_HOUR_UTC = 15
_WINDOW_THRESHOLD = 0.5


@dataclass(frozen=True)
class PeakDayForecast:
    prediction: Prediction
    best_window_start: datetime | None
    best_window_end: datetime | None


def _utc_hour(valid_at: datetime) -> int:
    if valid_at.tzinfo is None:
        valid_at = valid_at.replace(tzinfo=timezone.utc)
    return valid_at.astimezone(timezone.utc).hour


def select_display_forecast(
    rows: Sequence[Prediction],
) -> tuple[Prediction, datetime | None, datetime | None] | None:
    """Pick the sunrise hour to show, and the contiguous good stretch around it."""
    if not rows:
        return None
    morning = [row for row in rows if MORNING_START_UTC <= _utc_hour(row.valid_at) <= MORNING_END_UTC]
    pool = sorted(morning or list(rows), key=lambda row: row.valid_at)
    best = min(
        pool,
        key=lambda row: (abs(_utc_hour(row.valid_at) - SUNRISE_HOUR_UTC), row.valid_at),
    )
    if best.above_cloud_prob < _WINDOW_THRESHOLD:
        return best, None, None

    by_time = {row.valid_at: row for row in pool}
    start = best.valid_at
    end = best.valid_at
    step = timedelta(hours=1)
    while (prev := start - step) in by_time and by_time[prev].above_cloud_prob >= _WINDOW_THRESHOLD:
        start = prev
    while (nxt := end + step) in by_time and by_time[nxt].above_cloud_prob >= _WINDOW_THRESHOLD:
        end = nxt
    return best, start, end


async def _latest_model_version(
    session: AsyncSession,
    peak_ids: list[int],
    day_start: datetime,
    day_end: datetime,
) -> str | None:
    """Only serve the current live rules version.

    Older rows capped near 48% or scored every humid summit as excellent.
    Showing them when a refresh fails looks like a real forecast.
    """
    from models.predictions import Prediction

    preferred = await session.execute(
        select(Prediction.model_version)
        .where(
            Prediction.peak_id.in_(peak_ids),
            Prediction.valid_at >= day_start,
            Prediction.valid_at <= day_end,
            Prediction.model_version == LIVE_RULES_VERSION,
        )
        .limit(1)
    )
    return preferred.scalar_one_or_none()


async def fetch_peak_predictions_for_date(
    session: AsyncSession,
    peak_ids: list[int],
    target_date: date,
    hour: int | None = None,
) -> dict[int, PeakDayForecast]:
    if not peak_ids:
        return {}

    from models.predictions import Prediction

    day_start = datetime.combine(target_date, time.min, tzinfo=timezone.utc)
    day_end = datetime.combine(target_date, time.max, tzinfo=timezone.utc)
    model_version = await _latest_model_version(session, peak_ids, day_start, day_end)
    if model_version is None:
        return {}

    base_filters = [
        Prediction.peak_id.in_(peak_ids),
        Prediction.model_version == model_version,
        Prediction.valid_at >= day_start,
        Prediction.valid_at <= day_end,
    ]

    if hour is not None:
        target_valid = datetime.combine(target_date, time(hour=hour), tzinfo=timezone.utc)
        stmt = select(Prediction).where(*base_filters, Prediction.valid_at == target_valid)
        result = await session.execute(stmt)
        return {
            row.peak_id: PeakDayForecast(row, None, None)
            for row in result.scalars().all()
        }

    stmt = select(Prediction).where(*base_filters).order_by(Prediction.peak_id, Prediction.valid_at)
    result = await session.execute(stmt)
    grouped: dict[int, list[Prediction]] = defaultdict(list)
    for row in result.scalars().all():
        grouped[row.peak_id].append(row)

    forecasts: dict[int, PeakDayForecast] = {}
    for peak_id, rows in grouped.items():
        selected = select_display_forecast(rows)
        if selected is None:
            continue
        prediction, window_start, window_end = selected
        forecasts[peak_id] = PeakDayForecast(prediction, window_start, window_end)
    return forecasts


async def fetch_hourly_predictions(
    session: AsyncSession,
    peak_id: int,
    target_date: date,
) -> list[HourlyPrediction]:
    from models.predictions import Prediction

    day_start = datetime.combine(target_date, time.min, tzinfo=timezone.utc)
    day_end = datetime.combine(target_date, time.max, tzinfo=timezone.utc)
    model_version = await _latest_model_version(session, [peak_id], day_start, day_end)
    if model_version is None:
        return []

    stmt = (
        select(Prediction)
        .where(
            Prediction.peak_id == peak_id,
            Prediction.model_version == model_version,
            Prediction.valid_at >= day_start,
            Prediction.valid_at <= day_end,
        )
        .order_by(Prediction.valid_at)
    )
    result = await session.execute(stmt)
    return [
        HourlyPrediction(
            valid_at=row.valid_at,
            above_cloud_prob=row.above_cloud_prob,
            inversion_strength=row.inversion_strength,  # type: ignore[arg-type]
            estimated_cloud_base_m=row.estimated_cloud_base_m,
            confidence=row.confidence,  # type: ignore[arg-type]
        )
        for row in result.scalars().all()
    ]


def prediction_to_summary(
    peak_id: int,
    name: str,
    lat: float,
    lon: float,
    elevation_m: int | None,
    state: str,
    forecast: PeakDayForecast | None,
) -> PeakSummary:
    if forecast is None:
        return PeakSummary(
            id=peak_id,
            name=name,
            lat=lat,
            lon=lon,
            elevation_m=elevation_m or 0,
            prominence_m=None,
            state=state,
            above_cloud_prob=0.0,
            inversion_strength="none",
            confidence="low",
            best_window_start=None,
            best_window_end=None,
        )
    prediction = forecast.prediction
    return PeakSummary(
        id=peak_id,
        name=name,
        lat=lat,
        lon=lon,
        elevation_m=elevation_m or 0,
        prominence_m=None,
        state=state,
        above_cloud_prob=prediction.above_cloud_prob,
        inversion_strength=prediction.inversion_strength,  # type: ignore[arg-type]
        confidence=prediction.confidence,  # type: ignore[arg-type]
        best_window_start=forecast.best_window_start,
        best_window_end=forecast.best_window_end,
    )
