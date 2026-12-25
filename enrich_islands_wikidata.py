#!/usr/bin/env python3
"""
enrich_islands_wikidata.py
==========================

Links each island in islands.csv (from build_island_dataset.py) to its
Wikidata item and English Wikipedia article, then adds names, facts and
"interesting" highlights pulled from the article text.

Steps
-----
1. Download every Wikidata item classed as an island (or any subclass:
   atoll, islet, volcanic island, ...) region by region, with coordinates,
   English labels and aliases, area, country and number of Wikipedia
   language versions. Only regions that contain your islands are queried.
2. Match items to islands locally. Each candidate pair is scored on
   location (point on the island outline, or near its point if you only
   give the CSV), area agreement, name agreement, country agreement and
   prominence. Each Wikidata item is assigned to at most one island.
3. Fetch full details of the matched items: labels in all languages,
   description, population, highest point, elevation, archipelago,
   surrounding water, namesake, heritage status, image, Wikipedia title.
4. Fix names:
     - name_en is filled from the Wikidata English label.
     - Islands with no name get the Wikidata label.
     - Where a high-confidence match disagrees with the existing name in
       every language Wikidata knows, the name is replaced and the old one
       kept in name_previous (this catches cases like Baffin Island being
       labelled "Victoria Island").
5. Download each English Wikipedia article, split it into sections, drop
   the first paragraph and boring sections (references, climate,
   demographics...), score the remaining sentences, and keep the best
   ones as wiki_highlights. Full article sections are saved to a JSONL file
   so you can reprocess them later (for example with an LLM).

Everything downloaded is cached in a SQLite file, so the script can be
stopped and rerun at any time, and reruns don't download again.

Usage
-----
    pip install "geopandas>=1.0" pyogrio shapely pandas requests
    python enrich_islands_wikidata.py --csv islands.csv --gpkg islands.gpkg \
        --contact you@example.com

--gpkg is optional but strongly recommended: with island outlines, a
Wikidata point is matched by falling on the island, which is far more
reliable for large islands than distance from one point.

--contact is put in the User-Agent header, as Wikimedia's API policy asks.

Output columns added
--------------------
wikidata_id, wiki_match_score, wiki_match_confidence (high/medium/low),
name_previous, description, wikipedia_url, population, population_year,
highest_point, max_elevation_m, archipelago, body_of_water, named_after,
heritage, image_url, wiki_words, wiki_sections, wiki_highlights
"""

import argparse
import json
import math
import random
import re
import sqlite3
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from functools import lru_cache
from pathlib import Path
from urllib.parse import quote

import geopandas as gpd
import numpy as np
import pandas as pd
import requests
import shapely
from shapely.geometry import Point, box

WDQS = "https://query.wikidata.org/sparql"
WD_API = "https://www.wikidata.org/w/api.php"
WP_API = "https://en.wikipedia.org/w/api.php"
METRE, FOOT = "Q11573", "Q3710"

# Score weights (sum to 1) and the neutral value used when a signal is missing
WEIGHTS = {"loc": 0.25, "area": 0.30, "name": 0.20, "country": 0.10, "prom": 0.15}
NEUTRAL = {"area": 0.4, "name": 0.3, "country": 0.5}
HIGH, MEDIUM = 0.75, 0.62

SPARQL = """
SELECT ?item (SAMPLE(?enL) AS ?label_en) (SAMPLE(?mulL) AS ?label_mul)
       (GROUP_CONCAT(DISTINCT ?aliasL; separator="|") AS ?aliases)
       (GROUP_CONCAT(DISTINCT STR(?coord); separator="|") AS ?coords)
       (MAX(?areaM) AS ?area_m2) (SAMPLE(?sl) AS ?sitelinks)
       (GROUP_CONCAT(DISTINCT ?iso; separator="|") AS ?isos)
       (MAX(?lake) AS ?in_lake)
WHERE {
  SERVICE wikibase:box {
    ?item wdt:P625 ?coord .
    bd:serviceParam wikibase:cornerSouthWest "Point(%(w)s %(s)s)"^^geo:wktLiteral .
    bd:serviceParam wikibase:cornerNorthEast "Point(%(e)s %(n)s)"^^geo:wktLiteral .
  }
  ?item wdt:P31/wdt:P279* wd:Q23442 .
  ?item wikibase:sitelinks ?sl .
  OPTIONAL { ?item rdfs:label ?enL . FILTER(LANG(?enL) = "en") }
  OPTIONAL { ?item rdfs:label ?mulL . FILTER(LANG(?mulL) = "mul") }
  OPTIONAL { ?item skos:altLabel ?aliasL . FILTER(LANG(?aliasL) = "en") }
  OPTIONAL { ?item p:P2046/psn:P2046/wikibase:quantityAmount ?areaM }
  OPTIONAL { ?item wdt:P17/wdt:P298 ?iso }
  OPTIONAL { ?item wdt:P206 ?water . ?water wdt:P31/wdt:P279* wd:Q23397 .
             BIND(1 AS ?lakeHit) }
  BIND(COALESCE(?lakeHit, 0) AS ?lake)
}
GROUP BY ?item
"""


