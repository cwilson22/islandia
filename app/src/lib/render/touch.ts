import { OrthographicController, type Deck, type OrthographicView } from '@deck.gl/core';

type GestureEvent = Parameters<OrthographicController['handleEvent']>[0];

/**
 * deck.gl's orthographic controller with two touch fixes:
 * - No zoom inertia after a pinch. With it, a pinch released mid-motion keeps
 *   zooming for the inertia time and deck.gl ignores new pans meanwhile, so
 *   carrying on with one finger half zooms and half pans. One-finger pans keep
 *   their inertia.
 * - A cancelled pinch (e.g. the browser cancelling a pointer) ends the pinch.
 *   deck.gl only listens for `pinchend`, so otherwise it stays mid-pinch.
 */
export class MapController extends OrthographicController {
	setProps(props: Parameters<OrthographicController['setProps']>[0]) {
		super.setProps(props);
		this.toggleEvents(['pinchcancel'], true);
	}

	handleEvent(event: GestureEvent) {
		if (event.type === 'pinchcancel') (event as { type: string }).type = 'pinchend';
		return super.handleEvent(event);
	}

	protected _onPinchEnd(event: Parameters<OrthographicController['_onPinchEnd']>[0]) {
		const inertia = this.inertia;
		this.inertia = 0;
		try {
			return super._onPinchEnd(event);
		} finally {
			this.inertia = inertia;
		}
	}
}

/** The pointers deck.gl's gesture recognizer believes are down (mjolnir.js internals). */
export function gesturePointers(deck: Deck<OrthographicView>): PointerEvent[] {
	const em = (deck as unknown as { eventManager?: { manager?: { input?: { store?: PointerEvent[] } } } }).eventManager;
	return em?.manager?.input?.store ?? [];
}

/**
 * Lift any touch pointer deck.gl still tracks but that is no longer on the
 * screen. If a browser drops a `pointerup`, the gesture recognizer keeps the
 * finger forever and treats a one-finger drag as a pinch against it. Touch
 * events list every finger currently down, so they are the reference: each
 * finger claims its nearest tracked pointer and the leftovers are lifted with a
 * synthetic `pointerup` (which the recognizer listens for on the window).
 * Returns how many were lifted.
 */
export function liftGhostPointers(deck: Deck<OrthographicView>, touches: TouchList): number {
	const tracked = gesturePointers(deck).filter((p) => p.pointerType === 'touch');
	if (tracked.length <= touches.length) return 0;
	const free = new Set(tracked);
	for (const t of Array.from(touches)) {
		let best: PointerEvent | null = null,
			bestD = Infinity;
		for (const p of free) {
			const d = Math.hypot(p.clientX - t.clientX, p.clientY - t.clientY);
			if (d < bestD) (best = p), (bestD = d);
		}
		if (best) free.delete(best);
	}
	for (const g of free) {
		window.dispatchEvent(
			new PointerEvent('pointerup', {
				pointerId: g.pointerId,
				pointerType: 'touch',
				isPrimary: g.isPrimary,
				clientX: g.clientX,
				clientY: g.clientY,
				bubbles: true
			})
		);
	}
	return free.size;
}

/**
 * On-screen touch diagnostics, shown when the page URL has `?debug`: fingers
 * on the screen vs pointers deck.gl tracks, recent gesture events, the
 * controller's interaction state and the view.
 */
export class TouchDebug {
	private el: HTMLPreElement;
	private log: string[] = [];
	private timer: ReturnType<typeof setInterval>;
	fingers = 0;
	ghosts = 0;
	interaction: Record<string, unknown> = {};
	view = { x: 0, y: 0, zoom: 0 };
	free = false;

	static enabled() {
		return new URLSearchParams(location.search).has('debug');
	}

	constructor(private deck: Deck<OrthographicView>) {
		const el = (this.el = document.createElement('pre'));
		Object.assign(el.style, {
			position: 'fixed',
			left: '8px',
			bottom: '32px',
			zIndex: '9999',
			margin: '0',
			padding: '6px 8px',
			font: '11px/1.35 ui-monospace, Menlo, monospace',
			color: '#fff',
			background: 'rgba(0,0,0,0.72)',
			borderRadius: '6px',
			pointerEvents: 'none',
			whiteSpace: 'pre'
		});
		document.body.appendChild(el);
		this.timer = setInterval(() => this.paint(), 100);
		for (const t of ['pointerdown', 'pointerup', 'pointercancel'] as const) window.addEventListener(t, this.onPointer, { capture: true });
	}

	private onPointer = (e: PointerEvent) => {
		if (e.pointerType === 'touch') this.event(`${e.type.slice(7)} #${e.pointerId}${e.isTrusted ? '' : ' (synthetic)'}`);
	};

	/** deck.gl creates its event manager once the canvas is ready, so listen lazily. */
	private attached = false;
	private attach() {
		const em = (this.deck as unknown as { eventManager?: { on(e: string, h: (ev: { type: string; pointers?: unknown[] }) => void): void } }).eventManager;
		if (this.attached || !em) return;
		this.attached = true;
		for (const t of ['panstart', 'panend', 'pancancel', 'pinchstart', 'pinchend', 'pinchcancel'])
			em.on(t, (ev) => this.event(`${t} (${ev.pointers?.length ?? '?'} ptr)`));
	}

	event(name: string) {
		const t = (performance.now() / 1000).toFixed(2);
		this.log.unshift(`${t} ${name}`);
		this.log.length = Math.min(this.log.length, 8);
	}

	private paint() {
		this.attach();
		const ptrs = gesturePointers(this.deck);
		const i = this.interaction;
		const flags = ['isDragging', 'isPanning', 'isZooming', 'inTransition'].filter((k) => i[k]).map((k) => k.replace(/^is|^in/, '').toLowerCase());
		this.el.textContent = [
			`fingers ${this.fingers}  deck pointers ${ptrs.length} [${ptrs.map((p) => p.pointerId).join(',')}]`,
			`ghosts lifted ${this.ghosts}  free ${this.free}`,
			`state ${flags.join(' ') || 'idle'}`,
			`zoom ${this.view.zoom.toFixed(2)}  x ${this.view.x.toFixed(0)} y ${this.view.y.toFixed(0)}`,
			'—',
			...this.log
		].join('\n');
	}

	destroy() {
		clearInterval(this.timer);
		for (const t of ['pointerdown', 'pointerup', 'pointercancel'] as const) window.removeEventListener(t, this.onPointer, { capture: true });
		this.el.remove();
	}
}
