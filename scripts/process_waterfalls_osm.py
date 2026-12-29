"""Prepare an auditable first waterfall dataset from the saved OSM response."""
from __future__ import annotations

import csv
import json
import math
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "data/waterfalls/raw/osm_waterfalls.json"
OUTPUT = ROOT / "data/waterfalls/processed/cascades.geojson"
ANOMALIES = ROOT / "data/waterfalls/processed/anomalies.csv"
METADATA = ROOT / "data/waterfalls/processed/metadata.json"
SAME_NAME_LIMIT_M = 250.0
COLOCATION_LIMIT_M = 10.0


def normalize_name(value: str) -> str:
    value = unicodedata.normalize("NFKD", value.casefold())
    value = "".join(char for char in value if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", value).strip()


def distance_m(a: dict, b: dict) -> float:
    lat1, lat2 = math.radians(a["lat"]), math.radians(b["lat"])
    dlat = lat2 - lat1
    dlon = math.radians(b["lon"] - a["lon"])
    h = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return 6_371_008.8 * 2 * math.asin(min(1.0, math.sqrt(h)))


def parse_measurement(raw: str | None) -> tuple[float | None, bool, str]:
    """Parse a simple metric or feet value, retaining approximation and raw text."""
    if raw is None or not str(raw).strip():
        return None, False, "missing"
    text = str(raw).strip()
    approximate = bool(re.match(r"^(?:ca\.?|circa|approx\.?|about|~|≈)\s*", text, re.I))
    cleaned = re.sub(r"^(?:ca\.?|circa|approx\.?|about|~|≈)\s*", "", text, flags=re.I)
    match = re.fullmatch(
        r"([0-9]+(?:[.,][0-9]+)?)\s*(m|metre|metres|meter|meters|ft|feet|foot|')?",
        cleaned,
        flags=re.I,
    )
    if not match:
        return None, approximate, "unparsed"
    value = float(match.group(1).replace(",", "."))
    unit = (match.group(2) or "m").casefold()
    if unit in {"ft", "feet", "foot", "'"}:
        value *= 0.3048
    return value, approximate, "approximate" if approximate else "parsed"


def anomaly(rows: list[dict], kind: str, *, osm_type="", osm_id="", paired_type="", paired_id="", name="", wikidata="", distance=None, details="", action="review") -> None:
    rows.append({
        "anomaly_type": kind,
        "osm_type": osm_type,
        "osm_id": osm_id,
        "paired_osm_type": paired_type,
        "paired_osm_id": paired_id,
        "name": name,
        "wikidata": wikidata,
        "distance_m": "" if distance is None else round(distance, 2),
        "details": details,
        "action": action,
    })


def process() -> tuple[dict, list[dict], dict]:
    source = json.loads(SOURCE.read_text(encoding="utf-8"))
    elements = source.get("elements", [])
    nodes = [
        obj for obj in elements
        if obj.get("type") == "node" and (obj.get("tags") or {}).get("waterway") == "waterfall"
    ]
    ways = [obj for obj in elements if obj.get("type") == "way"]
    relations = [obj for obj in elements if obj.get("type") == "relation"]
    excluded = [obj for obj in nodes if (obj.get("tags") or {}).get("waterfall") == "artificial"]
    kept = [obj for obj in nodes if obj not in excluded]
    anomalies: list[dict] = []

    for obj in ways:
        tags = obj.get("tags") or {}
        anomaly(anomalies, "way_not_converted", osm_type="way", osm_id=obj["id"],
                name=tags.get("name", ""), wikidata=tags.get("wikidata", ""),
                details="Objet linéaire conservé hors GeoJSON ponctuel; interprétation à examiner.")
    for obj in relations:
        anomaly(anomalies, "relation_not_converted", osm_type="relation", osm_id=obj["id"],
                details="Relation conservée hors GeoJSON ponctuel.")
    for obj in excluded:
        tags = obj.get("tags") or {}
        anomaly(anomalies, "explicit_artificial_excluded", osm_type="node", osm_id=obj["id"],
                name=tags.get("name", ""), wikidata=tags.get("wikidata", ""),
                details="waterfall=artificial", action="excluded")

    infra_terms = re.compile(r"canal|conduit|ouvrage|barrage|deversoir|epanchoir|centrale|hydroelectrique|artificiel|artificial", re.I)
    suspicious = []
    for obj in kept:
        tags = obj.get("tags") or {}
        searchable = normalize_name(" ".join(str(tags.get(key, "")) for key in ("name", "description", "note")))
        reasons = []
        if tags.get("man_made"):
            reasons.append("man_made=" + tags["man_made"])
        if tags.get("barrier") or tags.get("waterway") in {"weir", "dam"}:
            reasons.append("infrastructure tag")
        if infra_terms.search(searchable):
            reasons.append("nom/description mentionne un ouvrage hydraulique")
        if reasons:
            suspicious.append(obj)
            anomaly(anomalies, "possible_artificial_feature", osm_type="node", osm_id=obj["id"],
                    name=tags.get("name", ""), wikidata=tags.get("wikidata", ""),
                    details="; ".join(reasons) + "; conservé faute de preuve suffisante.")

    # Record possible duplicate relationships, but do not merge any nodes.
    by_name: dict[str, list[dict]] = defaultdict(list)
    by_wikidata: dict[str, list[dict]] = defaultdict(list)
    for obj in kept:
        tags = obj.get("tags") or {}
        name = tags.get("name") or tags.get("name:fr")
        if name and normalize_name(name):
            by_name[normalize_name(name)].append(obj)
        if tags.get("wikidata"):
            by_wikidata[tags["wikidata"]].append(obj)
    same_name_pairs = set()
    for norm, group in by_name.items():
        for i, first in enumerate(group):
            for second in group[:i]:
                distance = distance_m(first, second)
                if distance <= SAME_NAME_LIMIT_M:
                    pair = tuple(sorted((first["id"], second["id"])))
                    same_name_pairs.add(pair)
                    anomaly(anomalies, "same_name_nearby", osm_type="node", osm_id=first["id"],
                            paired_type="node", paired_id=second["id"],
                            name=(first.get("tags") or {}).get("name", norm),
                            distance=distance, details=f"Nom normalisé identique; seuil {SAME_NAME_LIMIT_M:g} m.")
    wikidata_pairs = set()
    for qid, group in by_wikidata.items():
        for i, first in enumerate(group):
            for second in group[:i]:
                pair = tuple(sorted((first["id"], second["id"])))
                wikidata_pairs.add(pair)
                anomaly(anomalies, "shared_wikidata_id", osm_type="node", osm_id=first["id"],
                        paired_type="node", paired_id=second["id"], wikidata=qid,
                        distance=distance_m(first, second),
                        details="Identifiant Wikidata partagé; aucune fusion automatique.")
    colocated_pairs = set()
    for i, first in enumerate(kept):
        for second in kept[:i]:
            distance = distance_m(first, second)
            if distance <= COLOCATION_LIMIT_M:
                pair = tuple(sorted((first["id"], second["id"])))
                colocated_pairs.add(pair)
                anomaly(anomalies, "spatial_coincidence", osm_type="node", osm_id=first["id"],
                        paired_type="node", paired_id=second["id"],
                        name=(first.get("tags") or {}).get("name", ""),
                        distance=distance, details=f"Points distants de <= {COLOCATION_LIMIT_M:g} m; à vérifier.")

    features = []
    height_count = height_gt5 = height_approximate = width_count = height_unparsed = width_unparsed = 0
    for obj in kept:
        tags = obj.get("tags") or {}
        height_m, height_approx, height_status = parse_measurement(tags.get("height"))
        width_m, width_approx, width_status = parse_measurement(tags.get("width"))
        height_count += height_m is not None
        height_gt5 += height_m is not None and height_m > 5
        height_approximate += height_m is not None and height_approx
        width_count += width_m is not None
        height_unparsed += height_status == "unparsed"
        width_unparsed += width_status == "unparsed"
        if height_status == "unparsed":
            anomaly(anomalies, "height_unparsed", osm_type="node", osm_id=obj["id"],
                    name=tags.get("name", ""), details="height=" + str(tags.get("height")))
        if width_status == "unparsed":
            anomaly(anomalies, "width_unparsed", osm_type="node", osm_id=obj["id"],
                    name=tags.get("name", ""), details="width=" + str(tags.get("width")))
        properties = {
            "internal_id": f"osm-node-{obj['id']}",
            "osm_type": "node",
            "osm_id": obj["id"],
            "name": tags.get("name"),
            "alt_name": tags.get("alt_name"),
            "height_raw": tags.get("height"),
            "height_m": height_m,
            "height_approximate": height_approx if height_m is not None else None,
            "height_parse_status": height_status,
            "width_raw": tags.get("width"),
            "width_m": width_m,
            "width_approximate": width_approx if width_m is not None else None,
            "width_parse_status": width_status,
            "intermittent": tags.get("intermittent"),
            "wikidata": tags.get("wikidata"),
            "wikipedia": tags.get("wikipedia"),
            "tags": tags,
            "source": "OpenStreetMap",
            "deduplication": "aucune fusion automatique; identifiant OSM conservé",
        }
        features.append({
            "type": "Feature",
            "id": properties["internal_id"],
            "geometry": {"type": "Point", "coordinates": [obj["lon"], obj["lat"]]},
            "properties": properties,
        })

    metadata = {
        "source": "OpenStreetMap via Overpass API",
        "source_file": "data/waterfalls/raw/osm_waterfalls.json",
        "source_timestamp_utc": source.get("osm3s", {}).get("timestamp_osm_base"),
        "processed_at_utc": datetime.now(timezone.utc).isoformat(),
        "license": "Open Database License (ODbL) 1.0",
        "attribution": "© OpenStreetMap contributors",
        "rules": {
            "included": "node portant waterway=waterfall",
            "ways": "conservés dans anomalies.csv; jamais convertis en points",
            "artificial": "exclusion uniquement si waterfall=artificial",
            "deduplication": "aucune fusion automatique; tous les nœuds gardent leurs coordonnées d’origine",
            "height_width": "valeurs métriques simples converties en mètres; valeurs absentes conservées inconnues; valeurs non interprétées gardées brutes",
            "no_minimum_measurement": True,
        },
        "counts": {
            "initial_objects": len(elements),
            "nodes_waterway_waterfall": len(nodes),
            "ways": len(ways),
            "relations": len(relations),
            "explicit_artificial_excluded": len(excluded),
            "suspected_artificial_kept": len(suspicious),
            "automatic_merges": 0,
            "same_name_nearby_pairs": len(same_name_pairs),
            "repeated_wikidata_pairs": len(wikidata_pairs),
            "spatial_coincidence_pairs": len(colocated_pairs),
            "final_cascades": len(features),
            "height_known": height_count,
            "height_unknown": len(features) - height_count,
            "height_more_than_5m": height_gt5,
            "height_approximate": height_approximate,
            "height_unparsed": height_unparsed,
            "width_known": width_count,
            "width_unparsed": width_unparsed,
            "named_nodes": sum(bool((obj.get("tags") or {}).get("name", "").strip()) for obj in nodes),
            "named_all_objects": sum(bool((obj.get("tags") or {}).get("name", "").strip()) for obj in elements),
        },
    }
    return {"type": "FeatureCollection", "features": features}, anomalies, metadata


def main() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    geojson, anomalies, metadata = process()
    OUTPUT.write_text(json.dumps(geojson, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    columns = ["anomaly_type", "osm_type", "osm_id", "paired_osm_type", "paired_osm_id",
               "name", "wikidata", "distance_m", "details", "action"]
    with ANOMALIES.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=columns)
        writer.writeheader()
        writer.writerows(anomalies)
    METADATA.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(metadata["counts"], ensure_ascii=False, indent=2))
    print("anomaly_rows:", len(anomalies))


if __name__ == "__main__":
    main()
