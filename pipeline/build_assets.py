"""Turn the islands dataset into compact static assets for the web app.

Inputs (repo root):
  islands_enriched.csv   – one row per island, with Wikidata/Wikipedia enrichment
  islands.gpkg           – island polygons (same island_id as the CSV)
  island_articles.jsonl  – Wikipedia article text per island
  GlobalIslands/v108/globalislandsfix.gdb – USGS layer with continental mainlands

Outputs (app/static/data/):
  islands.json           – columnar table of every island (everything the map needs)
  details/NNN.json       – postcard content, chunked by island index
  shapes/NNN.json        – detailed SVG silhouette per island, same chunks
  leads/NNN.json         – Wikipedia lead section, same chunks
  continents.json        – simplified continents (lon/lat GeoJSON) for d3 projections
  continents_spilhaus.json – continents pre-projected to the Spilhaus projection
  meta.json              – category labels, extents, build info

Also writes pipeline/report.md, a data-quality report.

Usage:  .venv/bin/python pipeline/build_assets.py [--fresh]
Expensive geometry stages are cached in pipeline/cache/; --fresh rebuilds them.
"""

from __future__ import annotations

import argparse
import json
import math
import pickle
import re
import time
from collections import Counter
from pathlib import Path

import numpy as np
import pandas as pd
import pyogrio
import pyproj
import shapely
import shapely.affinity
from shapely.geometry import MultiPolygon, Polygon, box, mapping
from shapely.ops import unary_union

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "app" / "static" / "data"
CACHE = ROOT / "pipeline" / "cache"
GDB = ROOT / "GlobalIslands" / "v108" / "globalislandsfix.gdb"
CONTINENT_LAYER = "USGSEsriWCMC_GlobalIslandsv2_Continents"

CHUNK = 500  # islands per lazily-loaded chunk file
WGS84 = "EPSG:4326"
SPILHAUS = pyproj.CRS.from_proj4("+proj=spilhaus")

report: list[str] = []


def log(msg: str) -> None:
    print(msg, flush=True)


def note(msg: str) -> None:
    """Record a line for the data-quality report (and print it)."""
    log("  · " + msg)
    report.append(msg)


def cached(name: str, fresh: bool, fn):
    path = CACHE / f"{name}.pkl"
    if path.exists() and not fresh:
        log(f"[cache] {name}")
        return pickle.loads(path.read_bytes())
    t = time.time()
    value = fn()
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_bytes(pickle.dumps(value))
    log(f"[built] {name} in {time.time() - t:.0f}s")
    return value


def write_json(path: Path, obj) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    path.write_text(text, encoding="utf-8")
    return len(text.encode())


# ---------------------------------------------------------------------------
# Continents
# ---------------------------------------------------------------------------

def load_continents():
    """Continents in their native Mollweide CRS (full detail, for lake tests),
    plus simplified lon/lat versions for drawing."""
    gdf = pyogrio.read_dataframe(GDB, layer=CONTINENT_LAYER)
    gdf = gdf[gdf.geometry.area > 1e9]  # drop the empty/odd leftover row
    full = shapely.make_valid(unary_union(gdf.geometry.values))
    # ~2 km simplification in metres, then to lon/lat for drawing.
    simple = gpd_to_wgs84(shapely.simplify(full, 2000), gdf.crs)
    draw = shapely.simplify(simple, 0.08, preserve_topology=True)
    draw = drop_small(draw, 0.5)  # deg² – keeps the continents, sheds slivers
    return {"crs": gdf.crs.to_wkt(), "full": full, "lonlat": simple, "draw": draw}


def load_antarctica():
    """The USGS continents layer has no Antarctica, so take its mainland (with
    ice shelves) from the Marine Regions EEZ/land union. Only the largest piece:
    the outlying Antarctic islands are already in the island data. Drawn as
    background land only; it plays no part in the river/delta test."""
    df = pyogrio.read_dataframe(ROOT / "EEZ_land_union_v4_202410.shp", where="\"UNION\" = 'Antarctica'")
    main = max(getattr(df.geometry.iloc[0], "geoms", [df.geometry.iloc[0]]), key=lambda g: g.area)
    return shapely.simplify(main, 0.08, preserve_topology=True)


