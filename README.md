# Islandia

An interactive map of every island on Earth larger than 1 km² – all 22,468 of them. Pan and zoom an equirectangular or Spilhaus world map, size the dots by area or population, search for an island, or hit **Surprise me!** to meet one you've never heard of.

## Layout

- `app/` – the SvelteKit site (static, deployed to GitHub Pages)
- `pipeline/build_assets.py` – turns the island dataset into the JSON the site loads (`app/static/data/`)
- `build_island_dataset.py`, `enrich_islands_wikidata.py` – build `islands_enriched.csv` from the source data

## Running locally

```sh
cd app
npm install
npm run dev
```

## Rebuilding the data

The raw sources are not in the repository (they are large). With them in place:

```sh
python -m venv .venv && .venv/bin/pip install numpy pandas shapely pyogrio pyproj
.venv/bin/python pipeline/build_assets.py
```

## Data sources

USGS/Esri/UNEP-WCMC Global Islands (Sayre et al. 2019), Flanders Marine Institute's EEZ–land union (v4), GeoNames, Wikidata, Wikipedia and Wikimedia Commons. Full citations and licences are in the app's "About the data" panel.