def log(msg):
    print(msg, file=sys.stderr, flush=True)


# --------------------------------------------------------------------------
# Cache and HTTP
# --------------------------------------------------------------------------
class Cache:
    def __init__(self, path):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS kv (k TEXT PRIMARY KEY, v TEXT)")

    def get(self, key):
        with self.lock:
            row = self.db.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def put(self, key, value):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO kv VALUES (?, ?)", (key, json.dumps(value)))
            self.db.commit()


class Http:
    def __init__(self, contact, max_attempts=8):
        self.ua = f"IslandDatasetEnricher/1.0 ({contact})"
        self.max_attempts = max_attempts
        self.local = threading.local()

    def session(self):
        if not hasattr(self.local, "s"):
            self.local.s = requests.Session()
            self.local.s.headers["User-Agent"] = self.ua
        return self.local.s

    def get(self, url, params, headers=None, timeout=120):
        """GET with exponential backoff. Returns the response, or None if the
        server kept failing. A SPARQL query timeout is returned, not retried."""
        delay = 10
        for attempt in range(1, self.max_attempts + 1):
            try:
                r = self.session().get(url, params=params, headers=headers, timeout=timeout)
            except requests.RequestException as exc:
                problem = f"network error ({type(exc).__name__})"
            else:
                if r.status_code == 200:
                    return r
                if r.status_code == 500 and "TimeoutException" in r.text:
                    return r
                if r.status_code == 429 or r.status_code >= 500:
                    problem = f"HTTP {r.status_code}"
                    retry_after = r.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        delay = max(delay, int(retry_after))
                else:
                    return r
            if attempt == self.max_attempts:
                log(f"    giving up after {attempt} attempts ({problem})")
                return None
            wait = min(delay, 900) * random.uniform(0.8, 1.2)
            log(f"    {problem}; waiting {wait:.0f}s")
            time.sleep(wait)
            delay *= 2
        return None

    def mw_api(self, url, params):
        """MediaWiki API call with maxlag handling. Returns parsed JSON or None."""
        params = {**params, "format": "json", "maxlag": 5}
        for _ in range(10):
            r = self.get(url, params)
            if r is None or r.status_code != 200:
                return None
            data = r.json()
            if data.get("error", {}).get("code") == "maxlag":
                time.sleep(5 + random.random() * 5)
                continue
            return data
        return None


# --------------------------------------------------------------------------
# Name normalisation and matching helpers
# --------------------------------------------------------------------------
GENERIC_WORDS = re.compile(
    r"\b(island|islands|isle|isles|islet|isla|islas|ile|iles|insel|eiland|ostrov|"
    r"ostrova|pulau|nusa|isola|ilha|ilhas|oya|saari|sziget|jima|shima|motu|atoll)\b")


@lru_cache(maxsize=None)
def norm_name(s):
    if not isinstance(s, str) or not s.strip():
        return ""
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = re.sub(r"[^\w\s]", " ", s)
    stripped = re.sub(r"\s+", " ", GENERIC_WORDS.sub(" ", s)).strip()
    return stripped or re.sub(r"\s+", " ", s).strip()


def name_similarity(ours, theirs):
    """Best similarity between any of our names and any of theirs (0..1)."""
    best = 0.0
    for a in {norm_name(x) for x in ours} - {""}:
        for b in {norm_name(x) for x in theirs} - {""}:
            if a == b:
                return 1.0
            if len(a) >= 4 and len(b) >= 4 and (a in b or b in a):
                best = max(best, 0.7)
            else:
                ta, tb = set(a.split()), set(b.split())
                if len(ta & tb) / len(ta | tb) >= 0.5:
                    best = max(best, 0.5)
    return best