def gpd_to_wgs84(geom, crs):
    t = pyproj.Transformer.from_crs(crs, WGS84, always_xy=True)
    return shapely.make_valid(shapely.transform(geom, lambda xy: np.column_stack(t.transform(xy[:, 0], xy[:, 1]))))


def drop_small(geom, min_area):
    parts = [p for p in getattr(geom, "geoms", [geom]) if isinstance(p, Polygon) and p.area >= min_area]
    return MultiPolygon(parts)


def project_spilhaus_cut(geom, cell=5.0, depth=0):
    """Project lon/lat polygons to Spilhaus without smearing across its cuts.

    The Spilhaus square has seams that run through the continents. We cut the
    land into lon/lat cells, project each cell separately, and subdivide any cell
    whose projected outline jumps across a seam; cells that still jump at the
    finest level are dropped (leaving hairline gaps along the seams).
    """
    t = pyproj.Transformer.from_crs(WGS84, SPILHAUS, always_xy=True)
    out = []

    def proj(g):
        return shapely.transform(g, lambda xy: np.column_stack(t.transform(xy[:, 0], xy[:, 1])))

    def jumps(pg):
        for ring in [pg.exterior, *pg.interiors]:
            c = np.asarray(ring.coords)
            if len(c) < 2 or not np.isfinite(c).all():
                return True
            if np.hypot(*np.diff(c, axis=0).T).max() > 600_000:  # metres
                return True
        return False

    def handle(piece, size, level):
        piece = shapely.segmentize(piece, 0.25)
        for pg in getattr(piece, "geoms", [piece]):
            if not isinstance(pg, Polygon) or pg.is_empty:
                continue
            p = proj(pg)
            if not jumps(p):
                out.append(p)
            elif level < 3:
                minx, miny, maxx, maxy = pg.bounds
                half = size / 4
                for x in np.arange(minx, maxx, half):
                    for y in np.arange(miny, maxy, half):
                        sub = pg.intersection(box(x, y, x + half, y + half))
                        if not sub.is_empty:
                            handle(sub, half, level + 1)

    tree_geom = geom
    for x in np.arange(-180, 180, cell):
        for y in np.arange(-90, 90, cell):
            c = box(x, y, x + cell, y + cell)
            if not tree_geom.intersects(c):
                continue
            piece = tree_geom.intersection(c)
            if not piece.is_empty:
                handle(piece, cell, 0)
    merged = unary_union([p.buffer(0) for p in out])
    return shapely.simplify(merged, 15_000, preserve_topology=True)


# ---------------------------------------------------------------------------
# Island geometry: date-line merges, silhouettes, glyphs
# ---------------------------------------------------------------------------

def read_island_geoms():
    """island_id -> shapely geometry (lon/lat), read in chunks to bound memory."""
    info = pyogrio.read_info(ROOT / "islands.gpkg")
    n = info["features"]
    geoms = {}
    step = 1500
    for start in range(0, n, step):
        df = pyogrio.read_dataframe(ROOT / "islands.gpkg", columns=["island_id"], skip_features=start, max_features=step)
        for iid, g in zip(df.island_id, df.geometry):
            geoms[iid] = g
        log(f"    read {min(start + step, n)}/{n} geometries")
    return geoms


def unwrap(g):
    """If a geometry straddles the antimeridian, shift its western parts by +360°."""
    minx, _, maxx, _ = g.bounds
    if maxx - minx < 180:
        return g
    return shapely.transform(g, lambda xy: np.column_stack([np.where(xy[:, 0] < 0, xy[:, 0] + 360, xy[:, 0]), xy[:, 1]]))


