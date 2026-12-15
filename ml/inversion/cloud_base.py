"""Cloud base estimation. The live formula is shared with the API."""

from __future__ import annotations

from ml.inversion import _api  # noqa: F401

from services.cloud_base import (  # noqa: E402
    estimate_cloud_base_m,
    lifting_condensation_level_m,
    surface_elevation_for_lcl,
)


def dewpoint_depression(temp_c: float | None, dewpoint_c: float | None) -> float | None:
    if temp_c is None or dewpoint_c is None:
        return None
    return temp_c - dewpoint_c
