"""Build communal average annual population growth from the INSEE XLSX source."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import statistics
from collections import Counter
from pathlib import Path
from typing import Any

from openpyxl import load_workbook


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "population_evolution" / "raw" / "base-pop-historiques-1876-2025.xlsx"
COMMUNES = PROJECT_ROOT / "data" / "commune" / "processed" / "communes.geojson"
OUTPUT_DIR = PROJECT_ROOT / "data" / "population_evolution" / "processed"
OUTPUT = OUTPUT_DIR / "population_growth_2019_2025.csv"
UNMATCHED = OUTPUT_DIR / "unmatched_population.csv"
METADATA = OUTPUT_DIR / "metadata.json"
YEARS = tuple(range(2019, 2026))
METROPOLITAN_DEPARTMENTS = frozenset(
    [f"{number:02d}" for number in range(1, 96)] + ["2A", "2B"]
)
PARIS_ARRONDISSEMENT_CODES = frozenset(f"751{number:02d}" for number in range(1, 21))
OUTPUT_FIELDS = ("code", "growth_cagr_pct", "source_code", "match_method")
UNMATCHED_FIELDS = ("source_code", "departement", "libelle", "reason")


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _normalize_code(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = _text(value)
    return text.zfill(5) if text.isdigit() else text


def _normalize_department(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = _text(value)
    return text.zfill(2) if text.isdigit() and len(text) == 1 else text


def _parse_population(value: Any) -> float | None:
    if value is None or not _text(value):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = _text(value).replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            number = float(text)
        except ValueError as error:
            raise ValueError(f"Population INSEE invalide: {value!r}") from error
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"Population INSEE invalide: {value!r}")
    return number


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_name(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def _load_commune_reference(path: Path) -> dict[str, dict[str, Any]]:
    with path.open(encoding="utf-8") as source:
        features = json.load(source).get("features", [])
    references: dict[str, dict[str, Any]] = {}
    for feature in features:
        properties = feature.get("properties") or {}
        code = _normalize_code(properties.get("code"))
        if not code or code in references:
            raise ValueError(f"Code communal absent ou dupliqué dans {path}: {code}")
        references[code] = properties
    return references


def _cagr(populations: dict[int, float | None]) -> float | None:
    """Return the six-year compound annual growth rate, or None if invalid."""
    if any(populations.get(year) is None or populations[year] <= 0 for year in YEARS):
        return None
    value = ((populations[2025] / populations[2019]) ** (1 / 6) - 1) * 100
    return value if math.isfinite(value) else None


def _cell(row: tuple, index: int):
    return row[index] if index < len(row) else None


def _iter_insee_records(path: Path):
    """Yield only the fields needed for the 2019–2025 calculation."""
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        sheet = workbook["pop_1876_2025"]
        # The INSEE file declares an incorrect A1 dimension; read_only mode
        # otherwise exposes only the first cell of each row.
        sheet.reset_dimensions()
        rows = sheet.iter_rows(values_only=True)
        header = None
        for row in rows:
            if "CODGEO" in row:
                header = row
                break
        if header is None:
            raise ValueError("Ligne des variables CODGEO introuvable dans le classeur INSEE")
        columns = {value: index for index, value in enumerate(header) if value is not None}
        required = {"CODGEO", "DEP", "LIBGEO", *(f"PMUN{year}" for year in YEARS)}
        missing = required.difference(columns)
        if missing:
            raise ValueError(f"Colonnes INSEE manquantes: {sorted(missing)}")
        for row in rows:
            code = _normalize_code(_cell(row, columns["CODGEO"]))
            if not code:
                continue
            record = {
                "code": code,
                "departement": _normalize_department(_cell(row, columns["DEP"])),
                "libelle": _text(_cell(row, columns["LIBGEO"])),
                "populations": {
                    year: _parse_population(_cell(row, columns[f"PMUN{year}"]))
                    for year in YEARS
                },
            }
            yield record
    finally:
        workbook.close()


def process_file(
    source: Path = SOURCE,
    output_dir: Path = OUTPUT_DIR,
    communes_path: Path = COMMUNES,
) -> dict[str, Any]:
    """Process the INSEE workbook without modifying the source."""
    source_hash = _sha256(source)
    commune_by_code = _load_commune_reference(communes_path)
    matched: dict[str, dict[str, str]] = {}
    unmatched: list[dict[str, str]] = []
    invalid_population_codes: set[str] = set()
    paris_seen: set[str] = set()
    paris_populations = {year: 0.0 for year in YEARS}
    paris_invalid = False
    source_row_count = 0

    for record in _iter_insee_records(source):
        source_row_count += 1
        code = record["code"]
        department = record["departement"]
        populations = record["populations"]
        if department not in METROPOLITAN_DEPARTMENTS:
            unmatched.append({
                "source_code": code,
                "departement": department,
                "libelle": record["libelle"],
                "reason": "non_metropolitan",
            })
            continue

        if code in PARIS_ARRONDISSEMENT_CODES:
            paris_seen.add(code)
            for year in YEARS:
                value = populations[year]
                if value is None or value <= 0:
                    paris_invalid = True
                else:
                    paris_populations[year] += value
            continue

        if code not in commune_by_code:
            unmatched.append({
                "source_code": code,
                "departement": department,
                "libelle": record["libelle"],
                "reason": "no_commune_match",
            })
            continue
        if code in matched:
            raise ValueError(f"Plusieurs lignes INSEE pour le code communal {code}")
        growth = _cagr(populations)
        if growth is None:
            invalid_population_codes.add(code)
        matched[code] = {
            "code": code,
            "growth_cagr_pct": "" if growth is None else f"{growth:.10f}",
            "source_code": code,
            "match_method": "direct",
        }

    if paris_seen:
        if paris_seen != PARIS_ARRONDISSEMENT_CODES:
            missing = sorted(PARIS_ARRONDISSEMENT_CODES.difference(paris_seen))
            raise ValueError(f"Arrondissements de Paris manquants dans la source: {missing}")
        if "75056" in matched:
            raise ValueError("La source contient à la fois Paris et ses arrondissements")
        growth = None if paris_invalid else _cagr(paris_populations)
        if growth is None:
            invalid_population_codes.add("75056")
        matched["75056"] = {
            "code": "75056",
            "growth_cagr_pct": "" if growth is None else f"{growth:.10f}",
            "source_code": "75101-75120",
            "match_method": "paris_arrondissements_aggregated",
        }

    base_codes_without_population = sorted(set(commune_by_code).difference(matched))
    output_rows = []
    for code in sorted(commune_by_code):
        output_rows.append(matched.get(code, {
            "code": code,
            "growth_cagr_pct": "",
            "source_code": "",
            "match_method": "missing",
        }))

    valid_values = [float(row["growth_cagr_pct"]) for row in output_rows if row["growth_cagr_pct"]]
    median = statistics.median(valid_values) if valid_values else None
    metadata = {
        "source": _source_name(source),
        "source_sha256": source_hash,
        "source_sheet": "pop_1876_2025",
        "source_rows": source_row_count,
        "period": {
            "start_year": 2019,
            "end_year": 2025,
            "interval_years": 6,
            "population_columns": [f"PMUN{year}" for year in YEARS],
        },
        "formula": "100 * ((PMUN2025 / PMUN2019) ** (1/6) - 1)",
        "growth_column": "growth_cagr_pct",
        "base_commune_count": len(commune_by_code),
        "matched_commune_count": len(output_rows),
        "valid_growth_count": len(valid_values),
        "invalid_growth_count": len(output_rows) - len(valid_values),
        "median_commune_growth_cagr_pct": median,
        "minimum_commune_growth_cagr_pct": min(valid_values) if valid_values else None,
        "maximum_commune_growth_cagr_pct": max(valid_values) if valid_values else None,
        "base_codes_without_population": base_codes_without_population,
        "invalid_population_codes": sorted(invalid_population_codes),
        "unmatched_count": len(unmatched),
        "unmatched_by_reason": dict(sorted(Counter(row["reason"] for row in unmatched).items())),
        "paris_aggregation": {
            "target_code": "75056",
            "source_codes": sorted(paris_seen),
            "method": "Somme des populations des 20 arrondissements avant calcul du CAGR.",
        },
        "missing_values": (
            "Les communes sans population positive sur toute la période ou sans ligne INSEE "
            "ont une croissance vide et sont exclues lorsque le filtre est actif."
        ),
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / OUTPUT.name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(output_rows)
    with (output_dir / UNMATCHED.name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=UNMATCHED_FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(unmatched)
    (output_dir / METADATA.name).write_text(
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return metadata


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=SOURCE)
    parser.add_argument("--communes", type=Path, default=COMMUNES)
    parser.add_argument("--output-dir", type=Path, default=OUTPUT_DIR)
    args = parser.parse_args()
    metadata = process_file(args.source, args.output_dir, args.communes)
    print(json.dumps({
        "source_rows": metadata["source_rows"],
        "matched_communes": metadata["matched_commune_count"],
        "valid_growth": metadata["valid_growth_count"],
        "median_cagr_pct": metadata["median_commune_growth_cagr_pct"],
        "unmatched": metadata["unmatched_count"],
        "output": str(args.output_dir / OUTPUT.name),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
