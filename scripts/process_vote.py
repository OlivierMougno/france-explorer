"""Process the 2024 first-round communal vote into extreme-right percentages."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "vote" / "raw" / "legislatives-2024-1er-tour-par-commune.csv"
COMMUNES = PROJECT_ROOT / "data" / "commune" / "processed" / "communes.geojson"
OUTPUT_DIR = PROJECT_ROOT / "data" / "vote" / "processed"
OUTPUT = OUTPUT_DIR / "legislatives_2024_rn_exd.csv"
UNMATCHED = OUTPUT_DIR / "unmatched_votes.csv"
METADATA = OUTPUT_DIR / "metadata.json"
METROPOLITAN_DEPARTMENTS = frozenset(
    [f"{number:02d}" for number in range(1, 96)] + ["2A", "2B"]
)
OUTPUT_FIELDS = ("code", "rn_exd_pct_expresses", "source_code", "match_method")
UNMATCHED_FIELDS = ("source_code", "departement", "libelle", "reason")
TARGET_NUANCES = frozenset({"RN", "EXD", "UXD"})


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _normalize_department(value: Any) -> str:
    department = _text(value)
    return department.zfill(2) if department.isdigit() and len(department) == 1 else department


def _normalize_name(value: Any) -> str:
    text = unicodedata.normalize("NFKD", _text(value))
    text = "".join(character for character in text if not unicodedata.combining(character))
    return re.sub(r"[^a-z0-9]", "", text.casefold())


def _parse_integer(value: Any) -> int:
    text = _text(value).replace(" ", "").replace("\u00a0", "")
    return int(text) if text else 0


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _load_commune_reference(path: Path):
    with path.open(encoding="utf-8") as source:
        features = json.load(source).get("features", [])
    by_code: dict[str, dict[str, str]] = {}
    name_index: dict[tuple[str, str], list[str]] = defaultdict(list)
    for feature in features:
        properties = feature.get("properties") or {}
        code = _text(properties.get("code"))
        if not code or code in by_code:
            raise ValueError(f"Code communal absent ou dupliqué dans {path}: {code}")
        department = _normalize_department(properties.get("departement"))
        name = _text(properties.get("nom"))
        by_code[code] = {"nom": name, "departement": department}
        name_index[(department, _normalize_name(name))].append(code)
    return by_code, name_index


def _match_code(source_code: str, department: str, commune_by_code: dict):
    if source_code in commune_by_code:
        return source_code, "direct"
    if (
        department in {f"{number:02d}" for number in range(1, 10)}
        and source_code.isdigit()
        and len(source_code) >= 3
    ):
        candidate = department + source_code[-3:].zfill(3)
        if candidate in commune_by_code:
            return candidate, "normalized_code"
    return None, None


def _source_name(path: Path) -> str:
    try:
        return str(path.relative_to(PROJECT_ROOT))
    except ValueError:
        return str(path)


def process_file(
    source: Path = SOURCE,
    output_dir: Path = OUTPUT_DIR,
    communes_path: Path = COMMUNES,
) -> dict[str, Any]:
    """Process the wide source CSV without modifying it."""
    source_hash = _sha256(source)
    commune_by_code, name_index = _load_commune_reference(communes_path)
    matched_rows: list[dict[str, str]] = []
    unmatched_rows: list[dict[str, str]] = []
    seen_targets: dict[str, str] = {}
    source_row_count = 0
    rn_occurrences = 0
    exd_occurrences = 0
    uxd_occurrences = 0
    rows_with_rn_exd = 0
    rows_with_uxd = 0
    rows_with_target_nuance = 0
    rows_with_both = 0
    zero_expressed_rows = 0

    with source.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file, delimiter=";")
        fieldnames = reader.fieldnames or []
        required = {"Code commune", "Code département", "Libellé commune", "Exprimés"}
        missing = required.difference(fieldnames)
        if missing:
            raise ValueError(f"Colonnes obligatoires absentes: {sorted(missing)}")
        panels = []
        for field in fieldnames:
            match = re.fullmatch(r"Nuance candidat (\d+)", field or "")
            if match:
                panels.append((field, match.group(1)))
        if not panels:
            raise ValueError("Aucune colonne Nuance candidat trouvée")

        for row in reader:
            source_row_count += 1
            source_code = _text(row.get("Code commune"))
            department = _normalize_department(row.get("Code département"))
            name = _text(row.get("Libellé commune"))
            row_total = 0
            row_has_rn = False
            row_has_exd = False
            row_has_uxd = False
            for field, number in panels:
                nuance = _text(row.get(field))
                if nuance not in TARGET_NUANCES:
                    continue
                if nuance == "RN":
                    rn_occurrences += 1
                    row_has_rn = True
                elif nuance == "EXD":
                    exd_occurrences += 1
                    row_has_exd = True
                else:
                    uxd_occurrences += 1
                    row_has_uxd = True
                row_total += _parse_integer(row.get(f"Voix {number}"))
            if row_has_rn or row_has_exd:
                rows_with_rn_exd += 1
            if row_has_uxd:
                rows_with_uxd += 1
            if row_has_rn or row_has_exd or row_has_uxd:
                rows_with_target_nuance += 1
            if row_has_rn and row_has_exd:
                rows_with_both += 1
            expressed = _parse_integer(row.get("Exprimés"))
            if expressed == 0:
                zero_expressed_rows += 1

            if department not in METROPOLITAN_DEPARTMENTS:
                unmatched_rows.append({
                    "source_code": source_code,
                    "departement": department,
                    "libelle": name,
                    "reason": "non_metropolitan",
                })
                continue

            target, method = _match_code(source_code, department, commune_by_code)
            if target is None:
                candidates = name_index.get((department, _normalize_name(name)), [])
                if len(candidates) == 1:
                    target = candidates[0]
                    method = "name_fallback"
            if target is None:
                unmatched_rows.append({
                    "source_code": source_code,
                    "departement": department,
                    "libelle": name,
                    "reason": "no_commune_match",
                })
                continue
            if target in seen_targets:
                raise ValueError(
                    f"Plusieurs lignes de vote pour le code {target}: "
                    f"{seen_targets[target]} et {source_code}"
                )
            seen_targets[target] = source_code
            percentage = None if expressed <= 0 else 100.0 * row_total / expressed
            matched_rows.append({
                "code": target,
                "rn_exd_pct_expresses": "" if percentage is None else f"{percentage:.10f}",
                "source_code": source_code,
                "match_method": method,
            })

    matched_rows.sort(key=lambda row: row["code"])
    base_codes_without_vote = sorted(set(commune_by_code).difference(seen_targets))
    fallback_matches = [
        {"source_code": row["source_code"], "code": row["code"]}
        for row in matched_rows
        if row["match_method"] == "name_fallback"
    ]
    metadata = {
        "source": _source_name(source),
        "source_sha256": source_hash,
        "source_rows": source_row_count,
        "candidate_panels": len(panels),
        "rn_occurrences": rn_occurrences,
        "exd_occurrences": exd_occurrences,
        "uxd_occurrences": uxd_occurrences,
        "rows_with_rn_or_exd": rows_with_rn_exd,
        "rows_with_uxd": rows_with_uxd,
        "rows_with_rn_exd_or_uxd": rows_with_target_nuance,
        "rows_with_both_rn_and_exd": rows_with_both,
        "zero_expressed_rows": zero_expressed_rows,
        "included_nuances": sorted(TARGET_NUANCES),
        "formula": "100 * (somme des voix RN + EXD + UXD) / Exprimés",
        "denominator": "Exprimés",
        "value_column": "rn_exd_pct_expresses (conservé pour compatibilité ; contient RN + EXD + UXD)",
        "matched_commune_count": len(matched_rows),
        "base_commune_count": len(commune_by_code),
        "base_codes_without_vote": base_codes_without_vote,
        "unmatched_count": len(unmatched_rows),
        "unmatched_by_reason": dict(sorted(Counter(
            row["reason"] for row in unmatched_rows
        ).items())),
        "fallback_matches": fallback_matches,
        "code_normalization": {
            "department": "Les codes départementaux à un chiffre sont complétés avec un zéro.",
            "commune": "Correspondance directe puis département + trois derniers chiffres pour 01 à 09.",
            "fallback": "Unique correspondance département + nom normalisé, sinon exclusion.",
        },
        "missing_values": (
            "Les communes sans vote rattaché ou sans suffrage exprimé sont exclues "
            "lorsque le filtre de vote est actif."
        ),
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    with (output_dir / OUTPUT.name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=OUTPUT_FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(matched_rows)
    with (output_dir / UNMATCHED.name).open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=UNMATCHED_FIELDS, delimiter=";", lineterminator="\n")
        writer.writeheader()
        writer.writerows(unmatched_rows)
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
        "base_without_vote": len(metadata["base_codes_without_vote"]),
        "unmatched": metadata["unmatched_count"],
        "output": str(args.output_dir / OUTPUT.name),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
