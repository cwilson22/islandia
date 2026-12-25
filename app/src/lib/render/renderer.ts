import { Deck, LinearInterpolator, OrthographicView, type Layer, type PickingInfo } from '@deck.gl/core';
import { PathLayer, PolygonLayer, ScatterplotLayer, SolidPolygonLayer, TextLayer } from '@deck.gl/layers';
import { easeCubicInOut } from 'd3';
import type { Dataset } from '../data';
import type { LensLayout, Ring } from '../lenses/types';
import { rgb, rgba, type Theme } from '../themes';
import { liftGhostPointers, MapController, TouchDebug } from './touch';

export interface ViewState {
	target: [number, number, number];
	zoom: number;
}

/**
 * Which islands are drawn as full marks (the rest are dust):
 * `base` islands at `fitZoom`, ×4 per zoom level, most notable first. With
 * `declutter`, an island is held back while its circle would overlap a more
 * notable one by more than that share of the smaller circle's diameter.
 */
export type Reveal = { kind: 'rank'; base: number; fitZoom: number; declutter?: number };

/**
 * How mark sizes respond to zoom: radii (as given) apply at `fitZoom`; marks
 * grow only `growth`× as fast as the map on screen (0 = constant pixel size),
 * so in dense areas they shrink relative to the map as you zoom in.
 */
export type Sizing = { kind: 'screen'; fitZoom: number; growth: number };

export interface Scene {
	ds: Dataset;
	layout: LensLayout;
	theme: Theme;
	/** island indices, most notable first */
	order: Uint32Array;
	rank: Uint32Array;
	reveal: Reveal;
	sizing: Sizing;
	labels: boolean;
	/** always drawn as a mark, revealed or not */
	selected: number | null;
	/** morph positions/radii from what is on screen now */
	animate: boolean;
}

export interface RendererEvents {
	/** how many islands are revealed, when that changes */
	onReveal?: (count: number) => void;
	onHover?: (i: number | null, x: number, y: number) => void;
	onClick?: (i: number | null) => void;
	onView?: (v: ViewState) => void;
}

export const MORPH_MS = 1400;
const MAX_LABELS = 1500;

const clamp01 = (x: number) => (x < 0 ? 0 : x > 1 ? 1 : x);
const MAX_ZOOM = 13;
/** during a gesture, the costly part of a redraw runs at most this often */
const FULL_EVERY_MS = 200;
/** px kept clear at the left and right of a layout that doesn't wrap, when fitted */
const SIDE_MARGIN = 8;
/** once zoomed in, how far past its left/right edge a non-wrapping layout may be
 *  panned, as a share of the window's width, so a strip beyond the edge shows */
const SIDE_OVERSCROLL = 0.2;
/** how long the view takes to ease back inside its bounds after a gesture */
const SETTLE_MS = 300;
const TOUCH_EVENTS = ['touchstart', 'touchmove', 'touchend', 'touchcancel'] as const;

/** What the view is fitted to: a layout's bounds, and whether it wraps. */
export type Fittable = Pick<LensLayout, 'bounds' | 'wrap'>;

/** Column-major translation, for drawing a wrapped layout's neighbouring copies. */
const shiftX = (dx: number) => new Float32Array([1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, dx, 0, 0, 1]);

/**
 * Draws a Scene with deck.gl in an orthographic "world" view.
 *
 * Morphs are interpolated on the CPU: `shownPos`/`shownRad` hold what is on
 * screen, and each animation frame lerps them toward the scene's layout and
 * hands deck.gl fresh binary attributes. (deck.gl's own attribute transitions
 * run on the GPU via transform feedback, which isn't available everywhere.)
 */
