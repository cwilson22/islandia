import { MAP_HEIGHT, coastLines, continentsGeo, mapProjection, projectIslands, projectRings, spilhausLand, spilhausToWorld } from './geo';
import { WORLD, type LensId, type LensInput, type LensLayout, type Ring, type SizeBy } from './types';
import type { Dataset } from '../data';

export * from './types';

/** Islands with no population figure (uninhabited, or simply unrecorded) are
 *  sized as if they had this many people: the smallest dot. */
const NO_POP = 1;

/** The quantity marks are sized by: area in km², or population. */
export function sizeValues(ds: Dataset, sizeBy: SizeBy): Float64Array {
	if (sizeBy === 'pop') return Float64Array.from(ds.cols.pop, (v) => Math.max(v ?? NO_POP, 1));
	return Float64Array.from(ds.cols.area, (a) => Math.max(a, 1));
}

/** Base radius for an island, in base-radius units (the map lenses multiply by
 *  MAP_SCALE).
 *  - area: grows with log(area), so a 1 km² islet and Greenland differ by ~5×,
 *    not ~1500×.
 *  - pop: a power scale, so population differences stand out: the most
 *    populous island gets `popMax`, and radius ∝ population^0.3 below that. */
export function baseRadius(ds: Dataset, sizeBy: SizeBy, popMax = 18): Float32Array {
	const v = sizeValues(ds, sizeBy);
	if (sizeBy === 'area') return Float32Array.from(v, (a) => 1 + 0.6 * Math.log10(a));
	let top = 1;
	for (const x of v) top = Math.max(top, x);
	const floor = 0.7;
	return Float32Array.from(v, (x) => floor + (popMax - floor) * (x / top) ** 0.3);
}

/** Radius scale of the map-like lenses, in world units per base-radius unit, at
 *  the fitted world view. (The renderer shrinks these in world terms as you zoom.) */
const MAP_SCALE = 1.6;
/** The equirectangular map is half as tall as the square lenses, so it's fitted
 *  to the window's width and drawn ~1.7× larger; shrink its circles to match. */
const EQUIRECT_SCALE = 0.95;

const scaled = (base: Float32Array, k: number) => base.map((r) => r * k);

// ---------------------------------------------------------------------------

async function mapLens(input: LensInput): Promise<LensLayout> {
	const projection = mapProjection();
	const positions = projectIslands(input.ds, projection);
	const radius = scaled(input.baseRadius, EQUIRECT_SCALE);
	const geo = await continentsGeo();
	const land = projectRings(projection, geo);
	const coast = coastLines(projection, geo);
	const frame: Ring[] = [
		[
			[0, 0],
			[WORLD, 0],
			[WORLD, MAP_HEIGHT],
			[0, MAP_HEIGHT]
		]
	];
	return { positions, radius, bounds: [0, 0, WORLD, MAP_HEIGHT], wrap: WORLD, background: { frame, land, coast } };
}

async function spilhausLens(input: LensInput): Promise<LensLayout> {
	const { sx, sy } = input.ds.cols;
	const positions = new Float32Array(input.ds.n * 2);
	for (let i = 0; i < input.ds.n; i++) {
		const [x, y] = spilhausToWorld(sx[i], sy[i]);
		positions[2 * i] = x;
		positions[2 * i + 1] = y;
	}
	const radius = scaled(input.baseRadius, MAP_SCALE);
	const frame: Ring[] = [
		[
			[0, 0],
			[WORLD, 0],
			[WORLD, WORLD],
			[0, WORLD]
		]
	];
	return { positions, radius, bounds: [0, 0, WORLD, WORLD], background: { frame, land: await spilhausLand() } };
}

export const LENSES: { id: LensId; label: string; blurb: string }[] = [
	{ id: 'map', label: 'ER', blurb: 'Equirectangular projection – longitude and latitude as a simple grid.' },
	{ id: 'spilhaus', label: 'Spilhaus', blurb: 'The world ocean as one body of water, with the continents at the edges.' }
];

export function computeLayout(lens: LensId, input: LensInput): Promise<LensLayout> {
	switch (lens) {
		case 'map':
			return mapLens(input);
		case 'spilhaus':
			return spilhausLens(input);
	}
}