def find_dateline_groups(geoms: dict) -> list[list[str]]:
    """Islands cut in two by the 180° meridian appear as separate rows. Pair up
    pieces that touch the meridian from opposite sides and overlap in latitude."""
    east, west = [], []
    for iid, g in geoms.items():
        minx, miny, maxx, maxy = g.bounds
        if maxx >= 179.9999:
            east.append((iid, g))
        if minx <= -179.9999:
            west.append((iid, g))
    parent = {}

    def find(a):
        while parent.get(a, a) != a:
            a = parent[a]
        return a

    for ei, eg in east:
        for wi, wg in west:
            if ei == wi:
                continue
            shifted = shapely.affinity.translate(wg, 360, 0)
            if eg.buffer(1e-4).intersects(shifted):
                parent[find(wi)] = find(ei)
    groups: dict[str, list[str]] = {}
    for iid in set(parent) | set(parent.values()):
        groups.setdefault(find(iid), []).append(iid)
    return [sorted(v) for v in groups.values() if len(v) > 1]


def local_projection(g):
    c = g.representative_point()
    lon = ((c.x + 180) % 360) - 180
    return pyproj.Transformer.from_crs(
        WGS84, pyproj.CRS.from_proj4(f"+proj=laea +lat_0={c.y} +lon_0={lon} +units=km"), always_xy=True
    )


def outline(g):
    """Island outline in local equal-area km, y pointing down (screen convention),
    keeping only meaningful parts and dropping holes."""
    t = local_projection(g)
    km = shapely.transform(g, lambda xy: np.column_stack(t.transform(xy[:, 0] - np.where(xy[:, 0] > 180, 360, 0), xy[:, 1])))
    km = shapely.make_valid(km)
    parts = [p for p in getattr(km, "geoms", [km]) if isinstance(p, Polygon)]
    if not parts:
        return None
    parts.sort(key=lambda p: -p.area)
    total = sum(p.area for p in parts)
    keep = [Polygon(p.exterior) for p in parts if p.area >= total * 0.004][:24]
    shape = MultiPolygon(keep)
    shape = shapely.affinity.scale(shape, 1, -1, origin=(0, 0))
    return shape


def quantize_rings(shape, cx, cy, unit, tol):
    """Simplify and quantize to integer coordinates around (cx, cy)."""
    simp = shapely.simplify(shape, tol, preserve_topology=False)
    rings = []
    for p in getattr(simp, "geoms", [simp]):
        if not isinstance(p, Polygon) or p.is_empty:
            continue
        c = np.asarray(p.exterior.coords)[:-1]
        q = np.round((c - [cx, cy]) / unit).astype(int)
        # drop consecutive duplicates introduced by quantization
        keep = np.ones(len(q), bool)
        keep[1:] = np.any(np.diff(q, axis=0) != 0, axis=1)
        q = q[keep]
        if len(q) >= 3:
            rings.append(q)
    return rings


def svg_path(rings):
    parts = []
    for r in rings:
        d = np.diff(r, axis=0)
        parts.append(f"M{r[0][0]} {r[0][1]}" + "".join(f"l{dx} {dy}" for dx, dy in d) + "z")
    return "".join(parts)


def build_shapes(geoms: dict, groups: list[list[str]]):
    """Per island: glyph (coarse rings, -50..50), detailed svg path (-200..200),
    extent in km. Merged date-line groups are keyed by their primary id."""
    merged = {}
    member_of = {}
    for grp in groups:
        g = unary_union([unwrap(shapely.affinity.translate(geoms[i], 360, 0) if geoms[i].bounds[0] <= -179.9999 else geoms[i]) for i in grp])
        merged[tuple(grp)] = g
        for i in grp:
            member_of[i] = tuple(grp)

    shapes = {}
    done = 0
    for iid, g in geoms.items():
        key = member_of.get(iid)
        if key is not None:
            if iid != key[0]:
                continue
            g = merged[key]
        else:
            g = unwrap(g)
        shp = outline(g)
        if shp is None:
            continue
        minx, miny, maxx, maxy = shp.bounds
        cx, cy = (minx + maxx) / 2, (miny + maxy) / 2
        size = max(maxx - minx, maxy - miny)  # km, longest side
        area = shp.area
        # coarser glyphs for tiny islands, finer for big ones
        f = min(0.045, max(0.006, 0.045 / (1 + math.log10(max(area, 1)))))
        glyph = quantize_rings(shp, cx, cy, size / 100, size * f)
        detail = quantize_rings(shp, cx, cy, size / 400, size * 0.004)
        rp = g.representative_point()
        shapes[key[0] if key else iid] = {
            "glyph": [r.ravel().tolist() for r in glyph],
            "path": svg_path(detail),
            "w": round(maxx - minx, 2),
            "h": round(maxy - miny, 2),
            "rep": (((rp.x + 180) % 360) - 180, rp.y),
            "area": area,
        }
        done += 1
        if done % 2000 == 0:
            log(f"    outlined {done} islands")
    return {"shapes": shapes, "groups": groups}


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

