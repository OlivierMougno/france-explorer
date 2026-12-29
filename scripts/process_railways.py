"""Clean the SNCF station list and report coordinate dispersion by station."""

from __future__ import annotations

import csv
import json
import math
import statistics
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rasterio.warp import transform


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE = PROJECT_ROOT / "data" / "railways" / "raw" / "liste-des-gares.geojson"
OUTPUT = PROJECT_ROOT / "data" / "railways" / "processed" / "stations_voyageurs.geojson"
DISPERSION_REPORT = PROJECT_ROOT / "data" / "railways" / "processed" / "dispersion_gares.csv"
METADATA = PROJECT_ROOT / "data" / "railways" / "processed" / "metadata.json"
DISPERSION_WARNING_METRES = 250.0


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def _coordinates_l93(feature: dict[str, Any]) -> tuple[float, float]:
    properties = feature.get("properties") or {}
    try:
        x, y = float(properties["x_l93"]), float(properties["y_l93"])
        if math.isfinite(x) and math.isfinite(y):
            return x, y
    except (KeyError, TypeError, ValueError):
        pass

    coordinates = (feature.get("geometry") or {}).get("coordinates")
    if not coordinates or len(coordinates) < 2:
        raise ValueError("Enregistrement sans coordonnées x_l93/y_l93 ni géométrie valide")
    xs, ys = transform("EPSG:4326", "EPSG:2154", [float(coordinates[0])], [float(coordinates[1])])
    return xs[0], ys[0]