def haversine_km(lat1, lon1, lat2, lon2):
    lat1, lon1, lat2, lon2 = map(np.radians, (lat1, lon1, lat2, lon2))
    a = (np.sin((lat2 - lat1) / 2) ** 2
         + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2)
    return 6371.0 * 2 * np.arcsin(np.sqrt(a))


def tile_key(t):
    return ",".join(f"{v:g}" for v in t)


# --------------------------------------------------------------------------
# Step 1: Wikidata islands by region
# --------------------------------------------------------------------------
POINT_RE = re.compile(r"Point\(\s*([-\d.eE+]+)\s+([-\d.eE+]+)\s*\)")


def parse_sparql(data):
    items = {}
    for b in data["results"]["bindings"]:
        def val(k):
            return b[k]["value"] if k in b else None
        qid = val("item").rsplit("/", 1)[-1]
        coords = [(float(lon), float(lat)) for lon, lat in POINT_RE.findall(val("coords") or "")]
        items[qid] = {
            "label_en": val("label_en"),
            "label_mul": val("label_mul"),
            "aliases": [a for a in (val("aliases") or "").split("|") if a],
            "coords": coords,
            "area_km2": float(val("area_m2")) / 1e6 if val("area_m2") else None,
            "sitelinks": int(val("sitelinks") or 0),
            "isos": [x for x in (val("isos") or "").split("|") if x],
            "in_lake": val("in_lake") in ("1", "true"),
        }
    return items


def fetch_tile(http, cache, t, depth=0):
    key = "sparql:" + tile_key(t)
    cached = cache.get(key)
    if cached is not None:
        return cached
    s, w, n, e = t
    query = SPARQL % {"s": s, "w": w, "n": n, "e": e}
    r = http.get(WDQS, {"query": query, "format": "json"},
                 headers={"Accept": "application/sparql-results+json"}, timeout=90)
    if r is None:
        return None
    too_big = r.status_code == 500 and "TimeoutException" in r.text
    if r.status_code == 200:
        try:
            items = parse_sparql(r.json())
            cache.put(key, items)
            return items
        except ValueError:
            too_big = True  # response cut off mid-stream by a timeout
    if not too_big:
        log(f"    HTTP {r.status_code} for tile {tile_key(t)}: {r.text[:200]}")
        return None
    if depth >= 5:
        log(f"    tile {tile_key(t)} still too big after splitting")
        return None
    ms, mw = (s + n) / 2, (w + e) / 2
    merged = {}
    for sub in ((s, w, ms, mw), (s, mw, ms, e), (ms, w, n, mw), (ms, mw, n, e)):
        part = fetch_tile(http, cache, sub, depth + 1)
        if part is None:
            return None
        for qid, it in part.items():
            if qid in merged:
                merged[qid]["coords"] += it["coords"]
            else:
                merged[qid] = it
    cache.put(key, merged)
    return merged


def needed_tiles(islands, size):
    """Tiles overlapping any island (outline bounds, or point plus radius)."""
    tiles = set()
    for minx, miny, maxx, maxy in islands["search_bounds"]:
        for lat in np.arange(math.floor(miny / size) * size, maxy, size):
            for lon in np.arange(math.floor(minx / size) * size, maxx, size):
                lat0, lon0 = max(float(lat), -90.0), max(float(lon), -180.0)
                tiles.add((lat0, lon0, min(lat0 + size, 90.0), min(lon0 + size, 180.0)))
    return sorted(tiles)


def download_wikidata_islands(http, cache, islands, tile_size):
    tiles = needed_tiles(islands, tile_size)
    log(f"Step 1: Wikidata islands in {len(tiles)} regions")
    items, failed = {}, 0
    for i, t in enumerate(tiles, 1):
        log(f"  [{i}/{len(tiles)}] {tile_key(t)}")
        part = fetch_tile(http, cache, t)
        if part is None:
            failed += 1
            continue
        for qid, it in part.items():
            if qid in items:
                items[qid]["coords"] += it["coords"]
            else:
                items[qid] = dict(it)
        time.sleep(1)
    for it in items.values():
        it["coords"] = list({tuple(c) for c in it["coords"]})
    log(f"  {len(items):,} Wikidata island items")
    if failed:
        log(f"  WARNING: {failed} regions failed; rerun later to fill them in")
    return items


