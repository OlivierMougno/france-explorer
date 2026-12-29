"""Process the Drees APL ODS into communal generalist and <=62 indicators."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from zipfile import ZipFile


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "apl" / "raw" / "Indicateur d'APL aux médecins généralistes.ods"
COMMUNES = PROJECT_ROOT / "data" / "commune" / "processed" / "communes.geojson"
OUTPUT_DIR = PROJECT_ROOT / "data" / "apl" / "processed"
OUTPUT = OUTPUT_DIR / "apl_communes_2024.csv"
UNMATCHED = OUTPUT_DIR / "unmatched_apl.csv"
METADATA = OUTPUT_DIR / "metadata.json"
SHEET_NAME = "APL 2024"
METROPOLITAN_DEPARTMENTS = frozenset(
    [f"{number:02d}" for number in range(1, 96)] + ["2A", "2B"]
)
SPECIAL_GROUPS = {
    "75056": frozenset(f"751{number:02d}" for number in range(1, 21)),
    "13055": frozenset(f"132{number:02d}" for number in range(1, 17)),
    "69123": frozenset(f"693{number:02d}" for number in range(81, 90)),
}
SPECIAL_BY_CODE = {
    code: target for target, codes in SPECIAL_GROUPS.items() for code in codes
}
OUTPUT_FIELDS = (
    "code", "apl_generalists", "apl_generalists_62_or_less", "source_code", "match_method",
)
UNMATCHED_FIELDS = ("source_code", "departement", "libelle", "reason")
NAMESPACES = {
    "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
    "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
    "text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
}


def _q(prefix: str, name: str) -> str:
    return f"{{{NAMESPACES[prefix]}}}{name}"


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _normalize_code(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = _text(value)
    return text.zfill(5) if text.isdigit() else text


def _department(code: str) -> str:
    return code[:3] if code.startswith("97") else code[:2]


def _number(value: Any) -> float | None:
    if value is None or not _text(value):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        text = _text(value).replace(" ", "").replace("\u00a0", "").replace(",", ".")
        try:
            result = float(text)
        except ValueError as error:
            raise ValueError(f"Valeur APL/ODS invalide: {value!r}") from error
    if not math.isfinite(result) or result < 0:
        raise ValueError(f"Valeur APL/ODS invalide: {value!r}")
    return result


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


def _cell_value(cell) -> str:
    value = cell.get(_q("office", "value"))
    if value is not None:
        return value
    return "\n".join(
        "".join(paragraph.itertext())
        for paragraph in cell.findall(".//" + _q("text", "p"))
    )


def _row_values(row, limit: int = 8) -> list[str]:
    values: list[str] = []
    for cell in row:
        if cell.tag not in {_q("table", "table-cell"), _q("table", "covered-table-cell")}:
            continue
        value = _cell_value(cell)
        repeat = int(cell.get(_q("table", "number-columns-repeated"), "1"))
        if len(values) < limit:
            values.extend([value] * min(repeat, limit - len(values)))
    return values


def _iter_ods_rows(path: Path):
    """Yield non-empty rows from the APL sheet, expanding ODS repeats."""
    with ZipFile(path) as archive:
        with archive.open("content.xml") as source:
            current_sheet = None
            for event, element in ET.iterparse(source, events=("start", "end")):
                if event == "start" and element.tag == _q("table", "table"):
                    current_sheet = element.get(_q("table", "name"))
                elif event == "end" and element.tag == _q("table", "table-row"):
                    if current_sheet == SHEET_NAME:
                        values = _row_values(element)
                        if any(value.strip() for value in values):
                            repeat = int(element.get(_q("table", "number-rows-repeated"), "1"))
                            for _ in range(repeat):
                                yield values
                    element.clear()
                elif event == "end" and element.tag == _q("table", "table"):
                    current_sheet = None
                    element.clear()


def _read_records(path: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    header_found = False
    for values in _iter_ods_rows(path):
        if not header_found:
            if values and values[0] == "Code commune INSEE":
                if len(values) < 5 or "62 ans ou moins" not in values[4]:
                    raise ValueError("La colonne E du ODS ne correspond pas aux médecins de 62 ans ou moins")
                header_found = True
            continue
        if len(values) < 8:
            continue
        code = _normalize_code(values[0])
        if not re.fullmatch(r"[0-9A-Z]{5}", code):
            continue
        records.append({
            "code": code,
            "name": values[1],
            "apl": _number(values[2]),
            "apl_62": _number(values[4]),
            "population_standardized": _number(values[6]),
            "population_total": _number(values[7]),
        })
    if not header_found:
        raise ValueError("En-tête du ODS APL introuvable")
    return records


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


def _weighted_mean(records: list[dict[str, Any]], key: str) -> float | None:
    pairs = [
        (record[key], record["population_standardized"])
        for record in records
        if record[key] is not None
        and record["population_standardized"] is not None
        and record["population_standardized"] > 0
    ]
    if not pairs:
        return None
    return sum(value * weight for value, weight in pairs) / sum(weight for _, weight in pairs)


def _aggregate_group(records: list[dict[str, Any]], key: str) -> float | None:
    if any(
        record[key] is None or record["population_standardized"] is None
        or record["population_standardized"] < 0
        for record in records
    ):
        return None
    denominator = sum(record["population_standardized"] for record in records)
    if denominator <= 0:
        return None
    return sum(
        record[key] * record["population_standardized"] for record in records
    ) / denominator


def _weighted_output_mean(rows: list[dict[str, Any]], weights: dict[str, float], key: str) -> float | None:
    pairs = [
        (row[key], weights[row["code"]])
        for row in rows
        if row[key] is not None and weights.get(row["code"], 0) > 0
    ]
    if not pairs:
        return None
    return sum(value * weight for value, weight in pairs) / sum(weight for _, weight in pairs)


def process_file(
    source: Path = SOURCE,
    output_dir: Path = OUTPUT_DIR,
    communes_path: Path = COMMUNES,
) -> dict[str, Any]:
    source_hash = _sha256(source)
    commune_by_code = _load_commune_reference(communes_path)
    records = _read_records(source)
    matched: dict[str, dict[str, Any]] = {}
    unmatched: list[dict[str, str]] = []
    weights: dict[str, float] = {}
    invalid_codes: set[str] = set()
    grouped: dict[str, list[dict[str, Any]]] = {target: [] for target in SPECIAL_GROUPS}

    for record in records:
        code = record["code"]
        department = _department(code)
        if code in SPECIAL_BY_CODE:
            grouped[SPECIAL_BY_CODE[code]].append(record)
            continue
        if department not in METROPOLITAN_DEPARTMENTS:
            unmatched.append({
                "source_code": code,
                "departement": department,
                "libelle": record["name"],
                "reason": "non_metropolitan",
            })
            continue
        if code not in commune_by_code:
            unmatched.append({
                "source_code": code,
                "departement": department,
                "libelle": record["name"],
                "reason": "no_commune_match",
            })
            continue
        if code in matched:
            raise ValueError(f"Plusieurs lignes APL pour le code communal {code}")
        matched[code] = {
            "code": code,
            "apl": record["apl"],
            "apl_62": record["apl_62"],
            "source_code": code,
            "match_method": "direct",
        }
        weights[code] = record["population_standardized"] or 0.0
        if record["apl"] is None or record["apl_62"] is None:
            invalid_codes.add(code)

    aggregation_metadata = {}
    for target, expected_codes in SPECIAL_GROUPS.items():
        group = grouped[target]
        found_codes = {record["code"] for record in group}
        if found_codes != expected_codes:
            raise ValueError(
                f"Arrondissements incomplets pour {target}: "
                f"manquants={sorted(expected_codes.difference(found_codes))}"
            )
        if target in matched:
            raise ValueError(f"La source contient à la fois {target} et ses arrondissements")
        matched[target] = {
            "code": target,
            "apl": _aggregate_group(group, "apl"),
            "apl_62": _aggregate_group(group, "apl_62"),
            "source_code": "-".join(sorted(expected_codes)),
            "match_method": "arrondissements_aggregated",
        }
        weights[target] = sum(record["population_standardized"] or 0.0 for record in group)
        if matched[target]["apl"] is None or matched[target]["apl_62"] is None:
            invalid_codes.add(target)
        aggregation_metadata[target] = {
            "source_codes": sorted(expected_codes),
            "method": "Moyenne pondérée par la population standardisée 2022 (colonne G).",
        }

    base_codes_without_apl = sorted(set(commune_by_code).difference(matched))
    output_rows = []
    for code in sorted(commune_by_code):
        output_rows.append(matched.get(code, {
            "code": code,
            "apl": None,
            "apl_62": None,
            "source_code": "",
            "match_method": "missing",
        }))

    metropolitan_records = [
        record for record in records if _department(record["code"]) in METROPOLITAN_DEPARTMENTS
    ]
    metadata = {
        "source": _source_name(source),
        "source_sha256": source_hash,
        "source_sheet": SHEET_NAME,
        "source_rows": len(records),
        "indicator_year": 2024,
        "unit": "Consultations/visites accessibles par habitant standardisé",
        "columns": {
            "global": "C",
            "62_or_less": "E",
            "standardized_population_weight": "G",
        },
        "base_commune_count": len(commune_by_code),
        "matched_commune_count": len(matched),
        "output_commune_count": len(output_rows),
        "valid_apl_count": sum(row["apl"] is not None for row in output_rows),
        "valid_apl_62_count": sum(row["apl_62"] is not None for row in output_rows),
        "base_codes_without_apl": base_codes_without_apl,
        "invalid_apl_codes": sorted(invalid_codes),
        "unmatched_count": len(unmatched),
        "unmatched_by_reason": dict(sorted(Counter(row["reason"] for row in unmatched).items())),
        "aggregations": aggregation_metadata,
        "weighted_means": {
            "source_all": {
                "apl_generalists": _weighted_mean(records, "apl"),
                "apl_62_or_less": _weighted_mean(records, "apl_62"),
                "weight": "Population standardisée 2022 (colonne G)",
            },
            "metropolitan_source": {
                "apl_generalists": _weighted_mean(metropolitan_records, "apl"),
                "apl_62_or_less": _weighted_mean(metropolitan_records, "apl_62"),
                "weight": "Population standardisée 2022 (colonne G)",
            },
            "processed_metropolitan": {
                "apl_generalists": _weighted_output_mean(output_rows, weights, "apl"),
                "apl_62_or_less": _weighted_output_mean(output_rows, weights, "apl_62"),
                "weight": "Population standardisée 2022 (colonne G)",
            },
        },
        "interpretation": {
            "under_2_5": "Sous-doté",
            "2_5_to_4": "Moyennement doté",
            "above_4": "Suffisamment doté",
            "age_reference": "62 ans, âge de référence retenu pour l’indicateur",
            "source_label": "Drees, chiffres 2024",
        },
        "missing_values": (
            "Les communes absentes du ODS ou sans valeur exploitable ont des champs vides "
            "et sont exclues lorsque le filtre APL est actif."
        ),
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / OUTPUT.name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        for row in output_rows:
            writer.writerow({
                "code": row["code"],
                "apl_generalists": "" if row["apl"] is None else f"{row['apl']:.10f}",
                "apl_generalists_62_or_less": "" if row["apl_62"] is None else f"{row['apl_62']:.10f}",
                "source_code": row["source_code"],
                "match_method": row["match_method"],
            })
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
        "output_communes": metadata["output_commune_count"],
        "unmatched": metadata["unmatched_count"],
        "means": metadata["weighted_means"]["source_all"],
        "output": str(args.output_dir / OUTPUT.name),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