BASINS = [
    # key, label  (order = legend order; capped at 8 categorical colours)
    ("pacific", "Pacific Ocean"),
    ("atlantic", "Atlantic Ocean"),
    ("arctic", "Arctic Ocean"),
    ("sea", "Southeast Asian Seas"),
    ("indian", "Indian Ocean"),
    ("carib", "Caribbean & Gulf of Mexico"),
    ("med", "Mediterranean & Black Sea"),
    ("southern", "Southern Ocean"),
]
FOLD = {"natl": "atlantic", "satl": "atlantic", "baltic": "atlantic", "npac": "pacific", "spac": "pacific"}


# Rough line along the Central American isthmus (lon, lat), west to east.
ISTHMUS = [(-98, 18.5), (-95, 17.5), (-91, 16), (-88, 14.5), (-85, 12.5), (-84, 10.5), (-82.5, 9), (-80, 8.8), (-78, 8.5), (-77, 7.9)]


def isthmus_lat(lon: float) -> float:
    return float(np.interp(lon, [p[0] for p in ISTHMUS], [p[1] for p in ISTHMUS]))


def basin(lat: float, lon: float) -> str:
    """Rough ocean-basin classification from coordinates. Good enough for colour;
    not a hydrographic authority."""
    if lat <= -60:  # the Southern Ocean as the IHO defines it
        return "southern"
    if 66 <= lat < 71.5 and -25 <= lon <= 28:  # Norwegian Sea coast and north Iceland
        return "atlantic"
    if lat >= 66 and lon < -165 and lat < 66.5:  # Bering Strait's southern edge
        return "npac"
    if lat >= 66 or (lat >= 60 and -100 < lon < -60) or (lat >= 51 and -96 < lon < -76):
        return "arctic"
    if lat >= 63.5 and 30 < lon < 100:  # Barents / White Sea
        return "arctic"
    if 53.5 <= lat < 66 and 9.5 <= lon <= 31:
        return "baltic"
    if 50.5 <= lat < 60 and -2.5 <= lon < 9.5:  # North Sea, east of Britain
        return "baltic"
    if (30 <= lat <= 46.5 and 0 <= lon <= 42) or (35 <= lat <= 40.5 and -5.6 <= lon < 0):
        return "med"
    if 40 <= lat <= 48 and 27 <= lon <= 42:  # northern Black Sea, Dnieper delta, Sea of Azov
        return "med"
    if 8 <= lat <= 27.5 and -98 <= lon <= -59:
        # The Central American isthmus splits this box: islands on its Pacific
        # side (Gulf of Fonseca, Nicoya, Panama…) are Pacific, not Caribbean.
        if lon < -77 and lat < isthmus_lat(lon):
            return "npac"
        return "carib"
    if 24 <= lat <= 31.5 and -98 <= lon <= -81.5:
        return "carib"  # northern Gulf of Mexico coast, Florida's west coast
    # Asia–Oceania
    if -11 <= lat <= 21 and 95 <= lon <= 141:
        return "sea"
    if 21 < lat <= 23 and 105 <= lon <= 117.5:  # South China Sea coast (Hong Kong, Leizhou)
        return "sea"
    if lat >= 21 and lon >= 100:
        return "npac"
    if lat < -11 and 95 <= lon and (lon < 142.5 or (lat < -38 and lon < 146)):
        return "indian"  # Australia's west, north and south coasts; the east coast is Pacific
    if 20 <= lon < 95 and lat < 31:  # 31°N takes in the head of the Persian Gulf
        return "indian"
    if lon >= 141 or lon < -100:
        return "npac" if lat >= 0 else "spac"
    # The Americas, west of the Atlantic
    if lat < 8:
        if lon < -70:
            return "spac"
        return "satl" if lat < 0 else "natl"
    if lon < -77 and lat < 8:
        return "npac"
    return "natl" if lat >= 0 else "satl"