export class Renderer {
	deck: Deck<OrthographicView>;
	view: ViewState = { target: [500, 500, 0], zoom: 0 };
	/** islands currently drawn as marks */
	revealedNow: Uint32Array<ArrayBufferLike> = new Uint32Array();
	/** the view labels were last laid out for */
	private labelView: ViewState = this.view;
	private scene: Scene | null = null;
	private shownPos: Float32Array<ArrayBufferLike> = new Float32Array();
	private shownRad: Float32Array<ArrayBufferLike> = new Float32Array();
	private morphing = false;
	private morphRaf = 0;
	private version = 0;
	private shownMask = new Uint8Array();
	private lastCount = -1;
	/** screen space covered by UI along the top and bottom edges, in px */
	private insets = { top: 0, bottom: 0 };
	/** which copies of a wrapping layout were last drawn */
	private copyKey = '';
	/** no constraining while a programmatic flight is under way */
	private flyingUntil = 0;
	// Frame scheduling: view changes coalesce into one redraw per frame. A full
	// redraw (what's revealed, labels) is costly on phones, so during a gesture
	// it runs at most every FULL_EVERY_MS; in between only the dot sizes follow
	// the zoom (via radiusScale on the last layers).
	private raf = 0;
	private fullDue = false;
	private lastFull = 0;
	private idleTimer: ReturnType<typeof setTimeout> | undefined;
	private gesture = false;
	/** fingers currently on the screen; setting the view while any are down resets deck.gl's gesture */
	private touches = 0;
	private onTouch = (e: TouchEvent) => {
		this.touches = e.touches.length;
		const lifted = liftGhostPointers(this.deck, e.touches);
		if (this.debug) {
			this.debug.fingers = this.touches;
			this.debug.ghosts += lifted;
		}
		if (!this.touches) setTimeout(() => (this.free ? this.settle() : this.pendingRefit && this.refit(this.pendingRefitMs)), 0);
	};
	private pendingRefit = false;
	private pendingRefitMs = 0;
	/**
	 * Set while a drag or pinch is under way and until the view settles after it:
	 * the view isn't held inside its bounds meanwhile (a view handed back to
	 * deck.gl mid-gesture fights the gesture), and eases back once it ends.
	 */
	private free = false;
	private debug: TouchDebug | null = null;
	private lastLayers: Layer[] = [];
	private lastK = 1;

	constructor(
		parent: HTMLDivElement,
		private events: RendererEvents = {}
	) {
		for (const t of TOUCH_EVENTS) window.addEventListener(t, this.onTouch, { passive: true, capture: true });
		this.deck = new Deck({
			parent,
			views: new OrthographicView({ id: 'world', flipY: true }),
			// Not `smooth`: an animated zoom is cancelled whenever the view is constrained.
			controller: { type: MapController, scrollZoom: { speed: 0.008 }, inertia: 400, doubleClickZoom: true },
			initialViewState: { ...this.view, minZoom: -4, maxZoom: MAX_ZOOM },
			onViewStateChange: ({ viewState, interactionState }) => {
				const raw = viewState as unknown as ViewState & { zoomX?: number; zoomY?: number };
				const i = interactionState ?? {};
				this.gesture = !!(i.isDragging || i.isPanning || i.isZooming || i.inTransition);
				// a touch or drag takes over from any flight, constraints included
				if (i.isDragging || i.isPanning || i.isZooming) this.flyingUntil = 0;
				if (i.isDragging) this.free = true;
				const vs = this.free || performance.now() < this.flyingUntil ? raw : this.constrain(raw);
				this.view = { target: vs.target, zoom: vs.zoom };
				if (this.debug) this.debug.view = { x: vs.target[0], y: vs.target[1], zoom: vs.zoom };
				const lv = this.labelView;
				const zoomed = Math.abs(vs.zoom - lv.zoom) > 0.005;
				const moved = Math.hypot(vs.target[0] - lv.target[0], vs.target[1] - lv.target[1]) * 2 ** vs.zoom > 40;
				this.events.onView?.(this.view);
				// What's revealed depends on zoom, labels on what's in view. During a
				// morph the frame loop redraws anyway.
				const copiesChanged = this.copies().join() !== this.copyKey;
				if (!this.morphing) {
					if (copiesChanged) this.fullDue = true; // a newly visible copy must be drawn now
					this.schedule(zoomed || (moved && !!this.scene?.labels), zoomed);
				}
				// Returning a state makes deck.gl use it instead; only do that when the
				// constraint changed something, in the same shape deck.gl gave us
				// (a differently shaped state reads as a new view and stops transitions).
				if (vs.zoom === raw.zoom && vs.target[0] === raw.target[0] && vs.target[1] === raw.target[1]) return viewState;
				const target = [...raw.target] as [number, number, number];
				target[0] = vs.target[0];
				target[1] = vs.target[1];
				const zoomed2 = raw.zoomX !== undefined ? { zoomX: vs.zoom, zoomY: vs.zoom } : {};
				return { ...viewState, target, zoom: vs.zoom, ...zoomed2 };
			},
			onInteractionStateChange: (i) => {
				this.gesture = !!(i.isDragging || i.isPanning || i.isZooming || i.inTransition);
				if (this.debug) {
					this.debug.interaction = { ...i };
					this.debug.free = this.free;
				}
				if (!this.gesture) this.settle();
			},
			// a forgiving tap target on touch screens
			pickingRadius: matchMedia('(pointer: coarse)').matches ? 14 : 3,
			getCursor: ({ isHovering, isDragging }) => (isDragging ? 'grabbing' : isHovering ? 'pointer' : 'grab'),
			onHover: (info: PickingInfo) => this.events.onHover?.(this.pickedIsland(info), info.x, info.y),
			onClick: (info: PickingInfo) => this.events.onClick?.(this.pickedIsland(info))
		});
		if (TouchDebug.enabled()) this.debug = new TouchDebug(this.deck);
	}