def _dispersion(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    """Return median coordinates, max radius from median, and max pairwise span."""
    x = statistics.median(point[0] for point in points)
    y = statistics.median(point[1] for point in points)
    radius = max((math.hypot(px - x, py - y) for px, py in points), default=0.0)
    span = max(
        (math.hypot(points[i][0] - points[j][0], points[i][1] - points[j][1])
         for i in range(len(points)) for j in range(i)),
        default=0.0,
    )
    return x, y, radius, span


def process(source: Path = SOURCE) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    with source.open(encoding="utf-8") as file:
        collection = json.load(file)

    traveller_features = [
        feature for feature in collection.get("features", [])
        if _text((feature.get("properties") or {}).get("voyageurs")).upper() == "O"
    ]
    grouped: dict[tuple[str, str], list[tuple[dict[str, Any], tuple[float, float]]]] = defaultdict(list)
    fallback_counts = Counter()

    for row_number, feature in enumerate(traveller_features, start=1):
        properties = feature.get("properties") or {}
        idgaia = _text(properties.get("idgaia"))
        code_uic = _text(properties.get("code_uic"))
        if idgaia:
            key = ("idgaia", idgaia)
        elif code_uic:
            key = ("code_uic", code_uic)
            fallback_counts["code_uic"] += 1
        else:
            key = ("source_row", str(row_number))
            fallback_counts["source_row"] += 1
        grouped[key].append((feature, _coordinates_l93(feature)))

    cleaned: list[dict[str, Any]] = []
    dispersion_rows: list[dict[str, Any]] = []
    source_count_with_freight = 0
    station_count_with_freight = 0

    for key in sorted(grouped):
        rows = grouped[key]
        source_properties = [feature.get("properties") or {} for feature, _ in rows]
        points = [coordinates for _, coordinates in rows]
        x_l93, y_l93, radius, span = _dispersion(points)
        longitude, latitude = transform("EPSG:2154", "EPSG:4326", [x_l93], [y_l93])

        names = Counter(_text(properties.get("libelle")) for properties in source_properties)
        names.pop("", None)
        communes = sorted({_text(properties.get("commune")) for properties in source_properties} - {""})
        commune_counts = Counter(_text(properties.get("commune")) for properties in source_properties)
        commune_counts.pop("", None)
        main_commune = sorted(
            (commune for commune, count in commune_counts.items()
             if count == max(commune_counts.values(), default=0)),
        )[0] if commune_counts else ""
        uics = sorted({_text(properties.get("code_uic")) for properties in source_properties} - {""})
        idgaias = sorted({_text(properties.get("idgaia")) for properties in source_properties} - {""})
        frets = sorted({_text(properties.get("fret")).upper() for properties in source_properties} - {""})
        source_count_with_freight += sum(_text(p.get("fret")).upper() == "O" for p in source_properties)
        has_freight = "O" in frets
        station_count_with_freight += has_freight

        properties = {
            "idgaia": idgaias[0] if idgaias else None,
            "code_uic": uics[0] if uics else None,
            "code_uics": uics,
            "libelle": names.most_common(1)[0][0] if names else "Gare sans nom",
            "commune": main_commune or None,
            "communes": communes,
            "voyageurs": "O",
            "fret": "O" if has_freight else ("N" if "N" in frets else None),
            "fret_values": frets,
            "source_records": len(rows),
            "coordinate_radius_m": round(radius, 3),
            "coordinate_span_m": round(span, 3),
            "dispersion_flag": span > DISPERSION_WARNING_METRES,
            "x_l93": round(x_l93, 3),
            "y_l93": round(y_l93, 3),
            "id_strategy": key[0],
        }
        cleaned.append({
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [round(longitude[0], 8), round(latitude[0], 8)]},
            "properties": properties,
        })
        dispersion_rows.append({
            "idgaia": properties["idgaia"],
            "code_uic": properties["code_uic"],
            "libelle": properties["libelle"],
            "commune": properties["commune"],
            "source_records": len(rows),
            "coordinate_radius_m": round(radius, 3),
            "coordinate_span_m": round(span, 3),
            "dispersion_flag": properties["dispersion_flag"],
            "x_l93": round(x_l93, 3),
            "y_l93": round(y_l93, 3),
        })

    metadata = {
        "source": "liste-des-gares.geojson",
        "selection": "voyageurs = O; fret = O est conservé",
        "source_record_count": len(collection.get("features", [])),
        "traveller_record_count": len(traveller_features),
        "station_count": len(cleaned),
        "station_groups_with_repeated_source_records": sum(row["source_records"] > 1 for row in dispersion_rows),
        "source_records_beyond_one_per_station": sum(row["source_records"] - 1 for row in dispersion_rows),
        "maximum_records_per_station": max(row["source_records"] for row in dispersion_rows),
        "stations_with_multiple_communes": sum(len(feature["properties"]["communes"]) > 1 for feature in cleaned),
        "stations_with_freight": station_count_with_freight,
        "source_traveller_records_with_freight": source_count_with_freight,
        "grouping": "idgaia; code_uic en repli; ligne source si les deux identifiants sont absents",
        "representative_point": "médiane de x_l93/y_l93 en EPSG:2154, géométrie de sortie en EPSG:4326",
        "dispersion_metric": "distance maximale entre deux enregistrements du groupe, en EPSG:2154",
        "dispersion_warning_threshold_m": DISPERSION_WARNING_METRES,
        "dispersion_warning_station_count": sum(row["dispersion_flag"] for row in dispersion_rows),
        "commune_rule": "commune la plus fréquente; toutes les valeurs conservées dans communes; égalité départagée par ordre alphabétique",
        "fallback_group_counts": dict(fallback_counts),
        "limitation": "voyageurs = O signale un référencement voyageurs dans le jeu SNCF; cela ne prouve pas une desserte commerciale actuellement effective.",
        "coordinate_system": "EPSG:4326 (GeoJSON geometry); x_l93/y_l93 retained in station properties for metric spatial indexing in EPSG:2154",
    }
    return cleaned, {"metadata": metadata, "dispersion_rows": dispersion_rows}


def main() -> None:
    if not SOURCE.is_file():
        raise FileNotFoundError(f"Fichier SNCF absent : {SOURCE}")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    stations, details = process()
    with OUTPUT.open("w", encoding="utf-8", newline="\n") as file:
        json.dump({"type": "FeatureCollection", "features": stations}, file, ensure_ascii=False, separators=(",", ":"))
        file.write("\n")
    with DISPERSION_REPORT.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(details["dispersion_rows"][0]))
        writer.writeheader()
        writer.writerows(details["dispersion_rows"])
    with METADATA.open("w", encoding="utf-8", newline="\n") as file:
        json.dump(details["metadata"], file, ensure_ascii=False, indent=2)
        file.write("\n")

    print(f"Enregistrements voyageurs : {details['metadata']['traveller_record_count']}")
    print(f"Gares après regroupement : {len(stations)}")
    print(f"Gares signalées (> {DISPERSION_WARNING_METRES:.0f} m) : {details['metadata']['dispersion_warning_station_count']}")
    print(f"GeoJSON nettoyé : {OUTPUT}")
    print(f"Rapport de dispersion : {DISPERSION_REPORT}")


if __name__ == "__main__":
    main()