CLIMATES = [
    ("tropical", "Tropical", 23.44),
    ("subtropical", "Subtropical", 35),
    ("temperate", "Temperate", 55),
    ("subpolar", "Subpolar", 66.56),
    ("polar", "Polar", 91),
]


def climate(lat: float) -> str:
    a = abs(lat)
    for key, _, lim in CLIMATES:
        if a < lim:
            return key
    return "polar"


# Words in Wikidata's "located in body of water" that clearly belong to one basin.
WATER_HINTS = {
    "pacific": ["Pacific", "Coral Sea", "Tasman", "Sea of Japan", "Okhotsk", "Bering Sea", "East China Sea", "Yellow Sea", "Philippine Sea", "Gulf of California"],
    "atlantic": ["Atlantic", "North Sea", "Baltic", "Irish Sea", "Bay of Biscay", "English Channel", "Norwegian Sea", "Labrador Sea", "Gulf of St. Lawrence", "Gulf of Maine"],
    "indian": ["Indian Ocean", "Bay of Bengal", "Arabian Sea", "Persian Gulf", "Red Sea", "Andaman Sea", "Timor Sea", "Arafura", "Mozambique Channel"],
    "med": ["Mediterranean", "Aegean", "Adriatic", "Ionian", "Tyrrhenian", "Black Sea", "Ligurian", "Marmara"],
    "carib": ["Caribbean", "Gulf of Mexico"],
    "arctic": ["Arctic", "Barents", "Kara Sea", "Laptev", "Beaufort", "Chukchi", "East Siberian", "Hudson Bay", "Baffin Bay", "White Sea"],
    "sea": ["South China Sea", "Java Sea", "Celebes Sea", "Sulu Sea", "Banda Sea", "Flores Sea", "Molucca", "Halmahera", "Makassar"],
    "southern": ["Southern Ocean", "Weddell", "Ross Sea", "Amundsen Sea", "Bellingshausen", "Scotia Sea"],
}


def check_basins(df: pd.DataFrame) -> None:
    """Report islands whose Wikidata body of water names only other basins."""
    bad = []
    for name, water, b in zip(df.display_name, df.body_of_water, df.basin):
        water = clean(water)
        if not water:
            continue
        hits = {k for k, words in WATER_HINTS.items() if any(w in water for w in words)}
        if hits and b not in hits:
            bad.append(f"{name or 'unnamed'} ({b}; water: {water[:60]})")
    note(f"basin check vs Wikidata body of water: {len(bad)} disagreements" + (": " + "; ".join(bad[:25]) if bad else ""))


def lake_islands(df: pd.DataFrame, continents) -> np.ndarray:
    """Islands whose point lies inside a continental mainland polygon are in
    lakes or rivers (the mainland polygons have no holes)."""
    t = pyproj.Transformer.from_crs(WGS84, pyproj.CRS.from_wkt(continents["crs"]), always_xy=True)
    x, y = t.transform(df.lon.values, df.lat.values)
    full = continents["full"]
    shapely.prepare(full)
    return shapely.contains_xy(full, np.asarray(x), np.asarray(y))


# ---------------------------------------------------------------------------
# Main table
# ---------------------------------------------------------------------------

def clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def num(v, nd=None):
    v = clean(v)
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f):
        return None
    return round(f, nd) if nd is not None else (int(f) if f.is_integer() else f)


def commons(url):
    """image_url is .../Special:FilePath/<file>. Derive a thumbnail URL and the
    Commons file page (which carries author and licence)."""
    url = clean(url)
    if not url or "Special:FilePath/" not in url:
        return None
    fname = url.split("Special:FilePath/", 1)[1]
    return {
        "thumb": url + ("&" if "?" in url else "?") + "width=640",
        "page": "https://commons.wikimedia.org/wiki/File:" + fname,
    }


SENT_END = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


def clean_lead(text: str) -> str:
    """The article's first section, whitespace tidied, paragraphs kept (\n\n)."""
    paras = [re.sub(r"\s+", " ", p).strip() for p in re.split(r"\n\s*\n|\n", text)]
    return "\n\n".join(p for p in paras if p)


