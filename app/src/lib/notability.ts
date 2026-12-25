import { FLAG, type Dataset } from './data';

/** Weights of the notability score. Defaults mirror pipeline/build_assets.py. */
export interface Weights {
	area: number;
	words: number;
	image: number;
	population: number;
	heritage: number;
	named: number;
}

export const DEFAULT_WEIGHTS: Weights = {
	area: 0.55,
	words: 0.25,
	image: 0.06,
	population: 0.06,
	heritage: 0.04,
	named: 0.04
};

const LOG_MAX_AREA = Math.log10(2.2e6);
const LOG_MAX_WORDS = Math.log10(15000);

export function scores(ds: Dataset, w: Weights): Float32Array {
	const { area, words, flags, pop, name } = ds.cols;
	const out = new Float32Array(ds.n);
	for (let i = 0; i < ds.n; i++) {
		out[i] =
			(w.area * Math.log10(Math.max(area[i], 1))) / LOG_MAX_AREA +
			w.words * Math.min(1, Math.log10(1 + words[i]) / LOG_MAX_WORDS) +
			(flags[i] & FLAG.image ? w.image : 0) +
			((pop[i] ?? 0) > 0 ? w.population : 0) +
			(flags[i] & FLAG.heritage ? w.heritage : 0) +
			(name[i] ? w.named : 0);
	}
	return out;
}

/** Island indices ordered most-notable first, and each island's rank. */
export function ranking(score: Float32Array) {
	const order = Uint32Array.from({ length: score.length }, (_, i) => i).sort((a, b) => score[b] - score[a]);
	const rank = new Uint32Array(score.length);
	order.forEach((i, r) => (rank[i] = r));
	return { order, rank };
}
