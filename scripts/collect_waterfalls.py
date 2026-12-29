"""Collect raw waterfall candidates from OSM, Wikidata and French Wikipedia.

The World Waterfall Database is deliberately not accessed: its site does not
grant a reusable data licence without prior written permission.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "data" / "waterfalls" / "raw"
USER_AGENT = "FranceExplorer/0.1 (local research dataset; contact: project maintainer)"
OVERPASS = "https://overpass-api.de/api/interpreter"
WIKIDATA = "https://query.wikidata.org/sparql"
WIKIPEDIA = "https://fr.wikipedia.org/w/api.php"


def request(url: str, *, data: bytes | None = None, accept: str = "application/json") -> bytes:
    req = urllib.request.Request(
        url,
        data=data,
        headers={"User-Agent": USER_AGENT, "Accept": accept},
        method="POST" if data is not None else "GET",
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=180) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code != 429 or attempt == 2:
                raise
            # WDQS explicitly throttles clients during outages. Honour its
            # Retry-After header when present; otherwise wait a conservative minute.
            delay = max(60, int(error.headers.get("Retry-After", "60")))
            print(f"HTTP 429; attente de {delay} s avant une nouvelle tentative…", flush=True)
            time.sleep(delay)


def collect_osm() -> dict:
    # OSM relation 1403916 is mapped as metropolitan France; this keeps the
    # read-only Overpass request focused and leaves no global extract behind.
    query = """[out:json][timeout:180];
area(3601403916)->.fr;
(
  node[waterway=waterfall](area.fr);
  way[waterway=waterfall](area.fr);
  relation[waterway=waterfall](area.fr);
  node[natural=waterfall](area.fr);
  way[natural=waterfall](area.fr);
  relation[natural=waterfall](area.fr);
);
out body geom;"""
    raw = request(OVERPASS, data=urllib.parse.urlencode({"data": query}).encode(), accept="application/json")
    (RAW / "osm_waterfalls.json").write_bytes(raw)
    return {"file": "osm_waterfalls.json", "bytes": len(raw), "query": query, "license": "ODbL 1.0"}


def collect_wikidata() -> dict:
    query = """SELECT ?item ?itemLabel ?itemDescription ?coord ?height ?unit ?adminLabel WHERE {
  ?item wdt:P31/wdt:P279* wd:Q34038;
        wdt:P17 wd:Q142;
        wdt:P625 ?coord.
  FILTER(geof:latitude(?coord) > 40.5 && geof:latitude(?coord) < 51.5)
  FILTER(geof:longitude(?coord) > -5.8 && geof:longitude(?coord) < 10.2)
  OPTIONAL { ?item p:P2048/psv:P2048 ?quantity.
    ?quantity wikibase:quantityAmount ?height; wikibase:quantityUnit ?unit. }
  OPTIONAL { ?item wdt:P131 ?admin. }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "fr,en". }
}"""
    url = WIKIDATA + "?" + urllib.parse.urlencode({"query": query, "format": "json"})
    raw = request(url, accept="application/sparql-results+json")
    (RAW / "wikidata_waterfalls.json").write_bytes(raw)
    return {"file": "wikidata_waterfalls.json", "bytes": len(raw), "query": query, "license": "CC0"}


def collect_wikipedia() -> dict:
    params = {
        "action": "parse",
        "page": "Liste_de_chutes_d'eau_de_France",
        "prop": "wikitext",
        "format": "json",
        "formatversion": "2",
    }
    raw = request(WIKIPEDIA + "?" + urllib.parse.urlencode(params))
    payload = json.loads(raw)
    text = payload["parse"]["wikitext"]
    # Keep linked items from list lines; headings and raw text are also saved
    # so a later review can repair entries that are not simple wiki links.
    entries = []
    section = "intro"
    for line in text.splitlines():
        heading = re.match(r"^(={2,4})\s*(.*?)\s*\1$", line)
        if heading:
            section = heading.group(2).strip()
        if line.lstrip().startswith(("*", "#")):
            links = re.findall(r"\[\[([^]|#]+)(?:#[^]|]*)?(?:\|([^]]+))?\]\]", line)
            for title, display in links:
                title = title.strip()
                if title.lower().startswith(("fichier:", "catégorie:", "wikipedia:")):
                    continue
                entries.append({"title": title.replace("_", " "), "name": (display or title).strip(), "section": section, "source_line": line.strip()})
    result = {"source_url": "https://fr.wikipedia.org/wiki/Liste_de_chutes_d%27eau_de_France", "entries": entries, "wikitext": text}
    out = json.dumps(result, ensure_ascii=False).encode("utf-8")
    (RAW / "wikipedia_waterfalls.json").write_bytes(out)
    return {"file": "wikipedia_waterfalls.json", "bytes": len(out), "entries": len(entries), "license": "CC BY-SA"}


def main() -> None:
    RAW.mkdir(parents=True, exist_ok=True)
    metadata_path = RAW / "collection_metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path.exists() else {}
    metadata.setdefault("sources", {})
    metadata.setdefault("errors", {})
    metadata["world_waterfall_database"] = {
        "status": "excluded",
        "reason": "No reusable data licence found; the site's legal notice requires prior written consent for reproduction or redistribution.",
    }
    sources_to_collect = (
        ("osm", collect_osm, "osm_waterfalls.json", "ODbL 1.0"),
        ("wikidata", collect_wikidata, "wikidata_waterfalls.json", "CC0"),
        ("wikipedia", collect_wikipedia, "wikipedia_waterfalls.json", "CC BY-SA"),
    )
    for name, collector, filename, license_name in sources_to_collect:
        path = RAW / filename
        if path.is_file() and path.stat().st_size:
            metadata["sources"].setdefault(name, {
                "file": filename,
                "bytes": path.stat().st_size,
                "license": license_name,
                "reused_existing_raw": True,
            })
            print(f"{name}: brut déjà présent, réutilisé", flush=True)
            continue
        print(f"Collecte {name}…", flush=True)
        try:
            metadata["sources"][name] = collector()
            metadata["sources"][name]["collected_at_utc"] = datetime.now(timezone.utc).isoformat()
            metadata["errors"].pop(name, None)
        except Exception as error:
            metadata["errors"][name] = str(error)
            print(f"Échec {name}: {error}", flush=True)
        metadata["collected_at_utc"] = datetime.now(timezone.utc).isoformat()
        metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        time.sleep(2)

    metadata["collected_at_utc"] = datetime.now(timezone.utc).isoformat()
    metadata_path.write_text(json.dumps(metadata, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: value.get("bytes") for key, value in metadata["sources"].items()}))


if __name__ == "__main__":
    main()
