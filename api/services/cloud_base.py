"""Cloud base from temperature and dew point at a known elevation."""

from __future__ import annotations


def lifting_condensation_level_m(temp_c: float, dewpoint_c: float, elevation_m: float = 0.0) -> float:
    """LCL height above the thermometer, returned as meters above sea level.

    Espy's rule: about 125 m of cloud base per degree of dewpoint depression.
    ``elevation_m`` is the ground where temperature and dew point were measured.
    """
    spread = max(temp_c - dewpoint_c, 0.1)
    return elevation_m + 125.0 * spread


def surface_elevation_for_lcl(
    peak_elevation_m: float,
    *,
    forecast_elevation_m: float | None = None,
    prominence_m: float | None = None,
    min_valley_drop_m: float = 400.0,
    default_drop_m: float = 600.0,
) -> float:
    """Elevation where the temperature and dew point apply.

    That is the model or station terrain. Prominence used to slide a summit
    reading down into an imaginary valley and made every high peak look like
    it was above a deck. ``prominence_m`` and the drop arguments are ignored.
    """
    del prominence_m, min_valley_drop_m, default_drop_m
    if forecast_elevation_m is not None:
        return max(0.0, float(forecast_elevation_m))
    return max(0.0, float(peak_elevation_m))


def estimate_cloud_base_m(
    *,
    temp_c: float | None,
    dewpoint_c: float | None,
    elevation_m: float,
    observed_ceiling_m: float | None = None,
    cloud_cover_low: float | None = None,
) -> float | None:
    """Physical cloud base. Low-cloud amount is applied later, as a weight.

    A hard cutoff here used to zero one peak and fully score its neighbor
    when Open-Meteo low cloud flickered around the threshold.
    """
    del cloud_cover_low
    if observed_ceiling_m is not None and observed_ceiling_m > 0:
        return float(observed_ceiling_m)
    if temp_c is None or dewpoint_c is None:
        return None
    return lifting_condensation_level_m(temp_c, dewpoint_c, elevation_m)