# --------------------------------------------------------------------------
# Step 2: matching
# --------------------------------------------------------------------------
def load_islands(csv_path, gpkg_path):
    df = pd.read_csv(csv_path, keep_default_na=False, na_values=[""], dtype={"island_id": str})
    for col in ("name_en", "name_source"):
        if col not in df:
            df[col] = np.nan
    df["name_en"] = df["name_en"].astype(object)
    df["name_source"] = df["name_source"].astype(object)
    geoms = None
    if gpkg_path:
        g = gpd.read_file(gpkg_path)[["island_id", "geometry"]].to_crs("EPSG:4326")
        geoms = df[["island_id"]].merge(g, on="island_id", how="left")["geometry"]
        if geoms.isna().any():
            log(f"  {geoms.isna().sum()} islands missing from the GeoPackage; "
                "those use point matching")
    df["radius_km"] = np.maximum(3.0, 1.2 * np.sqrt(df["area_km2"] / math.pi))
    bounds = []
    for i, row in df.iterrows():
        geom = geoms.iloc[i] if geoms is not None else None
        if geom is not None and not pd.isna(geom):
            bounds.append(geom.bounds)
        else:
            dlat = row["radius_km"] / 111.0
            dlon = row["radius_km"] / (111.0 * max(math.cos(math.radians(row["lat"])), 0.05))
            bounds.append((row["lon"] - dlon, row["lat"] - dlat, row["lon"] + dlon, row["lat"] + dlat))
    df["search_bounds"] = bounds
    return df, geoms


def candidate_pairs(islands, geoms, items):
    """Rows of (island index, qid, loc score)."""
    rows = [(qid, lon, lat) for qid, it in items.items() for lon, lat in it["coords"]]
    if not rows:
        return pd.DataFrame(columns=["isl", "qid", "loc"])
    pts = gpd.GeoDataFrame({"qid": [r[0] for r in rows]},
                           geometry=[Point(r[1], r[2]) for r in rows], crs="EPSG:4326")

    has_poly = (pd.Series([g is not None and not pd.isna(g) for g in geoms])
                if geoms is not None else pd.Series(False, index=islands.index))
    out = []

    # Outline matching: point on the island = 1, up to ~2 km off the coast decays
    if has_poly.any():
        poly = gpd.GeoDataFrame({"isl": islands.index[has_poly]},
                                geometry=list(geoms[has_poly]), crs="EPSG:4326").reset_index(drop=True)
        j = gpd.sjoin(pts, poly, predicate="dwithin", distance=0.02, how="inner")
        if len(j):
            pg = poly.geometry.values[j["index_right"].values]
            pp = j.geometry.values
            inside = shapely.contains(pg, pp)
            dist_km = shapely.distance(pg, pp) * 111.0
            loc = np.where(inside, 1.0, 0.8 * np.clip(1 - dist_km / 2.0, 0, 1))
            out.append(pd.DataFrame({"isl": poly["isl"].values[j["index_right"].values],
                                     "qid": j["qid"].values, "loc": loc}))

    # Point matching for islands without an outline
    if (~has_poly).any():
        sub = islands[~has_poly.values]
        boxes = gpd.GeoDataFrame({"isl": sub.index},
                                 geometry=[box(*b) for b in sub["search_bounds"]],
                                 crs="EPSG:4326").reset_index(drop=True)
        j = gpd.sjoin(pts, boxes, predicate="intersects", how="inner")
        if len(j):
            isl_idx = boxes["isl"].values[j["index_right"].values]
            d = haversine_km(islands.loc[isl_idx, "lat"].values, islands.loc[isl_idx, "lon"].values,
                             j.geometry.y.values, j.geometry.x.values)
            r = islands.loc[isl_idx, "radius_km"].values
            out.append(pd.DataFrame({"isl": isl_idx, "qid": j["qid"].values,
                                     "loc": np.clip(1 - d / r, 0, 1)}))

    if not out:
        return pd.DataFrame(columns=["isl", "qid", "loc"])
    pairs = pd.concat(out)
    pairs = pairs[pairs["loc"] > 0]
    return pairs.groupby(["isl", "qid"], as_index=False)["loc"].max()


