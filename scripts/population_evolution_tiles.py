"""Cached communal masks for the population-growth criterion."""

from __future__ import annotations

from threading import Lock

try:
    from .commune_index import commune_index
    from .population_evolution_index import population_evolution_index
    from .vote_tiles import VoteTileMasker
except ImportError:  # Running this file directly from the scripts directory.
    from commune_index import commune_index
    from population_evolution_index import population_evolution_index
    from vote_tiles import VoteTileMasker


_MASKER = None
_MASKER_LOCK = Lock()


def population_evolution_tile_mask(
    left: float,
    bottom: float,
    right: float,
    top: float,
    threshold: float,
    size: int = 256,
):
    """Rasterize communes whose CAGR is strictly above threshold."""
    global _MASKER
    if _MASKER is None:
        with _MASKER_LOCK:
            if _MASKER is None:
                # The communal rasterizer only relies on selected_codes(); the
                # population index provides the same interface as the vote index.
                _MASKER = VoteTileMasker(commune_index(), population_evolution_index())
    return _MASKER.mask(left, bottom, right, top, threshold, size)
