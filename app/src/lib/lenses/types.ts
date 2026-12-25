import type { Dataset } from '../data';

/** All lenses lay islands out in one shared "world" space: roughly 1000 units
 *  wide, y pointing down. Keeping every lens in the same space is what lets an
 *  island morph from one lens to another. */
export const WORLD = 1000;

export type LensId = 'map' | 'spilhaus';

/** What a mark's size encodes. */
export type SizeBy = 'area' | 'pop';

export interface LensInput {
	ds: Dataset;
	/** island indices, most notable first */
	order: Uint32Array;
	/** base radius per island, in world units at the lens's natural scale */
	baseRadius: Float32Array;
	/** what the marks are sized by */
	sizeBy: SizeBy;
}

/** A polygon ring list in world coordinates. */
export type Ring = [number, number][];

export interface LensBackground {
	/** the ocean / globe outline, if the lens has one */
	frame: Ring[];
	/** land, drawn as context only */
	land: Ring[];
	/** coastline paths, when the land's own outline would show cut edges */
	coast?: Ring[];
}

export interface LensLayout {
	/** x,y per island, interleaved */
	positions: Float32Array;
	/** radius per island, world units */
	radius: Float32Array;
	bounds: [number, number, number, number];
	/** the layout repeats every `wrap` world units horizontally (a wrapping map) */
	wrap?: number;
	background: LensBackground;
}