def score_pairs(pairs, islands, items):
    scores = []
    for isl, qid, loc in pairs[["isl", "qid", "loc"]].itertuples(index=False):
        it, row = items[qid], islands.loc[isl]
        ours = [x for x in (row.get("name"), row.get("name_en")) if isinstance(x, str)]
        theirs = [x for x in [it["label_en"], it["label_mul"], *it["aliases"]] if x]

        name = name_similarity(ours, theirs) if ours and theirs else None
        if it["in_lake"] and (name is None or name < 0.7):
            continue  # an island in a lake only matches if the name agrees
        area = None
        if it["area_km2"] and it["area_km2"] > 0 and row["area_km2"] > 0:
            area = max(0.0, 1 - abs(math.log10(row["area_km2"] / it["area_km2"])))
        isos = {x for x in (row.get("sovereign_iso"), row.get("territory_iso")) if isinstance(x, str)}
        country = (1.0 if isos & set(it["isos"]) else 0.0) if isos and it["isos"] else None
        prom = min(1.0, math.log1p(it["sitelinks"]) / math.log1p(200))

        parts = {"loc": loc, "area": area, "name": name, "country": country, "prom": prom}
        total = sum(WEIGHTS[k] * (v if v is not None else NEUTRAL[k]) for k, v in parts.items())
        scores.append((isl, qid, round(total, 3)))
    return pd.DataFrame(scores, columns=["isl", "qid", "score"])


def assign(scored, min_score):
    """Greedy one-to-one assignment, best scores first."""
    taken_isl, taken_q, result = set(), set(), {}
    for isl, qid, score in scored.sort_values("score", ascending=False).itertuples(index=False):
        if score < min_score:
            break
        if isl in taken_isl or qid in taken_q:
            continue
        taken_isl.add(isl)
        taken_q.add(qid)
        result[isl] = (qid, score)
    return result


# --------------------------------------------------------------------------
# Step 3: item details
# --------------------------------------------------------------------------
def get_entities(http, cache, qids, props, languages=None, sitefilter=None):
    """wbgetentities in batches of 50, cached per item."""
    tag = f"ent:{props}:{languages}:"
    out, todo = {}, []
    for q in qids:
        hit = cache.get(tag + q)
        if hit is not None:
            out[q] = hit
        else:
            todo.append(q)
    for i in range(0, len(todo), 50):
        batch = todo[i:i + 50]
        params = {"action": "wbgetentities", "ids": "|".join(batch), "props": props}
        if languages:
            params["languages"] = languages
        if sitefilter:
            params["sitefilter"] = sitefilter
        data = http.mw_api(WD_API, params)
        if not data or "entities" not in data:
            log(f"    failed to fetch {len(batch)} items; rerun later")
            continue
        for q, ent in data["entities"].items():
            cache.put(tag + q, ent)
            out[q] = ent
        if len(todo) > 50:
            log(f"    {min(i + 50, len(todo)):,}/{len(todo):,} items")
    return out


def claims(ent, pid):
    return [c for c in ent.get("claims", {}).get(pid, [])
            if c.get("rank") != "deprecated" and c["mainsnak"].get("snaktype") == "value"]


def entity_ids(ent, pid):
    return [c["mainsnak"]["datavalue"]["value"]["id"] for c in claims(ent, pid)]


def year_of(claim):
    for q in claim.get("qualifiers", {}).get("P585", []):
        if q.get("snaktype") == "value":
            m = re.match(r"[+-]?(\d+)", q["datavalue"]["value"]["time"])
            if m:
                return int(m.group(1))
    return None


def facts_from_entity(ent):
    f = {"description": ent.get("descriptions", {}).get("en", {}).get("value")}

    pops = claims(ent, "P1082")
    if pops:
        preferred = [c for c in pops if c.get("rank") == "preferred"]
        best = max(preferred or pops, key=lambda c: year_of(c) or 0)
        f["population"] = int(float(best["mainsnak"]["datavalue"]["value"]["amount"]))
        f["population_year"] = year_of(best)

    elevs = []
    for c in claims(ent, "P2044"):
        v = c["mainsnak"]["datavalue"]["value"]
        amount, unit = float(v["amount"]), v.get("unit", "").rsplit("/", 1)[-1]
        if unit == FOOT:
            amount *= 0.3048
        elif unit != METRE:
            continue
        elevs.append(amount)
    if elevs:
        f["max_elevation_m"] = round(max(elevs))

    images = claims(ent, "P18")
    if images:
        fn = images[0]["mainsnak"]["datavalue"]["value"].replace(" ", "_")
        f["image_url"] = "https://commons.wikimedia.org/wiki/Special:FilePath/" + quote(fn)

    title = ent.get("sitelinks", {}).get("enwiki", {}).get("title")
    if title:
        f["wiki_title"] = title
        f["wikipedia_url"] = "https://en.wikipedia.org/wiki/" + quote(title.replace(" ", "_"))

    f["_refs"] = {"highest_point": entity_ids(ent, "P610"),
                  "archipelago": entity_ids(ent, "P361"),
                  "body_of_water": entity_ids(ent, "P206"),
                  "named_after": entity_ids(ent, "P138"),
                  "heritage": entity_ids(ent, "P1435")}
    return f