	/** After a drag or pinch, once fingers are up and any inertia has run out,
	 *  ease the view back inside its bounds. */
	private settle() {
		if (!this.free || this.touches || this.gesture) return;
		this.free = false;
		if (this.debug) this.debug.free = false;
		this.refit(Math.max(SETTLE_MS, this.pendingRefitMs));
	}

	private pickedIsland(info: PickingInfo): number | null {
		if (!info.picked || !this.scene || info.index < 0) return null;
		if (info.layer?.id.startsWith('marks@')) return this.revealedNow[info.index] ?? null;
		return null;
	}

	setScene(scene: Scene) {
		const prev = this.scene;
		this.scene = scene;
		this.version++;
		cancelAnimationFrame(this.morphRaf);
		const to = scene.layout;
		if (!scene.animate || !prev || this.shownPos.length !== to.positions.length) {
			this.morphing = false;
			this.shownPos = to.positions;
			this.shownRad = to.radius;
			this.render();
			return;
		}
		const fromPos = new Float32Array(this.shownPos);
		const fromRad = new Float32Array(this.shownRad);
		const pos = new Float32Array(fromPos.length);
		const rad = new Float32Array(fromRad.length);
		const start = performance.now();
		this.morphing = true;
		const step = () => {
			const t = Math.min(1, (performance.now() - start) / MORPH_MS);
			const e = easeCubicInOut(t);
			for (let k = 0; k < pos.length; k++) {
				const a = fromPos[k],
					b = to.positions[k];
				pos[k] = Number.isFinite(a) ? a + (b - a) * e : b;
			}
			for (let k = 0; k < rad.length; k++) rad[k] = fromRad[k] + (to.radius[k] - fromRad[k]) * e;
			this.shownPos = pos;
			this.shownRad = rad;
			if (t < 1) {
				this.render();
				this.morphRaf = requestAnimationFrame(step);
			} else {
				this.morphing = false;
				this.shownPos = to.positions;
				this.shownRad = to.radius;
				this.render();
			}
		};
		step();
	}

	/** Keep clear of UI along the top and bottom edges (px). */
	setInsets(top: number, bottom: number) {
		this.insets = { top, bottom };
	}

