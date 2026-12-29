"""Cached access to communal APL values for generalists and doctors <=62."""

from __future__ import annotations

import csv
import math
from dataclasses import dataclass
from pathlib import Path
from threading import Lock


PROJECT_ROOT = Path(__file__).resolve().parents[1]
APL_VALUES = PROJECT_ROOT / "data" / "apl" / "processed" / "apl_communes_2024.csv"
APL_MIN = 0.0
APL_MAX = 10.0
DEFAULT_APL_MIN = 0.0
DEFAULT_APL_MAX = 10.0


@dataclass(frozen=True)
class AplIndex:
    apl: dict[str, float | None]
    apl_62: dict[str, float | None]
    codes: tuple[str, ...]

    def value_for_code(self, code: str, under62: bool = False) -> float | None:
        values = self.apl_62 if under62 else self.apl
        return values.get(str(code))

    def has_value(self, code: str, under62: bool = False) -> bool:
        return self.value_for_code(code, under62) is not None

    def selected_codes(self, minimum: float, maximum: float, under62: bool = False) -> frozenset[str]:
        """Return codes inside the inclusive APL range, excluding missing values."""
        minimum = float(minimum)
        maximum = float(maximum)
        if (
            not math.isfinite(minimum)
            or not math.isfinite(maximum)
            or not APL_MIN <= minimum <= maximum <= APL_MAX
        ):
            raise ValueError("la plage APL doit être comprise entre 0 et 10")
        values = self.apl_62 if under62 else self.apl
        return frozenset(
            code
            for code, value in values.items()
            if value is not None and minimum <= value <= maximum
        )


def build_apl_index(path: Path = APL_VALUES, valid_codes=None) -> AplIndex:
    if valid_codes is None:
        try:
            from .commune_index import commune_index
        except ImportError:
            from commune_index import commune_index
        valid_codes = set(commune_index().codes)
    else:
        valid_codes = set(valid_codes)

    apl: dict[str, float | None] = {}
    apl_62: dict[str, float | None] = {}
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.DictReader(source, delimiter=";")
        required = {"code", "apl_generalists", "apl_generalists_62_or_less"}
        missing = required.difference(reader.fieldnames or [])
        if missing:
            raise ValueError(f"Colonnes APL manquantes: {sorted(missing)}")
        for row in reader:
            code = (row.get("code") or "").strip()
            if not code or code not in valid_codes:
                raise ValueError(f"Code APL absent du maillage communal: {code}")
            if code in apl:
                raise ValueError(f"Code APL dupliqué: {code}")
            for field, target in (
                ("apl_generalists", apl),
                ("apl_generalists_62_or_less", apl_62),
            ):
                raw_value = (row.get(field) or "").strip()
                if not raw_value:
                    value = None
                else:
                    value = float(raw_value)
                    if not math.isfinite(value) or value < 0:
                        raise ValueError(f"Valeur APL invalide pour {code}: {raw_value}")
                target[code] = value
    if not apl:
        raise ValueError(f"Aucune valeur APL dans {path}")
    return AplIndex(apl=apl, apl_62=apl_62, codes=tuple(apl))


_INDEX: AplIndex | None = None
_INDEX_LOCK = Lock()


def apl_index() -> AplIndex:
    """Return the process-wide APL index, built once at startup."""
    global _INDEX
    if _INDEX is not None:
        return _INDEX
    with _INDEX_LOCK:
        if _INDEX is None:
            _INDEX = build_apl_index()
    return _INDEX