def all_names(ent):
    names = [v["value"] for v in ent.get("labels", {}).values()]
    for lst in ent.get("aliases", {}).values():
        names += [v["value"] for v in lst]
    return names


def label_of(ent):
    labels = ent.get("labels", {})
    for lang in ("en", "mul"):
        if lang in labels:
            return labels[lang]["value"]
    return None


# --------------------------------------------------------------------------
# Step 5: Wikipedia highlights
# --------------------------------------------------------------------------
HEADING = re.compile(r"^(={2,6})\s*(.+?)\s*\1\s*$")
BORING_SECTION = re.compile(
    r"\b(see also|references|notes|footnotes|citations|sources|bibliography|further reading|"
    r"external links|gallery|climate|demograph|population|census|administrat|municipal|"
    r"transport|infrastructure|education|health)", re.I)
INTERESTING_SECTION = re.compile(
    r"\b(histor|etymolog|toponym|name|cultur|mytholog|legend|folklor|religio|wildlife|fauna|"
    r"flora|ecolog|biodivers|nature|conserv|archaeolog|prehistor|popular culture|in fiction|"
    r"literature|film|shipwreck|military|war|landmark|attraction|tourism|notable|geolog|"
    r"volcan|discover|explor|legacy|heritage|art|music|cuisine|tradition|incident|disaster|"
    r"myster|wreck)", re.I)
INTERESTING_WORDS = [re.compile(p, re.I) for p in (
    r"\bonly\b", r"\bfirst\b", r"\blast\b", r"\b(largest|smallest|oldest|highest|longest|deepest)\b",
    r"\b(northern|southern|eastern|western)most\b", r"\b(remotest|most remote|isolated)\b",
    r"\bunique\b", r"\brare\b", r"\bendemic\b", r"\b(famous|famously|notorious)\b",
    r"\bknown (for|as)\b", r"\bnicknamed\b", r"\bnamed (after|for)\b", r"\blegend", r"\bmyth",
    r"\bfolklore\b", r"\b(believed|reputed|rumou?red)\b", r"\bshipwreck|\bwrecked\b", r"\bpirate",
    r"\btreasure\b", r"\bsmuggl", r"\babandon", r"\b(deserted|uninhabited)\b", r"\bevacuat",
    r"\bexile", r"\b(prison|penal|leper|quarantine)", r"\b(nuclear|atomic|bomb)",
    r"\b(battle|invasion|invaded|massacre|mutiny)", r"\b(castaway|marooned)\b", r"\bvolcan",
    r"\b(eruption|tsunami)", r"\b(unesco|world heritage)\b", r"\b(sacred|holy|ritual)\b",
    r"\b(monaster|hermit)", r"\b(castle|fortress|lighthouse|ruins)\b", r"\barchaeolog",
    r"\b(fossil|extinct|endangered)", r"\b(nesting|seabird|colony of)\b", r"\bgiant\b",
    r"\b(disputed?|annexed|claimed by)\b", r"\b(sold|purchased|leased) (to|for|by)\b",
    r"\b(secret|myster)", r"\b(filmed|filming|novel|inspired)\b")]
STATS_WORDS = re.compile(
    r"(km2|km²|sq mi|square (kilo)?met|square miles|hectares|\bcensus\b|population (of|was|is)|"
    r"\binhabitants\b|\belevation\b|above sea level|\bcoordinates\b|\blatitude\b|\blongitude\b|"
    r"\blocated\b|\blies\b|\bsituated\b|is part of|belongs to|\badministrative\b|"
    r"\bmunicipality\b|consists of)", re.I)
ABBREV_END = re.compile(
    r"(\b(St|Mt|Ft|Dr|Mr|Mrs|Ms|Jr|Sr|vs|c|ca|No|Capt|Gen|Lt|Col|Sgt|Rev|approx)|"
    r"\b[A-Z]|\b(?:[A-Za-z]\.){1,}[A-Za-z])\.$")


