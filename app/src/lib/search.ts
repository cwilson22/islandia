import type { Dataset } from './data';

/** Lowercase, strip accents and apostrophe-like marks, collapse spaces. */
export function normalize(s: string): string {
	return s
		.normalize('NFD')
		.replace(/[\u0300-\u036f]/g, '')
		.replace(/[ʻʼ‘’'`ʿʾ]/g, '')
		.toLowerCase()
		.replace(/[^a-z0-9]+/g, ' ')
		.trim();
}

export interface SearchIndex {
	/** normalized display name and local name per island ('' if none) */
	names: string[];
	locals: string[];
}

export function buildSearchIndex(ds: Dataset): SearchIndex {
	return {
		names: ds.cols.name.map((n) => (n ? normalize(n) : '')),
		locals: ds.cols.local.map((n) => (n ? normalize(n) : ''))
	};
}

function matchScore(name: string, q: string): number {
	if (!name) return 0;
	if (name === q) return 100;
	if (name.startsWith(q)) return 60;
	if (name.includes(' ' + q)) return 40;
	if (name.includes(q)) return 20;
	return 0;
}

/** Best matches for `query`: exact > prefix > word start > anywhere, ties broken
 *  by notability. */
export function searchIslands(index: SearchIndex, query: string, notability: ArrayLike<number>, limit = 8): number[] {
	const q = normalize(query);
	if (q.length < 2) return [];
	const hits: { i: number; s: number }[] = [];
	for (let i = 0; i < index.names.length; i++) {
		const s = Math.max(matchScore(index.names[i], q), matchScore(index.locals[i], q) * 0.9);
		if (s > 0) hits.push({ i, s: s + 10 * notability[i] });
	}
	hits.sort((a, b) => b.s - a.s);
	return hits.slice(0, limit).map((h) => h.i);
}
