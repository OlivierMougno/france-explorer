"""Cached access to communal population-growth CAGR values."""

from __future__ import annotations

import csv
import math
import statistics
from dataclasses import dataclass
from pathlib import Path
from threading import Lock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
POPULATION_VALUES = PROJECT_ROOT / "data" / "population_evolution" / "processed" / "population_growth_2019_2025.csv"
POPULATION_GROWTH_MIN = -50.0
POPULATION_GROWTH_MAX = 50.0
DEFAULT_POPULATION_GROWTH = 2.0


@dataclass(frozen=True)
class PopulationEvolutionIndex:
    values_by_code: dict[str, float | None]
    codes: tuple[str, ...]
    median: float | None
    minimum: float | None
    maximum: float | None

    def value_for_code(self, code: str) -> float | None:
        return self.values_by_code.get(str(code))

    def has_value(self, code: str) -> bool:
        return str(code) in self.values_by_code and self.values_by_code[str(code)] is not None

    def selected_codes(self, threshold: float) -> frozenset[str]:
        """Return codes whose CAGR is strictly above the threshold."""
        threshold = float(threshold)
        if (
            not math.isfinite(threshold)
            or not POPULATION_GROWTH_MIN <= threshold <= POPULATION_GROWTH_MAX
        ):
            raise ValueError("le seuil de croissance doit être compris entre -50 et 50 %")
        return frozenset(
            code
            for code, value in self.values_by_code.items()
            if value is not None and value > threshold
        )


def build_population_evolution_index(path: Path = POPULATION_VALUES, valid_codes=None) -> PopulationEvolutionIndex:
    if valid_codes is None:
        try:
            from .commune_index import commune_index
        except ImportError:
            from commune_index import commune_index
        valid_codes = set(commune_index().codes)
    else:
        valid_codes = set(valid_codes)

    values: dict[str, float | None] = {}
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source, delimiter=";")
        required = {"code", "growth_cagr_pct"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Colonnes de croissance manquantes: {sorted(missing)}")
        for row in reader:
            code = (row.get("code") or "").strip()
            if not code or code not in valid_codes:
                raise ValueError(f"Code de croissance absent du maillage communal: {code}")
            if code in values:
                raise ValueError(f"Code de croissance dupliqué: {code}")
            raw_value = (row.get("growth_cagr_pct") or "").strip()
            if not raw_value:
                value = None
            else:
                value = float(raw_value)
                if not math.isfinite(value):
                    raise ValueError(f"Croissance invalide pour {code}: {raw_value}")
            values[code] = value
    if not values:
        raise ValueError(f"Aucune croissance dans {path}")
    valid_values = [value for value in values.values() if value is not None]
    return PopulationEvolutionIndex(
        values_by_code=values,
        codes=tuple(values),
        median=statistics.median(valid_values) if valid_values else None,
        minimum=min(valid_values) if valid_values else None,
        maximum=max(valid_values) if valid_values else None,
    )


_INDEX: PopulationEvolutionIndex | None = None
_INDEX_LOCK = Lock()


def population_evolution_index() -> PopulationEvolutionIndex:
    """Return the process-wide population index, built once at startup."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            _INDEX = build_population_evolution_index()
    return _INDEX