	/** Zoom level at which a layout fits the canvas between the insets, with a
	 *  margin. A wrapping layout fills the height exactly (its sides repeat), unless
	 *  the screen is so narrow that would hide most of the world: then the width. */
	fitZoom(l: Fittable) {
		const [x0, y0, x1, y1] = l.bounds;
		const { width, height } = this.size();
		const availH = height - this.insets.top - this.insets.bottom;
		const byW = width / (x1 - x0),
			byH = availH / (y1 - y0);
		if (l.wrap) return Math.log2(byH <= 1.25 * byW ? byH : byW);
		return Math.log2(Math.min((width - 2 * SIDE_MARGIN) / (x1 - x0), byH));
	}

	/** Target y that puts world y `y` mid-way between the insets at `zoom`. */
	private bandY(y: number, zoom: number) {
		const { height } = this.size();
		const { top, bottom } = this.insets;
		return y - (top + (height - top - bottom) / 2 - height / 2) / 2 ** zoom;
	}

	fit(l: Fittable, duration = 0) {
		const [x0, y0, x1, y1] = l.bounds;
		const zoom = this.fitZoom(l);
		this.flyTo((x0 + x1) / 2, this.bandY((y0 + y1) / 2, zoom), zoom, duration);
	}

	/**
	 * No zooming out past the fitted view, and no panning an edge of the layout
	 * in from under the insets (top and bottom), or more than SIDE_OVERSCROLL of
	 * the width in from the sides; along an axis where that leaves no room to
	 * pan, the layout stays centred. A
	 * wrapping layout repeats sideways, so only its top and bottom are guarded.
	 */
	private constrain(vs: ViewState): ViewState {
		const l = this.scene?.layout;
		if (!l) return vs;
		const zoom = Math.min(MAX_ZOOM, Math.max(vs.zoom, this.fitZoom(l)));
		const s = 2 ** zoom;
		const { width, height } = this.size();
		const { top, bottom } = this.insets;
		const [x0, y0, x1, y1] = l.bounds;
		const clamp = (v: number, lo: number, hi: number) => (lo > hi ? (lo + hi) / 2 : Math.min(hi, Math.max(lo, v)));
		const y = clamp(vs.target[1], y0 + (height / 2 - top) / s, y1 - (height / 2 - bottom) / s);
		const side = Math.max(SIDE_MARGIN, SIDE_OVERSCROLL * width);
		const x = l.wrap ? vs.target[0] : clamp(vs.target[0], x0 + (width / 2 - side) / s, x1 - (width / 2 - side) / s);
		return { target: [x, y, 0], zoom };
	}

	flyTo(x: number, y: number, zoom: number, duration = 1000) {
		const l = this.scene?.layout;
		// On a wrapping map, head for the copy of the spot nearest the view.
		if (l?.wrap) x += l.wrap * Math.round((this.view.target[0] - x) / l.wrap);
		const to = this.constrain({ target: [x, y, 0], zoom });
		this.flyingUntil = performance.now() + duration + 50;
		this.deck.setProps({
			initialViewState: {
				target: to.target,
				zoom: to.zoom,
				minZoom: l ? this.fitZoom(l) : -4,
				maxZoom: MAX_ZOOM,
				transitionDuration: duration,
				transitionInterpolator: new LinearInterpolator(['target', 'zoom']),
				transitionEasing: easeCubicInOut
			}
		});
		// An instant jump fires no view-state change, so record it and redraw here
		// (otherwise reveal and labels are computed for the old view).
		if (!duration) {
			this.view = to;
			this.events.onView?.(this.view);
			if (!this.morphing) this.render();
		}
	}