def split_sections(text):
    """Return [(section_title, paragraph_list)], lead section titled ''."""
    sections, title, top, buf = [], "", "", []
    for line in text.split("\n"):
        m = HEADING.match(line.strip())
        if m:
            sections.append((title, buf))
            level, name = len(m.group(1)), m.group(2)
            top = name if level == 2 else top
            title = name if level == 2 else f"{top} > {name}"
            buf = []
        elif line.strip():
            buf.append(line.strip())
    sections.append((title, buf))
    return [(t, p) for t, p in sections if p]


def split_sentences(paragraph):
    parts = re.split(r"(?<=[.!?])\s+(?=[\"“(A-Z0-9])", paragraph)
    out = []
    for p in parts:
        if out and ABBREV_END.search(out[-1]):
            out[-1] += " " + p
        else:
            out.append(p)
    return out


def clean_sentence(s):
    s = re.sub(r"\([^()]*listen[^()]*\)", "", s)
    s = re.sub(r"\(\s*[;,:]?\s*\)", "", s)
    s = re.sub(r"\s+([,.;:])", r"\1", s)
    return re.sub(r"\s{2,}", " ", s).strip()


def highlights(text, n=5, per_section=2):
    sections = split_sections(text)
    scored, interesting_titles, order = [], [], 0
    for title, paras in sections:
        if title and BORING_SECTION.search(title):
            continue
        if title == "":
            paras = paras[1:]  # skip the stats-heavy first paragraph
            base = 1
        elif INTERESTING_SECTION.search(title):
            base = 2
            top = title.split(" > ")[0]
            if top not in interesting_titles:
                interesting_titles.append(top)
        else:
            base = 0
        for para in paras:
            for sent in split_sentences(para):
                sent = clean_sentence(sent)
                order += 1
                if not 40 <= len(sent) <= 400:
                    continue
                score = base + min(4, sum(1 for rx in INTERESTING_WORDS if rx.search(sent)))
                score -= min(3, len(STATS_WORDS.findall(sent)))
                if sum(ch.isdigit() for ch in sent) / len(sent) > 0.06:
                    score -= 2
                scored.append((score, order, title, sent))

    chosen, per = [], {}
    for score, order, title, sent in sorted(scored, key=lambda x: (-x[0], x[1])):
        if score < 2 or len(chosen) >= n:
            break
        if per.get(title, 0) >= per_section:
            continue
        per[title] = per.get(title, 0) + 1
        chosen.append((order, sent))
    return [s for _, s in sorted(chosen)], interesting_titles, sections


