#!/usr/bin/env python3
"""
build_island_dataset.py
=======================

Builds a CSV of the world's islands above a size threshold, with location,
area, sovereign country/territory, and name where one can be found.

Pipeline
--------
1. Island polygons (USGS Global Islands, GSHHG, or any polygon file)
   -> filter by area (computed in an equal-area projection)
2. Representative point (always inside the island) -> lat/lon
3. Spatial join to Marine Regions "EEZ + land union" -> sovereign, territory,
   disputed flag, other claimants
4. Names: OpenStreetMap island polygons matched by overlap (best),
   then OSM island points, then GeoNames island points (point-in-polygon)
5. Write CSV (and optionally a GeoPackage with geometries)

Data to download first
----------------------
Islands (required)
    USGS Global Islands (Sayre et al.), public domain:
    https://www.sciencebase.gov/catalog/folder/63bdf25dd34e92aad3cda273
    Use the "Big Islands" layer for >1 km2 (or any layer; the script recomputes
    area itself). If it comes as a File Geodatabase, pass --islands-layer.

Countries (required)
    Marine Regions "Marine and land zones: the union of world country
    boundaries and EEZs" (the EEZ-land union; plain EEZ files also work):
    https://www.marineregions.org/downloads.php
    The union version is preferable because it covers land as well as sea, so
    every island falls inside a polygon.

Names (optional but recommended)
    GeoNames: downloaded automatically with --geonames auto
    (https://download.geonames.org/export/dump/allCountries.zip, ~400 MB).

    OpenStreetMap: extract island features from a planet or regional .pbf
    (https://planet.openstreetmap.org or https://download.geofabrik.de):

        osmium tags-filter planet-latest.osm.pbf nwr/place=island,islet \
            -o osm_islands.osm.pbf
        ogr2ogr -f GPKG osm_islands.gpkg osm_islands.osm.pbf multipolygons points

    Then pass --osm osm_islands.gpkg.

Requirements
------------
    pip install "geopandas>=0.14" pyogrio "shapely>=2" pandas

Example
-------
    python build_island_dataset.py \
        --islands GlobalIslands.gdb --islands-layer BigIslands \
        --eez EEZ_land_union_v4.shp \
        --osm osm_islands.gpkg \
        --geonames auto \
        --min-km2 1 \
        --out islands.csv --gpkg islands.gpkg
"""

import argparse
import csv
import re
import sys
import urllib.request
import zipfile
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

EQUAL_AREA = "EPSG:6933"  # WGS 84 / EASE-Grid 2.0 Global (equal-area)
WGS84 = "EPSG:4326"
GEONAMES_URL = "https://download.geonames.org/export/dump/allCountries.zip"

# GeoNames island feature codes -> priority (lower = preferred as a name)
GEONAMES_CODES = {"ISL": 0, "ISLET": 1, "ISLF": 2, "ISLM": 2, "ISLT": 2}

# Default upper limit drops the continental mainlands (Afro-Eurasia, Americas,
# Antarctica, Australia) but keeps Greenland (~2.1 million km2).
DEFAULT_MAX_KM2 = 3_000_000


def log(msg):
    print(msg, file=sys.stderr, flush=True)


def find_col(df, *candidates):
    """Return the first matching column name (case-insensitive), or None."""
    lower = {c.lower(): c for c in df.columns}
    for c in candidates:
        if c.lower() in lower:
            return lower[c.lower()]
    return None


def read_vector(path, layer=None):
    kwargs = {"layer": layer} if layer else {}
    gdf = gpd.read_file(path, **kwargs)
    if gdf.crs is None:
        log(f"  {path}: no CRS found, assuming WGS84")
        gdf = gdf.set_crs(WGS84)
    return gdf


def fix_polygons(gdf):
    gdf = gdf[gdf.geometry.notna() & ~gdf.geometry.is_empty]
    gdf = gdf[gdf.geom_type.isin(["Polygon", "MultiPolygon"])].copy()
    invalid = ~gdf.geometry.is_valid
    if invalid.any():
        gdf.loc[invalid, "geometry"] = gdf.loc[invalid, "geometry"].buffer(0)
    return gdf