	/** Re-apply the view constraints, e.g. after the window or insets change.
	 *  Only when the view is actually out of bounds, and never mid-gesture:
	 *  setting the view resets deck.gl's controller (and with it any pinch). */
	refit(duration = 0) {
		if (this.gesture || this.touches || this.free) {
			this.pendingRefit = true;
			this.pendingRefitMs = Math.max(this.pendingRefitMs, duration);
			return;
		}
		this.pendingRefit = false;
		this.pendingRefitMs = 0;
		const v = this.view,
			c = this.constrain(v);
		const off = Math.abs(c.zoom - v.zoom) > 1e-6 || Math.hypot(c.target[0] - v.target[0], c.target[1] - v.target[1]) * 2 ** c.zoom > 0.5;
		if (off) this.flyTo(c.target[0], c.target[1], c.zoom, duration);
		else this.render();
	}

	/** Queue a redraw for the next frame; `full` asks for reveal and labels too. */
	private schedule(full: boolean, resize: boolean) {
		if (full) {
			if (!this.gesture || performance.now() - this.lastFull > FULL_EVERY_MS) this.fullDue = true;
			clearTimeout(this.idleTimer);
			// once things go quiet, catch up properly
			this.idleTimer = setTimeout(() => {
				this.gesture = false;
				if (this.free) this.settle();
				else if (this.pendingRefit) this.refit(this.pendingRefitMs);
				this.fullDue = true;
				this.kick();
			}, 140);
		}
		if (full || resize) this.kick();
	}

	private kick() {
		if (this.raf) return;
		this.raf = requestAnimationFrame(() => {
			this.raf = 0;
			if (this.morphing || !this.scene) return;
			if (this.fullDue) {
				this.fullDue = false;
				this.render();
			} else if (this.lastLayers.length) {
				// between full redraws: just resize the dots for the new zoom
				const f = this.radiusFactor(this.scene, this.view.zoom) / this.lastK;
				this.deck.setProps({
					layers: this.lastLayers.map((l) => (l.id.startsWith('marks@') || l.id.startsWith('selected@') ? l.clone({ radiusScale: f } as never) : l))
				});
			}
		});
	}

	/** Copy offsets (in multiples of the wrap width) that the view can see. */
	private copies(): number[] {
		const W = this.scene?.layout.wrap;
		if (!W) return [0];
		const half = this.size().width / 2 / 2 ** this.view.zoom + 60;
		const tx = this.view.target[0];
		const out: number[] = [];
		for (let k = Math.floor((tx - half) / W); k <= Math.floor((tx + half) / W); k++) out.push(k);
		return out;
	}

	size() {
		const c = this.deck.getCanvas();
		return { width: c?.clientWidth || window.innerWidth, height: c?.clientHeight || window.innerHeight };
	}

	destroy() {
		for (const t of TOUCH_EVENTS) window.removeEventListener(t, this.onTouch, { capture: true });
		this.debug?.destroy();
		cancelAnimationFrame(this.morphRaf);
		cancelAnimationFrame(this.raf);
		clearTimeout(this.idleTimer);
		this.deck.finalize();
	}

	/** Multiplier from layout radii to drawn (world-unit) radii at a zoom level. */
	private radiusFactor(s: Scene, zoom: number) {
		const z = s.sizing;
		return 2 ** ((z.growth - 1) * (zoom - z.fitZoom));
	}

	/** Which islands are revealed at the current zoom, in reveal order, with a
	 *  fade-in alpha for those near the threshold (by position j in that order). */
	private visible(s: Scene, scale: number, k: number): { order: Uint32Array; count: number; alpha: (j: number) => number } {
		const n = s.order.length;
		const r = s.reveal;
		const raw = r.base * 4 ** (this.view.zoom - r.fitZoom);
		const count = Math.max(0, Math.min(n, Math.round(raw)));
		const fade = Math.max(1, 0.35 * count);
		if (!r.declutter) return { order: s.order, count, alpha: (j) => clamp01(0.3 + (count - j) / fade) };
		return this.declutterMarks(s, count, scale, k, r.declutter, fade);
	}