def fetch_article(http, cache, title):
    key = "wp:" + title
    hit = cache.get(key)
    if hit is not None:
        return hit
    data = http.mw_api(WP_API, {"action": "query", "prop": "extracts", "explaintext": 1,
                                "exsectionformat": "wiki", "redirects": 1,
                                "formatversion": 2, "titles": title})
    if not data:
        return None
    pages = data.get("query", {}).get("pages", [])
    text = pages[0].get("extract", "") if pages else ""
    cache.put(key, text)
    return text


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------
def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--csv", required=True, help="islands.csv from build_island_dataset.py")
    p.add_argument("--gpkg", help="islands.gpkg from the same run (recommended)")
    p.add_argument("--contact", required=True, help="Email or URL for the User-Agent header")
    p.add_argument("--out", default="islands_enriched.csv")
    p.add_argument("--articles", default="island_articles.jsonl",
                   help="Where to save full article sections")
    p.add_argument("--cache", default="wiki_cache.sqlite")
    p.add_argument("--tile", type=float, default=10.0, help="Wikidata query region size, degrees")
    p.add_argument("--min-score", type=float, default=0.55, help="Minimum match score to link")
    p.add_argument("--highlights", type=int, default=5, help="Sentences per island")
    p.add_argument("--workers", type=int, default=4, help="Parallel Wikipedia downloads")
    p.add_argument("--no-wikipedia", action="store_true", help="Skip article text")
    a = p.parse_args()

    http, cache = Http(a.contact), Cache(a.cache)
    log("Loading islands...")
    islands, geoms = load_islands(a.csv, a.gpkg)
    log(f"  {len(islands):,} islands")

    items = download_wikidata_islands(http, cache, islands, a.tile)

    log("Step 2: matching")
    pairs = candidate_pairs(islands, geoms, items)
    scored = score_pairs(pairs, islands, items)
    matches = assign(scored, a.min_score)
    log(f"  {len(pairs):,} candidate pairs, {len(matches):,} islands linked")

    log("Step 3: item details")
    qids = sorted({q for q, _ in matches.values()})
    ents = get_entities(http, cache, qids, "labels|aliases|descriptions|claims|sitelinks",
                        sitefilter="enwiki")
    facts = {q: facts_from_entity(e) for q, e in ents.items()}
    ref_ids = sorted({r for f in facts.values() for ids in f["_refs"].values() for r in ids})
    ref_ents = get_entities(http, cache, ref_ids, "labels", languages="en|mul")
    ref_label = {q: label_of(e) for q, e in ref_ents.items()}

    log("Step 4: names and facts")
    new_cols = ["wikidata_id", "wiki_match_score", "wiki_match_confidence", "name_previous",
                "description", "wikipedia_url", "population", "population_year",
                "highest_point", "max_elevation_m", "archipelago", "body_of_water",
                "named_after", "heritage", "image_url", "wiki_words", "wiki_sections",
                "wiki_highlights"]
    for c in new_cols:
        islands[c] = None
    renamed = filled = 0
    for isl, (qid, score) in matches.items():
        conf = "high" if score >= HIGH else "medium" if score >= MEDIUM else "low"
        islands.at[isl, "wikidata_id"] = qid
        islands.at[isl, "wiki_match_score"] = score
        islands.at[isl, "wiki_match_confidence"] = conf
        ent, f = ents.get(qid), facts.get(qid, {})
        if ent is None:
            continue
        label_en = label_of(ent)
        if conf != "low" and label_en:
            islands.at[isl, "name_en"] = label_en
            current = islands.at[isl, "name"]
            if not isinstance(current, str):
                islands.at[isl, "name"] = label_en
                islands.at[isl, "name_source"] = "wikidata"
                filled += 1
            elif conf == "high" and name_similarity([current], all_names(ent)) < 0.7:
                islands.at[isl, "name_previous"] = current
                islands.at[isl, "name"] = label_en
                islands.at[isl, "name_source"] = "wikidata"
                renamed += 1
        for k in ("description", "wikipedia_url", "population", "population_year",
                  "max_elevation_m", "image_url"):
            islands.at[isl, k] = f.get(k)
        for k, ids in f["_refs"].items():
            labels = [ref_label.get(r) for r in ids if ref_label.get(r)]
            islands.at[isl, k] = "; ".join(dict.fromkeys(labels)) or None
    log(f"  {filled:,} unnamed islands named, {renamed:,} names corrected")

    if not a.no_wikipedia:
        todo = {isl: facts[q]["wiki_title"] for isl, (q, _) in matches.items()
                if q in facts and facts[q].get("wiki_title")}
        log(f"Step 5: {len(todo):,} Wikipedia articles")
        done = 0
        with ThreadPoolExecutor(a.workers) as pool, open(a.articles, "w", encoding="utf-8") as jf:
            futures = {pool.submit(fetch_article, http, cache, t): isl for isl, t in todo.items()}
            for fut in as_completed(futures):
                isl = futures[fut]
                text = fut.result()
                done += 1
                if done % 500 == 0:
                    log(f"    {done:,}/{len(todo):,}")
                if not text:
                    continue
                sents, titles, sections = highlights(text, a.highlights)
                islands.at[isl, "wiki_words"] = len(text.split())
                islands.at[isl, "wiki_sections"] = "; ".join(titles) or None
                islands.at[isl, "wiki_highlights"] = " | ".join(sents) or None
                jf.write(json.dumps({
                    "island_id": islands.at[isl, "island_id"],
                    "wikidata_id": islands.at[isl, "wikidata_id"],
                    "title": todo[isl],
                    "sections": [{"title": t, "text": "\n".join(ps)} for t, ps in sections],
                }, ensure_ascii=False) + "\n")
        log(f"  Saved full article text to {a.articles}")

    out = islands.drop(columns=["radius_km", "search_bounds"])
    for c in ("population", "population_year", "max_elevation_m", "wiki_words"):
        out[c] = pd.to_numeric(out[c], errors="coerce").astype("Int64")
    out.to_csv(a.out, index=False, encoding="utf-8")
    conf = out["wiki_match_confidence"].value_counts()
    log(f"Wrote {a.out}: {out['wikidata_id'].notna().sum():,} linked "
        f"(high {conf.get('high', 0):,}, medium {conf.get('medium', 0):,}, "
        f"low {conf.get('low', 0):,}), {out['wikipedia_url'].notna().sum():,} "
        f"with an English Wikipedia article")


if __name__ == "__main__":
    main()