# --------------------------------------------------------------------------
# 1-2. Islands, area, location
# --------------------------------------------------------------------------
def load_islands(path, layer, min_km2, max_km2):
    log("Loading island polygons...")
    gdf = fix_polygons(read_vector(path, layer)).to_crs(WGS84)
    log(f"  {len(gdf):,} polygons read")

    gdf["area_km2"] = gdf.to_crs(EQUAL_AREA).area / 1e6
    gdf = gdf[(gdf["area_km2"] >= min_km2) & (gdf["area_km2"] <= max_km2)]
    gdf = gdf.sort_values("area_km2", ascending=False).reset_index(drop=True)
    log(f"  {len(gdf):,} islands between {min_km2:g} and {max_km2:g} km2")

    src_id = find_col(gdf, "OBJECTID", "FID", "ID", "id", "ISLAND_ID")
    out = gpd.GeoDataFrame(
        {
            "island_id": [f"ISL{i:06d}" for i in range(1, len(gdf) + 1)],
            "source_id": gdf[src_id].values if src_id else None,
            "area_km2": gdf["area_km2"].values,
        },
        geometry=gdf.geometry.values,
        crs=WGS84,
    )
    rep = out.geometry.representative_point()
    out["lat"] = rep.y.values
    out["lon"] = rep.x.values
    out["rep_point"] = rep.values
    return out


# --------------------------------------------------------------------------
# 3. Countries
# --------------------------------------------------------------------------
def add_countries(islands, eez_path, eez_layer):
    log("Assigning countries from EEZ / land layer...")
    eez = read_vector(eez_path, eez_layer).to_crs(WGS84)
    colmap = {
        "sovereign": find_col(eez, "SOVEREIGN1", "SOVEREIGN"),
        "sovereign_iso": find_col(eez, "ISO_SOV1", "ISO_SOV"),
        "territory": find_col(eez, "TERRITORY1", "TERRITORY", "UNION", "GEONAME"),
        "territory_iso": find_col(eez, "ISO_TER1", "ISO_TER"),
        "pol_type": find_col(eez, "POL_TYPE"),
        "sov2": find_col(eez, "SOVEREIGN2"),
        "sov3": find_col(eez, "SOVEREIGN3"),
    }
    if not colmap["sovereign"]:
        sys.exit(f"Could not find a sovereign column in {eez_path}. "
                 f"Columns: {list(eez.columns)}")
    keep = {v: k for k, v in colmap.items() if v}
    eez = eez[list(keep) + ["geometry"]].rename(columns=keep)
    eez = fix_polygons(eez)

    pts = gpd.GeoDataFrame(islands[["island_id"]],
                           geometry=islands["rep_point"], crs=WGS84)
    joined = gpd.sjoin(pts, eez, how="left", predicate="within")
    joined["country_match"] = np.where(joined["sovereign"].notna(), "within", None)

    # Points that fell in no polygon (gaps, coastline mismatch): use nearest.
    missing_ids = joined.loc[joined["sovereign"].isna(), "island_id"].unique()
    if len(missing_ids):
        log(f"  {len(missing_ids):,} islands outside all polygons; using nearest")
        miss = pts[pts["island_id"].isin(missing_ids)].to_crs(EQUAL_AREA)
        near = gpd.sjoin_nearest(miss, eez.to_crs(EQUAL_AREA), how="left",
                                 distance_col="dist_m")
        near["country_match"] = "nearest (" + (near["dist_m"] / 1000).round(1).astype(str) + " km)"
        joined = pd.concat([joined[~joined["island_id"].isin(missing_ids)],
                            pd.DataFrame(near.drop(columns="geometry"))])

    def summarise(g):
        first = g.iloc[0]
        sovs = []
        for col in ("sovereign", "sov2", "sov3"):
            if col in g:
                for v in g[col].dropna():
                    v = str(v).strip()
                    if v and v not in sovs:
                        sovs.append(v)
        pol = " ".join(str(v) for v in g.get("pol_type", pd.Series(dtype=str)).dropna())
        disputed = len(sovs) > 1 or bool(re.search(r"overlap|joint|disput", pol, re.I))
        return pd.Series({
            "sovereign": first.get("sovereign"),
            "sovereign_iso": first.get("sovereign_iso"),
            "territory": first.get("territory"),
            "territory_iso": first.get("territory_iso"),
            "disputed": disputed,
            "other_claimants": "; ".join(sovs[1:]) or None,
            "country_match": first.get("country_match"),
        })

    summary = joined.groupby("island_id", sort=False).apply(summarise, include_groups=False)
    return islands.merge(summary, left_on="island_id", right_index=True, how="left")


# --------------------------------------------------------------------------
# 4. Names
# --------------------------------------------------------------------------
NAME_EN_RE = re.compile(r'"name:en"=>"((?:[^"\\]|\\.)*)"')


def osm_name_en(other_tags):
    if not isinstance(other_tags, str):
        return None
    m = NAME_EN_RE.search(other_tags)
    return m.group(1) if m else None