	/**
	 * Walk the first `count` islands most-notable first and keep each one unless
	 * its on-screen circle would bury a kept neighbour: overlapping by more than
	 * `allow` of the smaller radius. Kept islands come first in the returned
	 * order, held-back ones after them (drawn as dust).
	 */
	private declutterMarks(s: Scene, count: number, scale: number, k: number, allow: number, fade: number) {
		const n = s.order.length;
		const pos = this.shownPos,
			rad = this.shownRad;
		const out = new Uint32Array(n);
		const fadeOf = new Float32Array(n);
		const cell = 24; // px
		const grid = new Map<number, number[]>();
		let kept = 0;
		let maxR = 0; // largest kept radius, so big neighbours are found too
		const heldIdx: number[] = [];
		for (let j = 0; j < count; j++) {
			const i = s.order[j];
			const x = pos[2 * i] * scale,
				y = pos[2 * i + 1] * scale,
				r = Math.max(rad[i] * k * scale, 1.8);
			const cx = Math.floor(x / cell),
				cy = Math.floor(y / cell);
			const reach = Math.ceil((r + maxR) / cell);
			let buried = false;
			for (let gx = cx - reach; gx <= cx + reach && !buried; gx++)
				for (let gy = cy - reach; gy <= cy + reach && !buried; gy++) {
					const list = grid.get(gx * 100_003 + gy);
					if (!list) continue;
					for (const o of list) {
						const ox = pos[2 * o] * scale,
							oy = pos[2 * o + 1] * scale,
							or = Math.max(rad[o] * k * scale, 1.8);
						const d = Math.hypot(x - ox, y - oy);
						// overlap depth beyond `allow` of the smaller circle's diameter buries it
						if (r + or - d > allow * 2 * Math.min(r, or)) {
							buried = true;
							break;
						}
					}
				}
			if (buried) {
				heldIdx.push(i);
				continue;
			}
			const key = cx * 100_003 + cy;
			const list = grid.get(key);
			if (list) list.push(i);
			else grid.set(key, [i]);
			maxR = Math.max(maxR, r);
			fadeOf[kept] = clamp01(0.3 + (count - j) / fade);
			out[kept++] = i;
		}
		let w = kept;
		for (const i of heldIdx) out[w++] = i;
		for (let j = count; j < n; j++) out[w++] = s.order[j];
		return { order: out, count: kept, alpha: (j: number) => fadeOf[j] };
	}

	/** A zoom level at which island i should be revealed (with a little margin). */
	zoomToReveal(i: number): number {
		const s = this.scene;
		if (!s) return this.view.zoom;
		const r = s.reveal;
		return r.fitZoom + 0.5 * Math.log2((s.rank[i] + 1) / r.base) + 0.3;
	}

	/** Pack positions/radii/colours of a subset of islands into binary attributes. */
	private pack(idx: ArrayLike<number>, k: number, color: (i: number, j: number) => [number, number, number, number]) {
		const n = idx.length;
		const position = new Float32Array(n * 2);
		const radius = new Float32Array(n);
		const fill = new Uint8Array(n * 4);
		for (let j = 0; j < n; j++) {
			const i = idx[j];
			position[2 * j] = this.shownPos[2 * i];
			position[2 * j + 1] = this.shownPos[2 * i + 1];
			radius[j] = this.shownRad[i] * k;
			fill.set(color(i, j), 4 * j);
		}
		return { position, radius, fill };
	}

