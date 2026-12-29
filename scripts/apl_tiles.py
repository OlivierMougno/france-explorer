"""Cached communal masks for the APL accessibility criterion."""

from __future__ import annotations

from threading import Lock

try:
    from .apl_index import apl_index
    from .commune_index import commune_index
    from .vote_tiles import CommuneTileMasker
except ImportError:  # Running this file directly from the scripts directory.
    from apl_index import apl_index
    from commune_index import commune_index
    from vote_tiles import CommuneTileMasker


class AplTileMasker:
    """Rasterize communes inside an inclusive APL range."""

    def __init__(self, communes, apl):
        self._masker = CommuneTileMasker(
            communes,
            lambda selection: apl.selected_codes(*selection),
        )

    def mask(
        self,
        left: float,
        bottom: float,
        right: float,
        top: float,
        minimum: float,
        maximum: float,
        under62: bool = False,
        size: int = 256,
    ):
        selection = (
            round(float(minimum), 6),
            round(float(maximum), 6),
            bool(under62),
        )
        return self._masker.mask(left, bottom, right, top, selection, size)


_MASKER = None
_MASKER_LOCK = Lock()


def apl_tile_mask(
    left: float,
    bottom: float,
    right: float,
    top: float,
    minimum: float,
    maximum: float,
    under62: bool = False,
    size: int = 256,
):
    """Return a cached APL mask using the process-wide spatial indexes."""
    global _MASKER
    if _MASKER is None:
        with _MASKER_LOCK:
            if _MASKER is None:
                _MASKER = AplTileMasker(commune_index(), apl_index())
    return _MASKER.mask(left, bottom, right, top, minimum, maximum, under62, size)