def load_osm(path):
    """Return (polygons, points) GeoDataFrames with name, name_en, place."""
    import pyogrio

    layers = [row[0] for row in pyogrio.list_layers(path)]
    out = {}
    for kind, layer in (("polygons", "multipolygons"), ("points", "points")):
        if layer not in layers:
            log(f"  OSM file has no '{layer}' layer; skipping OSM {kind}")
            out[kind] = None
            continue
        gdf = read_vector(path, layer).to_crs(WGS84)
        place_col = find_col(gdf, "place")
        other = find_col(gdf, "other_tags")
        if place_col is None:
            place = gdf[other].fillna("").str.extract(r'"place"=>"([^"]*)"')[0] if other else None
        else:
            place = gdf[place_col]
        if place is not None:
            gdf = gdf[place.isin(["island", "islet"])]
        gdf = gdf[gdf["name"].notna() & (gdf["name"].str.strip() != "")]
        gdf = gpd.GeoDataFrame({
            "name": gdf["name"].values,
            "name_en": gdf[other].map(osm_name_en).values if other else None,
            "priority": 0,
        }, geometry=gdf.geometry.values, crs=WGS84)
        if kind == "polygons":
            gdf = fix_polygons(gdf)
        log(f"  OSM {kind}: {len(gdf):,} named island features")
        out[kind] = gdf
    return out["polygons"], out["points"]


def match_polygons(islands, osm_polys, min_iou):
    """Best OSM polygon per island by intersection-over-union."""
    isl = islands[["island_id", "geometry"]].to_crs(EQUAL_AREA)
    osm = osm_polys.to_crs(EQUAL_AREA).reset_index(drop=True)
    pairs = gpd.sjoin(isl, osm[["geometry"]], predicate="intersects", how="inner")
    if pairs.empty:
        return pd.DataFrame(columns=["island_id", "name", "name_en", "match_score"])

    a = gpd.GeoSeries(isl.geometry.loc[pairs.index].values, crs=EQUAL_AREA)
    b = gpd.GeoSeries(osm.geometry.loc[pairs["index_right"]].values, crs=EQUAL_AREA)
    inter = a.intersection(b).area.values
    union = a.area.values + b.area.values - inter
    df = pd.DataFrame({
        "island_id": pairs["island_id"].values,
        "name": osm["name"].loc[pairs["index_right"]].values,
        "name_en": osm["name_en"].loc[pairs["index_right"]].values,
        "match_score": np.where(union > 0, inter / union, 0),
    })
    df = df[df["match_score"] >= min_iou]
    return df.sort_values("match_score", ascending=False).drop_duplicates("island_id")


def match_points(islands, points):
    """Points inside each island; pick lowest priority, then nearest the island's
    representative point. Also returns how many candidates there were."""
    if points is None or points.empty:
        return pd.DataFrame(columns=["island_id", "name", "name_en", "candidates"])
    isl = islands[["island_id", "geometry"]]
    hits = gpd.sjoin(points, isl, predicate="within", how="inner")
    if hits.empty:
        return pd.DataFrame(columns=["island_id", "name", "name_en", "candidates"])
    rep = islands.set_index("island_id")["rep_point"]
    hp = gpd.GeoSeries(hits.geometry.values, crs=WGS84).to_crs(EQUAL_AREA)
    rp = gpd.GeoSeries(rep.loc[hits["island_id"]].values, crs=WGS84).to_crs(EQUAL_AREA)
    hits = hits.assign(dist=hp.distance(rp).values)
    counts = hits.groupby("island_id")["name"].nunique().rename("candidates")
    best = (hits.sort_values(["priority", "dist"])
                .drop_duplicates("island_id")[["island_id", "name", "name_en"]])
    return best.merge(counts, left_on="island_id", right_index=True)


def load_geonames(spec, cache_dir):
    if spec == "auto":
        path = Path(cache_dir) / "allCountries.zip"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            log(f"  Downloading {GEONAMES_URL} (~400 MB)...")
            urllib.request.urlretrieve(GEONAMES_URL, path)
    else:
        path = Path(spec)

    log(f"  Reading GeoNames from {path} (takes a few minutes)...")
    cols = {0: "geonameid", 1: "name", 4: "lat", 5: "lon", 6: "fclass", 7: "fcode"}
    if path.suffix == ".zip":
        fh = zipfile.ZipFile(path).open("allCountries.txt")
    else:
        fh = open(path, "rb")
    frames = []
    with fh:
        for chunk in pd.read_csv(fh, sep="\t", header=None, usecols=list(cols),
                                 dtype=str, quoting=csv.QUOTE_NONE,
                                 keep_default_na=False, chunksize=1_000_000,
                                 encoding="utf-8"):
            chunk = chunk.rename(columns=cols)
            frames.append(chunk[(chunk["fclass"] == "T") &
                                chunk["fcode"].isin(GEONAMES_CODES)])
    df = pd.concat(frames, ignore_index=True)
    log(f"  GeoNames: {len(df):,} island points")
    return gpd.GeoDataFrame(
        {"name": df["name"], "name_en": None,
         "priority": df["fcode"].map(GEONAMES_CODES)},
        geometry=gpd.points_from_xy(df["lon"].astype(float), df["lat"].astype(float)),
        crs=WGS84,
    )