	private render() {
		const s = this.scene;
		if (!s) return;
		const { layout, theme: t } = s;
		const final = layout.positions;
		const settled = !this.morphing;
		const basin = t.basins.map((h) => rgb(h));
		const scale = 2 ** this.view.zoom;
		const k = this.radiusFactor(s, this.view.zoom);

		const vis = this.visible(s, scale, k);
		let revealed: Uint32Array = vis.order.subarray(0, vis.count);
		let dustIdx: Uint32Array = vis.order.subarray(vis.count);
		if (s.selected !== null && !revealed.includes(s.selected)) {
			// the selected island is always a mark
			const sel = s.selected;
			revealed = Uint32Array.from([...revealed, sel]);
			dustIdx = dustIdx.filter((i) => i !== sel);
		}
		this.revealedNow = revealed;
		if (this.shownMask.length !== s.ds.n) this.shownMask = new Uint8Array(s.ds.n);
		this.shownMask.fill(0);
		for (const i of revealed) this.shownMask[i] = 1;
		if (vis.count !== this.lastCount) {
			this.lastCount = vis.count;
			this.events.onReveal?.(vis.count);
		}
		const marks = this.pack(revealed, k, (i, j) => [
			...basin[s.ds.cols.basin[i]],
			Math.round(235 * (j < vis.count ? vis.alpha(j) : 1))
		]);
		const dust = this.pack(dustIdx, k, () => [0, 0, 0, 0]);

		const layers: Layer[] = [
			new SolidPolygonLayer<Ring>({
				id: 'frame',
				data: layout.background.frame,
				getPolygon: (d) => d,
				getFillColor: rgb(t.ocean),
				updateTriggers: { getFillColor: t.id }
			}),
			layout.background.coast
				? new SolidPolygonLayer<Ring>({
						id: 'land',
						data: layout.background.land,
						getPolygon: (d) => d,
						getFillColor: rgb(t.land),
						updateTriggers: { getFillColor: t.id }
					})
				: new PolygonLayer<Ring>({
						id: 'land',
						data: layout.background.land,
						getPolygon: (d) => d,
						getFillColor: rgb(t.land),
						getLineColor: rgba(t.landEdge, 0.8),
						lineWidthUnits: 'pixels',
						getLineWidth: 0.8,
						updateTriggers: { getFillColor: t.id, getLineColor: t.id }
					}),
			new PathLayer<Ring>({
				id: 'coast',
				data: layout.background.coast ?? [],
				getPath: (d) => d,
				getColor: rgba(t.landEdge, 0.8),
				widthUnits: 'pixels',
				getWidth: 0.8,
				updateTriggers: { getColor: t.id }
			}),
			new ScatterplotLayer({
				id: 'dust',
				data: { length: dustIdx.length, attributes: { getPosition: { value: dust.position, size: 2 } } },
				radiusUnits: 'pixels',
				getRadius: 1,
				getFillColor: rgba(t.dust, t.dustAlpha),
				updateTriggers: { getFillColor: t.id }
			}),
			new ScatterplotLayer({
				id: 'marks',
				data: {
					length: revealed.length,
					attributes: {
						getPosition: { value: marks.position, size: 2 },
						getRadius: { value: marks.radius, size: 1 },
						getFillColor: { value: marks.fill, size: 4, normalized: true }
					}
				},
				radiusUnits: 'common',
				radiusMinPixels: 1.8,
				stroked: true,
				lineWidthUnits: 'pixels',
				getLineWidth: 0.7,
				getLineColor: rgba(t.markEdge, 0.55),
				pickable: true,
				autoHighlight: true,
				highlightColor: [255, 255, 255, 90],
				updateTriggers: { getLineColor: t.id }
			})
		];

		if (s.selected !== null) {
			const sel = s.selected;
			layers.push(
				new ScatterplotLayer({
					id: 'selected',
					data: {
						length: 1,
						attributes: {
							getPosition: { value: new Float32Array([this.shownPos[2 * sel], this.shownPos[2 * sel + 1]]), size: 2 },
							getRadius: { value: new Float32Array([this.shownRad[sel] * k * 1.6]), size: 1 }
						}
					},
					radiusUnits: 'common',
					radiusMinPixels: 9,
					filled: false,
					stroked: true,
					lineWidthUnits: 'pixels',
					getLineWidth: 2.5,
					getLineColor: rgba(t.accent, 1),
					updateTriggers: { getLineColor: t.id }
				})
			);
		}

		if (s.labels && settled) {
			const named = this.declutterLabels(s, scale, k);
			this.labelView = this.view;
			const rad = layout.radius;
			layers.push(
				new TextLayer<number>({
					id: 'labels',
					data: named,
					getPosition: (i) => [final[2 * i], final[2 * i + 1]],
					getText: (i) => s.ds.cols.name[i]!,
					getSize: 12,
					sizeUnits: 'pixels',
					getColor: rgb(t.ink),
					fontFamily: t.labelFont,
					fontWeight: 600,
					characterSet: 'auto',
					getTextAnchor: 'middle',
					getAlignmentBaseline: 'top',
					getPixelOffset: (i) => [0, Math.max(rad[i] * k * scale, 1.8) + 3],
					fontSettings: { sdf: true, fontSize: 64, buffer: 8, radius: 16 },
					outlineWidth: 2,
					outlineColor: rgba(t.ocean, 0.9),
					updateTriggers: {
						getPosition: [this.version, named.length],
						getText: [this.version, named.length],
						getPixelOffset: [this.version, Math.round(this.view.zoom * 20)],
						getColor: t.id,
						outlineColor: t.id
					}
				})
			);
		}

		// A wrapping layout is drawn once per copy the view can see.
		const W = layout.wrap ?? 0;
		const ks = this.copies();
		this.copyKey = ks.join();
		this.lastLayers = ks.flatMap((c) => layers.map((l) => l.clone({ id: `${l.id}@${c}`, modelMatrix: c ? shiftX(c * W) : null })));
		this.lastK = k;
		this.lastFull = performance.now();
		this.deck.setProps({ layers: this.lastLayers });
	}

