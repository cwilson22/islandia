import { geoEquirectangular, geoStream, type GeoProjection, type GeoStream } from 'd3';
import { loadContinents, loadSpilhausContinents, type Dataset, type Geo } from '../data';
import { WORLD, type Ring } from './types';

/** Equirectangular (plate carrée): longitude and latitude map straight to x
 *  and y, so the world is a WORLD × WORLD/2 rectangle. 150°E sits in the
 *  middle, so the initial view has Indonesia → Polynesia as one unbroken sweep;
 *  the map wraps around horizontally, so nothing is ever cut off for long. */
export const MAP_HEIGHT = WORLD / 2;
export function mapProjection(): GeoProjection {
	return geoEquirectangular()
		.rotate([-150, 0])
		.scale(WORLD / (2 * Math.PI))
		.translate([WORLD / 2, MAP_HEIGHT / 2])
		.clipExtent([
			[0, 0],
			[WORLD, MAP_HEIGHT]
		]);
}

/** Run GeoJSON through a projection (with its clipping) and collect the rings.
 *  Each ring becomes its own polygon; our land has no holes, so that's enough. */
export function projectRings(projection: GeoProjection, object: GeoJSON.GeoJsonObject | { type: 'Sphere' }, minPoints = 3): Ring[] {
	const rings: Ring[] = [];
	let ring: Ring = [];
	const sink: GeoStream = {
		point(x, y) {
			ring.push([x, y]);
		},
		lineStart() {
			ring = [];
		},
		lineEnd() {
			if (ring.length >= minPoints) rings.push(ring);
		},
		polygonStart() {},
		polygonEnd() {},
		sphere() {}
	};
	// d3's typings don't cover the Sphere pseudo-geometry, but it is supported.
	geoStream(object as GeoJSON.GeoJsonObject as never, projection.stream(sink));
	return rings;
}

/**
 * Coastlines of polygon land, as paths. Edges that only exist because the
 * data was cut (along the antimeridian, or the bottom of Antarctica at the
 * pole) are left out, so the wrapped map shows no seams.
 */
export function coastLines(projection: GeoProjection, land: GeoJSON.Feature | GeoJSON.Geometry): Ring[] {
	const g = land.type === 'Feature' ? (land as GeoJSON.Feature).geometry : (land as GeoJSON.Geometry);
	const polys = g.type === 'MultiPolygon' ? g.coordinates : g.type === 'Polygon' ? [g.coordinates] : [];
	const artificial = (a: GeoJSON.Position, b: GeoJSON.Position) =>
		(Math.abs(a[0]) >= 179.99 && Math.abs(b[0]) >= 179.99) || (a[1] <= -89.9 && b[1] <= -89.9);
	const lines: GeoJSON.Position[][] = [];
	for (const poly of polys)
		for (const ring of poly) {
			let cur: GeoJSON.Position[] = [ring[0]];
			for (let j = 1; j < ring.length; j++) {
				if (artificial(ring[j - 1], ring[j])) {
					if (cur.length > 1) lines.push(cur);
					cur = [ring[j]];
				} else cur.push(ring[j]);
			}
			if (cur.length > 1) lines.push(cur);
		}
	return projectRings(projection, { type: 'MultiLineString', coordinates: lines } as GeoJSON.MultiLineString, 2);
}

export function projectIslands(ds: Dataset, projection: GeoProjection): Float32Array {
	const out = new Float32Array(ds.n * 2);
	for (let i = 0; i < ds.n; i++) {
		const p = projection([ds.cols.lon[i], ds.cols.lat[i]]) ?? [NaN, NaN];
		out[2 * i] = p[0];
		out[2 * i + 1] = p[1];
	}
	return out;
}

let continents: Promise<Geo> | null = null;
export const continentsGeo = () => (continents ??= loadContinents());

/** Spilhaus coordinates (km, y up, ±~11 800) → world space (y down). */
export const SPILHAUS_HALF = 11803;
export const spilhausToWorld = (x: number, y: number): [number, number] => [
	((x + SPILHAUS_HALF) / (2 * SPILHAUS_HALF)) * WORLD,
	((SPILHAUS_HALF - y) / (2 * SPILHAUS_HALF)) * WORLD
];

let spil: Promise<Ring[]> | null = null;
export function spilhausLand(): Promise<Ring[]> {
	return (spil ??= loadSpilhausContinents().then((f) => {
		const g = f.geometry as GeoJSON.MultiPolygon | GeoJSON.Polygon;
		const polys = g.type === 'MultiPolygon' ? g.coordinates : [g.coordinates];
		return polys.map((poly) => poly[0].map(([x, y]) => spilhausToWorld(x, y)));
	}));
}