def add_names(islands, osm_path, geonames_spec, cache_dir, min_iou):
    islands = islands.copy()
    for c in ("name", "name_en", "name_source", "name_score", "name_candidates"):
        islands[c] = None

    def fill(matches, source, score_col=None):
        if matches is None or matches.empty:
            return 0
        m = matches.set_index("island_id")
        todo = islands["name"].isna() & islands["island_id"].isin(m.index)
        ids = islands.loc[todo, "island_id"]
        islands.loc[todo, "name"] = m.loc[ids, "name"].values
        islands.loc[todo, "name_en"] = m.loc[ids, "name_en"].values
        islands.loc[todo, "name_source"] = source
        if score_col:
            islands.loc[todo, "name_score"] = m.loc[ids, score_col].round(3).values
        if "candidates" in m:
            islands.loc[todo, "name_candidates"] = m.loc[ids, "candidates"].values
        return int(todo.sum())

    if osm_path:
        log("Matching names from OpenStreetMap...")
        polys, pts = load_osm(osm_path)
        if polys is not None:
            n = fill(match_polygons(islands, polys, min_iou), "osm_polygon", "match_score")
            log(f"  {n:,} named from OSM polygons")
        n = fill(match_points(islands, pts), "osm_point")
        log(f"  {n:,} named from OSM points")

    if geonames_spec:
        log("Matching names from GeoNames...")
        n = fill(match_points(islands, load_geonames(geonames_spec, cache_dir)), "geonames")
        log(f"  {n:,} named from GeoNames")

    log(f"  {islands['name'].notna().sum():,} of {len(islands):,} islands have a name")
    return islands


# --------------------------------------------------------------------------
# 5. Output
# --------------------------------------------------------------------------
COLUMNS = ["island_id", "name", "name_en", "name_source", "name_score",
           "name_candidates", "lat", "lon", "area_km2", "sovereign",
           "sovereign_iso", "territory", "territory_iso", "disputed",
           "other_claimants", "country_match", "source_id"]


def write_outputs(islands, out_csv, out_gpkg, include_wkt):
    df = pd.DataFrame(islands.drop(columns=["geometry", "rep_point"]))
    df["lat"] = df["lat"].round(5)
    df["lon"] = df["lon"].round(5)
    df["area_km2"] = df["area_km2"].round(3)
    cols = [c for c in COLUMNS if c in df.columns]
    if include_wkt:
        df["wkt"] = islands.geometry.simplify(0.001).to_wkt().values
        cols.append("wkt")
    df[cols].to_csv(out_csv, index=False, encoding="utf-8")
    log(f"Wrote {out_csv} ({len(df):,} rows)")

    if out_gpkg:
        gdf = gpd.GeoDataFrame(df[cols], geometry=islands.geometry.values, crs=WGS84)
        gdf.to_file(out_gpkg, layer="islands", driver="GPKG")
        log(f"Wrote {out_gpkg}")


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--islands", required=True, help="Island polygon file (shp, gpkg, gdb, ...)")
    p.add_argument("--islands-layer", help="Layer name, if the file has several")
    p.add_argument("--eez", required=True, help="Marine Regions EEZ / EEZ-land union file")
    p.add_argument("--eez-layer")
    p.add_argument("--osm", help="GPKG with OSM 'multipolygons' and 'points' layers")
    p.add_argument("--geonames", help="'auto' to download, or path to allCountries.zip/.txt")
    p.add_argument("--cache-dir", default="data_cache")
    p.add_argument("--min-km2", type=float, default=1.0)
    p.add_argument("--max-km2", type=float, default=DEFAULT_MAX_KM2,
                   help="Upper limit; default excludes continental mainlands")
    p.add_argument("--min-iou", type=float, default=0.5,
                   help="Minimum overlap (IoU) to accept an OSM polygon's name")
    p.add_argument("--out", default="islands.csv")
    p.add_argument("--gpkg", help="Also write a GeoPackage with geometries")
    p.add_argument("--wkt", action="store_true",
                   help="Add a simplified WKT geometry column to the CSV")
    a = p.parse_args()

    islands = load_islands(a.islands, a.islands_layer, a.min_km2, a.max_km2)
    islands = add_countries(islands, a.eez, a.eez_layer)
    islands = add_names(islands, a.osm, a.geonames, a.cache_dir, a.min_iou)
    write_outputs(islands, a.out, a.gpkg, a.wkt)


if __name__ == "__main__":
    main()