def trim_lead(text: str, limit: int = 1400) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= limit:
        return text
    out = ""
    for s in SENT_END.split(text):
        if len(out) + len(s) + 1 > limit:
            break
        out = (out + " " + s).strip()
    return out or text[:limit].rsplit(" ", 1)[0] + "…"


def load_leads():
    leads = {}
    with open(ROOT / "island_articles.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            lead = next((s["text"] for s in r["sections"] if s["title"] == ""), "")
            if lead.strip():
                leads[r["island_id"]] = {"title": r.get("title"), "text": clean_lead(lead)}
    return leads


# Hand fixes for errors found while building the app. Keep this list short and
# explain each entry.
OVERRIDES = {
    # Taveuni straddles the 180th meridian; its two halves were named after a
    # nearby islet (Naivonoi) and matched to the wrong Wikidata item.
    "ISL000851": {"name": "Taveuni", "name_en": "Taveuni", "wikidata_id": None, "description": "island in Fiji",
                  "wikipedia_url": "https://en.wikipedia.org/wiki/Taveuni", "wiki_match_confidence": None,
                  "wiki_highlights": None, "wiki_words": None, "image_url": None},
}


def apply_overrides(df):
    for iid, fields in OVERRIDES.items():
        mask = df.island_id == iid
        if not mask.any():
            note(f"override target {iid} not found")
            continue
        for k, v in fields.items():
            df.loc[mask, k] = v
        note(f"manual override {iid}: {', '.join(fields)}")


def notability(df: pd.DataFrame) -> np.ndarray:
    """Default 'how much should this island be shown early' score, 0..1.
    Log area is the backbone; what we know about the island boosts it.
    The lab exposes these weights as sliders; keep them in sync with
    app/src/lib/notability.ts."""
    area = np.log10(df.area_km2.clip(lower=1)) / math.log10(2.2e6)
    words = np.log10(1 + df.wiki_words.fillna(0)) / math.log10(15000)
    score = (
        0.55 * area
        + 0.25 * words.clip(upper=1)
        + 0.06 * df.image_url.notna()
        + 0.06 * (df.population.fillna(0) > 0)
        + 0.04 * df.heritage.notna()
        + 0.04 * df.display_name.notna()
    )
    return score.values


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="rebuild cached geometry stages")
    args = ap.parse_args()

    log("Loading table…")
    df = pd.read_csv(ROOT / "islands_enriched.csv", low_memory=False, dtype={"name_previous": str})
    note(f"{len(df):,} islands in islands_enriched.csv")

    continents = cached("continents", args.fresh, load_continents)
    geo = cached("shapes", args.fresh, lambda: build_shapes(*(lambda g: (g, find_dateline_groups(g)))(read_island_geoms())))
    shapes, groups = geo["shapes"], geo["groups"]

    # --- date-line merges -------------------------------------------------
    by_id = df.set_index("island_id")
    drop = set()
    for grp in groups:
        rows = by_id.loc[grp]
        # Primary row = the piece with the best Wikipedia match, else the largest.
        primary = rows.area_km2.idxmax()
        others = [i for i in grp if i != primary]
        keyed = grp[0]  # shapes were keyed by the group's first id
        if keyed != primary:
            shapes[primary] = shapes.pop(keyed)
        total = rows.area_km2.sum()
        df.loc[df.island_id == primary, "area_km2"] = total
        lon, lat = shapes[primary]["rep"]
        df.loc[df.island_id == primary, ["lon", "lat"]] = [lon, lat]
        drop.update(others)
        names = ", ".join(f"{i} ({by_id.at[i, 'name_en'] if pd.notna(by_id.at[i, 'name_en']) else by_id.at[i, 'name'] if pd.notna(by_id.at[i, 'name']) else 'unnamed'}, {by_id.at[i, 'area_km2']:.0f} km²)" for i in grp)
        note(f"date-line merge → {primary}: {names}; total {total:.0f} km²")
    df = df[~df.island_id.isin(drop)].sort_values("area_km2", ascending=False).reset_index(drop=True)
    apply_overrides(df)

    # --- names -------------------------------------------------------------
    en, local = df.name_en.map(clean), df.name.map(clean)
    df["display_name"] = en.where(en.notna(), local)
    df["local_name"] = np.where(local.notna() & (local != df.display_name), local, None)
    note(f"{df.display_name.notna().sum():,} named, {df.display_name.isna().sum():,} unnamed")

    # --- classification ----------------------------------------------------
    lake = lake_islands(df, continents)
    df["basin"] = [FOLD.get(b, b) for b in (basin(la, lo) for la, lo in zip(df.lat, df.lon))]
    df["river"] = lake
    note(f"{int(lake.sum())} river/delta islands (inside continental mainland outlines)")
    df["climate"] = df.lat.map(climate)
    note("basins: " + ", ".join(f"{k} {v:,}" for k, v in Counter(df.basin).most_common()))
    check_basins(df)

    df["score"] = notability(df)
    df["rank"] = df.score.rank(ascending=False, method="first").astype(int) - 1

    # --- Spilhaus positions -----------------------------------------------
    t = pyproj.Transformer.from_crs(WGS84, SPILHAUS, always_xy=True)
    sx, sy = t.transform(df.lon.values, df.lat.values)

    # --- sovereign lookup table -------------------------------------------
    sov_counts = Counter(df.sovereign.fillna("—"))
    sovs = [s for s, _ in sov_counts.most_common()]
    sov_idx = {s: i for i, s in enumerate(sovs)}
    sov_iso = df.groupby(df.sovereign.fillna("—")).sovereign_iso.first().to_dict()
    basin_idx = {k: i for i, (k, _) in enumerate(BASINS)}
    clim_idx = {k: i for i, (k, _, _) in enumerate(CLIMATES)}

    # --- islands.json (columnar) -----------------------------------------
    leads = load_leads()
    col = {
        "id": [int(i[3:]) for i in df.island_id],
        "name": [clean(v) for v in df.display_name],
        "local": [clean(v) for v in df.local_name],
        "lon": [round(v, 4) for v in df.lon],
        "lat": [round(v, 4) for v in df.lat],
        "sx": [round(v / 1000) for v in sx],  # Spilhaus, km, y up
        "sy": [round(v / 1000) for v in sy],
        "area": [num(v, 2) for v in df.area_km2],
        "sov": [sov_idx[s] for s in df.sovereign.fillna("—")],
        "terr": [clean(t_) if clean(t_) != clean(s) else None for t_, s in zip(df.territory, df.sovereign)],
        "pop": [num(v) for v in df.population],
        "elev": [num(v) for v in df.max_elevation_m],
        "words": [num(v) or 0 for v in df.wiki_words],
        "basin": [basin_idx[b] for b in df.basin],
        "clim": [clim_idx[c] for c in df.climate],
        # bit flags: 1 image, 2 wikipedia, 4 disputed, 8 heritage, 16 lead text, 32 low-confidence wiki match, 64 river island
        "flags": [
            (1 if commons(img) else 0)
            | (2 if clean(wp) else 0)
            | (4 if str(disp) == "True" else 0)
            | (8 if clean(her) else 0)
            | (16 if iid in leads else 0)
            | (32 if conf == "low" else 0)
            | (64 if river else 0)
            for img, wp, disp, her, iid, conf, river in zip(
                df.image_url, df.wikipedia_url, df.disputed, df.heritage, df.island_id, df.wiki_match_confidence, df.river
            )
        ],
        "score": [round(v, 4) for v in df.score],
        "size": [shapes[i]["w"] and round(max(shapes[i]["w"], shapes[i]["h"]), 2) if i in shapes else None for i in df.island_id],
    }
    sizes = {"islands.json": write_json(OUT / "islands.json", col)}

    missing = [i for i in df.island_id if i not in shapes]
    if missing:
        note(f"{len(missing)} islands without usable geometry: {', '.join(missing[:10])}")

    # --- chunked details / shapes / leads ---------------------------------
    for sub in ("details", "shapes", "leads"):
        for old in (OUT / sub).glob("*.json") if (OUT / sub).exists() else []:
            old.unlink()
    n_chunks = math.ceil(len(df) / CHUNK)
    for c in range(n_chunks):
        part = df.iloc[c * CHUNK : (c + 1) * CHUNK]
        details, shp, lds = [], [], {}
        for r in part.itertuples():
            highlights = [h.strip() for h in (clean(r.wiki_highlights) or "").split(" | ") if h.strip()]
            details.append({
                k: v for k, v in {
                    "desc": clean(r.description),
                    "hl": highlights or None,
                    "img": commons(r.image_url),
                    "wiki": clean(r.wikipedia_url),
                    "wd": clean(r.wikidata_id),
                    "conf": clean(r.wiki_match_confidence),
                    "arch": clean(r.archipelago),
                    "water": clean(r.body_of_water),
                    "peak": clean(r.highest_point),
                    "named": clean(r.named_after),
                    "her": clean(r.heritage),
                    "popYear": num(r.population_year),
                    "claim": clean(r.other_claimants),
                    "prev": clean(r.name_previous),
                    "sovIso": clean(r.sovereign_iso),
                    "terrIso": clean(r.territory_iso),
                    "match": clean(r.country_match) if clean(r.country_match) != "within" else None,
                    "src": clean(r.name_source),
                }.items() if v is not None
            })
            s = shapes.get(r.island_id)
            shp.append({"d": s["path"], "w": s["w"], "h": s["h"]} if s else None)
            if r.island_id in leads:
                lds[str(r.Index)] = leads[r.island_id]
        sizes.setdefault("details/*", 0)
        sizes["details/*"] += write_json(OUT / "details" / f"{c:03d}.json", details)
        sizes.setdefault("shapes/*", 0)
        sizes["shapes/*"] += write_json(OUT / "shapes" / f"{c:03d}.json", shp)
        sizes.setdefault("leads/*", 0)
        sizes["leads/*"] += write_json(OUT / "leads" / f"{c:03d}.json", lds)

    # --- continents --------------------------------------------------------
    antarctica = cached("antarctica", args.fresh, load_antarctica)
    continents["draw"] = MultiPolygon([*continents["draw"].geoms, *getattr(antarctica, "geoms", [antarctica])])
    sizes["continents.json"] = write_json(OUT / "continents.json", {"type": "Feature", "properties": {}, "geometry": round_geom(mapping(continents["draw"]), 2)})
    spil = cached("continents_spilhaus", args.fresh, lambda: project_spilhaus_cut(continents["draw"]))
    spil_km = shapely.transform(spil, lambda xy: xy / 1000)
    sizes["continents_spilhaus.json"] = write_json(OUT / "continents_spilhaus.json", {"type": "Feature", "properties": {}, "geometry": round_geom(mapping(spil_km), 0)})

    # --- meta ----------------------------------------------------------------
    meta = {
        "count": len(df),
        "chunk": CHUNK,
        "basins": [{"key": k, "label": l} for k, l in BASINS],
        "climates": [{"key": k, "label": l} for k, l, _ in CLIMATES],
        "sovereigns": [{"name": s, "iso": clean(sov_iso.get(s)), "count": sov_counts[s]} for s in sovs],
        "spilhausExtent": [round(v / 1000) for v in spil.bounds],
        "built": time.strftime("%Y-%m-%d"),
    }
    sizes["meta.json"] = write_json(OUT / "meta.json", meta)

    log("\nAsset sizes:")
    for k, v in sizes.items():
        log(f"  {k:28s} {v / 1e6:6.2f} MB")
    (ROOT / "pipeline" / "report.md").write_text(
        "# Data-quality report\n\nGenerated by `pipeline/build_assets.py`.\n\n" + "\n".join(f"- {r}" for r in report) + "\n",
        encoding="utf-8",
    )
    log("Wrote pipeline/report.md")


def round_geom(gj, nd):
    def rnd(c):
        if isinstance(c, (list, tuple)) and c and isinstance(c[0], (int, float)):
            return [round(c[0], nd) if nd else int(round(c[0])), round(c[1], nd) if nd else int(round(c[1]))]
        return [rnd(x) for x in c]

    return {"type": gj["type"], "coordinates": rnd(gj["coordinates"])}


if __name__ == "__main__":
    main()