	/**
	 * Pick labels greedily, most notable first, skipping any whose box would
	 * overlap one already placed. Only revealed islands inside the viewport count.
	 */
	private declutterLabels(s: Scene, scale: number, k: number): number[] {
		const { width, height } = this.size();
		const [tx, ty] = this.view.target;
		const W = s.layout.wrap ?? 0;
		const pos = s.layout.positions,
			rad = s.layout.radius;
		const cell = 64;
		const grid = new Map<number, [number, number, number, number][]>();
		const out: number[] = [];
		const consider = s.selected !== null ? [s.selected, ...s.order] : s.order;
		for (const i of consider) {
			const name = s.ds.cols.name[i];
			if (!name || !this.shownMask[i] || (i === s.selected && out.length)) continue;
			let dx = pos[2 * i] - tx;
			if (W) dx -= W * Math.round(dx / W); // the copy nearest the view
			const x = dx * scale + width / 2;
			const y = (pos[2 * i + 1] - ty) * scale + height / 2;
			if (x < -100 || y < -40 || x > width + 100 || y > height + 40) continue;
			const w = name.length * 6.6 + 6;
			const top = y + Math.max(rad[i] * k * scale, 1.8) + 2;
			const box: [number, number, number, number] = [x - w / 2, top, x + w / 2, top + 16];
			const cx0 = Math.floor(box[0] / cell),
				cx1 = Math.floor(box[2] / cell),
				cy0 = Math.floor(box[1] / cell),
				cy1 = Math.floor(box[3] / cell);
			let hit = false;
			for (let cx = cx0; cx <= cx1 && !hit; cx++)
				for (let cy = cy0; cy <= cy1 && !hit; cy++)
					for (const o of grid.get(cx * 4096 + cy) ?? [])
						if (box[0] < o[2] && box[2] > o[0] && box[1] < o[3] && box[3] > o[1]) {
							hit = true;
							break;
						}
			if (hit) continue;
			for (let cx = cx0; cx <= cx1; cx++)
				for (let cy = cy0; cy <= cy1; cy++) {
					const key = cx * 4096 + cy;
					if (!grid.has(key)) grid.set(key, []);
					grid.get(key)!.push(box);
				}
			out.push(i);
			if (out.length >= MAX_LABELS) break;
		}
		return out;
	}
}
