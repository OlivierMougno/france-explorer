"""Cached access to communal extreme-right percentages (RN + EXD + UXD)."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from threading import Lock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
VOTE_VALUES = PROJECT_ROOT / "data" / "vote" / "processed" / "legislatives_2024_rn_exd.csv"


@dataclass(frozen=True)
class VoteIndex:
    values_by_code: dict[str, float | None]
    codes: tuple[str, ...]

    def value_for_code(self, code: str) -> float | None:
        return self.values_by_code.get(str(code))

    def has_value(self, code: str) -> bool:
        return str(code) in self.values_by_code and self.values_by_code[str(code)] is not None

    def selected_codes(self, maximum: float) -> frozenset[str]:
        """Return codes strictly below the threshold, excluding missing values."""
        maximum = float(maximum)
        if not math.isfinite(maximum) or not 0 <= maximum <= 100:
            raise ValueError("le maximum de vote doit être compris entre 0 et 100")
        return frozenset(
            code
            for code, value in self.values_by_code.items()
            if value is not None and value < maximum
        )


def build_vote_index(path: Path = VOTE_VALUES, valid_codes=None) -> VoteIndex:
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
        required = {"code", "rn_exd_pct_expresses"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Colonnes vote manquantes: {sorted(missing)}")
        for row in reader:
            code = (row.get("code") or "").strip()
            if not code or code not in valid_codes:
                raise ValueError(f"Code vote absent du maillage communal: {code}")
            if code in values:
                raise ValueError(f"Code vote dupliqué: {code}")
            raw_value = (row.get("rn_exd_pct_expresses") or "").strip()
            if not raw_value:
                value = None
            else:
                value = float(raw_value)
                if not math.isfinite(value) or not 0 <= value <= 100:
                    raise ValueError(f"Pourcentage de vote invalide pour {code}: {raw_value}")
            values[code] = value
    if not values:
        raise ValueError(f"Aucun résultat de vote dans {path}")
    return VoteIndex(values_by_code=values, codes=tuple(values))


_INDEX: VoteIndex | None = None
_INDEX_LOCK = Lock()


def vote_index() -> VoteIndex:
    """Return the process-wide vote index, built once at startup."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            _INDEX = build_vote_index()
    return _INDEX
