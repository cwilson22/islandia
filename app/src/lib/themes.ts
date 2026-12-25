export type ThemeId = 'postcard';
type RGB = [number, number, number];

export interface Theme {
	id: ThemeId;
	label: string;
	/** basin colours, in meta.basins order. Validated with the dataviz palette
	 *  validator against `ocean` (adjacent pairs). (Antique-chart and night
	 *  themes were tried during development; postcard won.) */
	basins: string[];
	page: string;
	ocean: string;
	land: string;
	landEdge: string;
	frameEdge: string;
	dust: string;
	dustAlpha: number;
	markEdge: string;
	ink: string;
	inkSoft: string;
	panel: string;
	panelEdge: string;
	accent: string;
	font: string;
	labelFont: string;
}

export const THEMES: Record<ThemeId, Theme> = {
	postcard: {
		id: 'postcard',
		label: 'Postcard',
		// light reference palette; four hues sit under 3:1 on the pale ocean,
		// so marks get a dark edge and every mark is named in the tooltip.
		basins: ['#257de0', '#f47230', '#00b894', '#f2a600', '#ee7fac', '#008a17', '#6a4ce2', '#ec4647'],
		page: '#fff6e5',
		ocean: '#d6eff1',
		land: '#fbe7b8',
		landEdge: '#e8c77e',
		frameEdge: '#9fd3da',
		dust: '#2a6f80',
		dustAlpha: 0.35,
		markEdge: '#1d3a45',
		ink: '#1d3a45',
		inkSoft: '#56737c',
		panel: 'rgba(255, 252, 244, 0.92)',
		panelEdge: '#f0d9a6',
		accent: '#f47230',
		font: '"Nunito", "Avenir Next", system-ui, sans-serif',
		labelFont: '"Nunito", "Avenir Next", system-ui, sans-serif'
	}
};

export function rgb(hex: string): RGB {
	const h = hex.replace('#', '');
	return [parseInt(h.slice(0, 2), 16), parseInt(h.slice(2, 4), 16), parseInt(h.slice(4, 6), 16)];
}

export function rgba(hex: string, a: number): [number, number, number, number] {
	return [...rgb(hex), Math.round(a * 255)];
}

/** CSS custom properties for the page chrome. */
export function cssVars(t: Theme): string {
	return [
		`--page:${t.page}`,
		`--ocean:${t.ocean}`,
		`--ink:${t.ink}`,
		`--ink-soft:${t.inkSoft}`,
		`--panel:${t.panel}`,
		`--panel-edge:${t.panelEdge}`,
		`--accent:${t.accent}`,
		`--font:${t.font}`
	].join(';');
}
