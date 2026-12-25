import { asset } from '$app/paths';

/** Columnar island table, as written by pipeline/build_assets.py. Index i is the
 *  island's position (sorted by area, largest first). */
export interface IslandColumns {
	id: number[];
	name: (string | null)[];
	local: (string | null)[];
	lon: number[];
	lat: number[];
	/** Spilhaus projection, km, y up */
	sx: number[];
	sy: number[];
	area: number[];
	sov: number[];
	terr: (string | null)[];
	pop: (number | null)[];
	elev: (number | null)[];
	words: number[];
	basin: number[];
	clim: number[];
	flags: number[];
	score: number[];
	/** longest side of the outline, km */
	size: (number | null)[];
}

export const FLAG = {
	image: 1,
	wikipedia: 2,
	disputed: 4,
	heritage: 8,
	lead: 16,
	lowConfidence: 32,
	river: 64
} as const;

export interface Meta {
	count: number;
	chunk: number;
	basins: { key: string; label: string }[];
	climates: { key: string; label: string }[];
	sovereigns: { name: string; iso: string | null; count: number }[];
	spilhausExtent: [number, number, number, number];
	built: string;
}

export interface Details {
	desc?: string;
	hl?: string[];
	img?: { thumb: string; page: string };
	wiki?: string;
	wd?: string;
	conf?: 'high' | 'medium' | 'low';
	arch?: string;
	water?: string;
	peak?: string;
	named?: string;
	her?: string;
	popYear?: number;
	claim?: string;
	prev?: string;
	sovIso?: string;
	terrIso?: string;
	match?: string;
	src?: string;
}

export interface Shape {
	d: string;
	w: number;
	h: number;
}

export interface Lead {
	title: string;
	text: string;
}

export interface Dataset {
	n: number;
	cols: IslandColumns;
	meta: Meta;
}

export type Geo = { type: 'Feature'; properties: object; geometry: GeoJSON.Geometry };

const url = (p: string) => asset(`data/${p}` as never);

async function getJSON<T>(p: string): Promise<T> {
	const r = await fetch(url(p));
	if (!r.ok) throw new Error(`${p}: ${r.status}`);
	return r.json();
}

export async function loadDataset(): Promise<Dataset> {
	const [cols, meta] = await Promise.all([getJSON<IslandColumns>('islands.json'), getJSON<Meta>('meta.json')]);
	return { n: cols.id.length, cols, meta };
}

export const loadContinents = () => getJSON<Geo>('continents.json');
export const loadSpilhausContinents = () => getJSON<Geo>('continents_spilhaus.json');

/** Coarse outlines: per island an array of rings, each a flat [x,y,x,y…] list in
 *  -50..50 units, 100 = the island's longest side (y down). */

const chunkCache = new Map<string, Promise<unknown>>();
function chunk<T>(kind: string, c: number): Promise<T> {
	const key = `${kind}/${String(c).padStart(3, '0')}.json`;
	if (!chunkCache.has(key)) chunkCache.set(key, getJSON<T>(key));
	return chunkCache.get(key) as Promise<T>;
}

export async function loadDetails(ds: Dataset, i: number) {
	const c = Math.floor(i / ds.meta.chunk);
	const j = i % ds.meta.chunk;
	const [details, shapes, leads] = await Promise.all([
		chunk<Details[]>('details', c),
		chunk<(Shape | null)[]>('shapes', c),
		chunk<Record<string, Lead>>('leads', c)
	]);
	return { details: details[j], shape: shapes[j], lead: leads[String(i)] ?? null };
}

export function displayName(ds: Dataset, i: number) {
	return ds.cols.name[i] ?? `Unnamed island #${ds.cols.id[i].toLocaleString()}`;
}

export const islandCode = (ds: Dataset, i: number) => `ISL${String(ds.cols.id[i]).padStart(6, '0')}`;
