<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { FLAG, displayName, loadDataset, loadDetails, type Dataset } from '../lib/data';
	import { DEFAULT_WEIGHTS, ranking, scores } from '../lib/notability';
	import { LENSES, baseRadius, computeLayout, type LensId, type LensLayout, type SizeBy } from '../lib/lenses/index';
	import { MORPH_MS, Renderer, type Reveal, type Sizing } from '../lib/render/renderer';
	import { THEMES, cssVars } from '../lib/themes';
	import About from '../lib/components/About.svelte';
	import IslandCard from '../lib/components/IslandCard.svelte';
	import Search from '../lib/components/Search.svelte';

	let el: HTMLDivElement;
	let renderer: Renderer | null = null;
	let ds = $state<Dataset | null>(null);
	let status = $state('Loading islands…');

	// --- fixed tuning ---
	/** circles grow this fast relative to the map as you zoom (0 = constant pixel size) */
	const GROWTH = 0.3;
	/** a circle may overlap a more notable neighbour by this share before it waits for more zoom */
	const DECLUTTER = 0.5;
	/** islands revealed at the world view; ×4 per zoom level after that */
	const REVEALED = 1500;
	/** on-screen area (px²) of the world map that REVEALED is tuned for: a desktop window */
	const REF_MAP_PX = 1300 * 650;
	/** population mode: the most populous island's base radius (Greenland by area ≈ 4.8) */
	const POP_MAX = 18;

	// --- controls ---
	let lens = $state<LensId>('map');
	let sizeBy = $state<SizeBy>('area');
	let showAbout = $state(false);
	/** narrow screens: the collapsed header menu and the colour key */
	let menuOpen = $state(false);
	/** the intro below the title: shown on hover, or toggled by a tap/click */
	let introOpen = $state(false);
	let keyOpen = $state(false);
	let trulyRandom = $state(false);

	let selected = $state<number | null>(null);
	let hover = $state<{ i: number; x: number; y: number } | null>(null);

	const theme = THEMES.postcard;
	const score = $derived(ds ? scores(ds, DEFAULT_WEIGHTS) : new Float32Array());
	const rankInfo = $derived(ranking(score));
	const radius = $derived(ds ? baseRadius(ds, sizeBy, POP_MAX) : new Float32Array());

	// Only what actually shapes the layout; everything else is a redraw.
	type Params = Record<string, unknown>;
	const layoutParams = (): Params => ({ lens, sizeBy });
	let layout: LensLayout | null = null;
	let shown: Params | null = null;
	let computing = 0;

	onMount(async () => {
		renderer = new Renderer(el, {
			onHover: (i, x, y) => (hover = i === null ? null : { i, x, y }),
			onClick: (i) => (selected = i)
		});
		measureInsets();
		// Safari ignores user-scalable=no; its own gesture events still zoom the page.
		const block = (e: Event) => e.preventDefault();
		for (const t of ['gesturestart', 'gesturechange', 'gestureend']) document.addEventListener(t, block, { passive: false });
		if (import.meta.env.DEV) Object.assign(window, { __renderer: renderer }); // for automated tests
		ds = await loadDataset();
		status = '';
	});
	onDestroy(() => renderer?.destroy());

	/** Keep the map's top and bottom clear of the navbar and the credit line. */
	let header: HTMLElement;
	function measureInsets() {
		if (!renderer || !header) return;
		renderer.setInsets(header.getBoundingClientRect().bottom + 12, 25);
	}
	// Phones fire resize whenever the browser's toolbar shows or hides, often
	// mid-gesture, so only redo what the new size actually changes.
	let lastFit = NaN;
	function onResize() {
		measureInsets();
		if (!renderer || !layout) return;
		const fit = renderer.fitZoom(layout);
		if (Math.abs(fit - lastFit) > 0.01) draw(false); // sizes and reveal are relative to the fitted view
		renderer.refit();
	}

	/** Tapping anywhere outside the open menu closes it. */
	function closeMenuOutside(e: PointerEvent) {
		const t = e.target as Element;
		if (menuOpen && !t.closest?.('.menu, .burger')) menuOpen = false;
		if (introOpen && !t.closest?.('.brand')) introOpen = false;
	}

	// Recompute the layout whenever anything that shapes it changes.
	$effect(() => {
		if (!ds || !renderer) return;
		const input = {
			ds,
			order: rankInfo.order,
			baseRadius: radius,
			sizeBy
		};
		const params = layoutParams();
		if (shown && JSON.stringify(shown) === JSON.stringify(params)) return;
		const prevParams = shown;
		const lensChanged = !!prevParams && prevParams.lens !== lens;
		const animate = !!prevParams;
		const job = ++computing;
		status = 'Laying out…';
		const prev = layout;
		const prevView = renderer.view;
		computeLayout(lens, input).then((next) => {
			if (job !== computing || !renderer) return;
			const first = !prev;
			const focus = prev && lensChanged ? focusIsland(prev, prevView) : null;
			layout = next;
			shown = params;
			status = '';
			draw(animate);
			if (first) renderer.fit(next);
			else if (lensChanged) {
				if (focus !== null) {
					renderer.flyTo(next.positions[2 * focus], next.positions[2 * focus + 1], prevView.zoom, MORPH_MS);
				} else renderer.fit(next, MORPH_MS);
			}
		});
	});

	// Redraw on purely visual changes.
	$effect(() => {
		void [selected, rankInfo];
		if (layout) draw(false);
	});

	/** When zoomed in, keep the island nearest the centre of the view in view
	 *  across a lens switch. */
	function focusIsland(prev: LensLayout, view: { target: [number, number, number]; zoom: number }) {
		if (!renderer || view.zoom < renderer.fitZoom(prev) + 0.6) return null;
		if (selected !== null) return selected;
		let [cx, cy] = view.target;
		if (prev.wrap) cx -= prev.wrap * Math.floor(cx / prev.wrap); // back to the base copy
		let best = -1,
			bestD = Infinity;
		for (const i of renderer.revealedNow) {
			const d = (prev.positions[2 * i] - cx) ** 2 + (prev.positions[2 * i + 1] - cy) ** 2;
			if (d < bestD) {
				bestD = d;
				best = i;
			}
		}
		return best >= 0 ? best : null;
	}

	function draw(animate: boolean) {
		if (!renderer || !layout || !ds) return;
		// Islands appear by notability as you zoom, holding back circles that would
		// bury a more notable neighbour. Circles grow more slowly than the map, so
		// dense areas thin out as you zoom in.
		const fitZoom = renderer.fitZoom(layout);
		lastFit = fitZoom;
		// REVEALED is tuned for a desktop-sized map; a phone shows proportionally fewer.
		const [x0, y0, x1, y1] = layout.bounds;
		const mapPx = (x1 - x0) * (y1 - y0) * 4 ** fitZoom;
		const base = Math.max(150, REVEALED * Math.min(1, mapPx / REF_MAP_PX));
		const reveal: Reveal = { kind: 'rank', base, fitZoom, declutter: DECLUTTER };
		const sizing: Sizing = { kind: 'screen', fitZoom, growth: GROWTH };
		renderer.setScene({
			ds,
			layout,
			theme,
			order: rankInfo.order,
			rank: rankInfo.rank,
			reveal,
			sizing,
			labels: true,
			selected,
			animate
		});
	}

	/** Weighted toward islands we know something about – unless truly random. */
	function surprise() {
		if (!ds || !layout || !renderer) return;
		let i: number;
		if (trulyRandom) i = Math.floor(Math.random() * ds.n);
		else {
			const w = Array.from(score, (s, j) => (ds!.cols.flags[j] & FLAG.wikipedia ? s ** 4 : 0));
			let total = w.reduce((a, b) => a + b, 0);
			let r = Math.random() * total;
			i = 0;
			while ((r -= w[i]) > 0) i++;
		}
		goTo(i);
	}

	/** Select an island and fly to it, close enough to see its neighbourhood. */
	function goTo(i: number) {
		if (!layout || !renderer) return;
		selected = i;
		const x = layout.positions[2 * i],
			y = layout.positions[2 * i + 1];
		const zoom = Math.min(Math.max(renderer.fitZoom(layout) + 2.5, renderer.zoomToReveal(i)), 12);
		// On phones the card is a sheet over the bottom half: centre the island in the top half.
		const sheet = matchMedia('(max-width: 640px)').matches ? (innerHeight * 0.25) / 2 ** zoom : 0;
		renderer.flyTo(x, y + sheet, zoom, 1600);
		menuOpen = false;
	}

	const fmt = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: n < 10 ? 1 : 0 });
	const basinCounts = $derived.by(() => {
		if (!ds) return [];
		const c = new Array(ds.meta.basins.length).fill(0);
		for (const b of ds.cols.basin) c[b]++;
		return c;
	});
</script>

<svelte:head><title>Islandia</title></svelte:head>
<svelte:window onresize={onResize} onpointerdown={closeMenuOutside} />

<div class="app" style={cssVars(theme)}>
	<div class="canvas" bind:this={el}></div>

	<header class="panel top" bind:this={header}>
		<!-- with a mouse, hover shows the intro, so leaving closes one opened by a click too -->
		<div class={{ brand: true, open: introOpen }} role="presentation" onmouseleave={() => (introOpen = false)}>
			<h1><button class="title" aria-expanded={introOpen} aria-controls="intro" onclick={() => (introOpen = !introOpen)} onblur={() => (introOpen = false)}>Islandia</button></h1>
			<div class="panel intro" id="intro">
				<p class="lede">This app maps all 22,468 islands on Earth.</p>
				<p>All islands larger than a square kilometer, that is. The exact number of islands on the planet in total is not well known, but estimated to be over 2 million.</p>
			</div>
		</div>
		{#if ds}<Search {ds} notability={score} onpick={goTo} />{/if}
		<button class="surprise icon" aria-label="Surprise me" title="Surprise me" onclick={surprise}>Surprise me!</button>
		<button class="burger" aria-label="Menu" aria-expanded={menuOpen} onclick={() => (menuOpen = !menuOpen)}>{menuOpen ? '✕' : '☰'}</button>
		<div class={{ menu: true, open: menuOpen }}>
			<div class="opt labelled">
				<span class="opt-label">Projection</span>
				<div class="seg small" role="group" aria-label="Projection">
					{#each LENSES as l}
						<button class={{ on: lens === l.id }} title={l.blurb} onclick={() => (lens = l.id)}>{l.label}</button>
					{/each}
				</div>
			</div>
			<div class="opt labelled">
				<span class="opt-label">Dot size</span>
				<div class="seg small" role="group" aria-label="Dot size by">
					<button class={{ on: sizeBy === 'area' }} title="Dot size shows island area" onclick={() => (sizeBy = 'area')}>Area</button>
					<button class={{ on: sizeBy === 'pop' }} title="Dot size shows population (only about 1,450 islands have a figure; the rest are the smallest dots)" onclick={() => (sizeBy = 'pop')}>Population</button>
				</div>
			</div>
			<button class="surprise wide" onclick={surprise}>Surprise me!</button>
			<div class="opt">
				<span class="opt-label">Surprise me</span>
				<label class="check"><input type="checkbox" bind:checked={trulyRandom} /> truly random</label>
			</div>
			{#if status}<span class="status">{status}</span>{/if}
			<div class="opt">
				<span class="opt-label">Sources</span>
				<button class="about" onclick={() => ((showAbout = true), (menuOpen = false))}>About the data</button>
			</div>
		</div>
	</header>

	{#if ds}
		<div class={{ panel: true, legend: true, open: keyOpen, hidden: selected !== null }}>
			<button class="key-toggle" aria-expanded={keyOpen} onclick={() => (keyOpen = !keyOpen)}>
				<span class="dots">{#each theme.basins.slice(0, 8) as c}<i style="background:{c}"></i>{/each}</span>
				Oceans {keyOpen ? '▾' : '▸'}
			</button>
			<ul aria-label="Colour key: ocean">
				{#each ds.meta.basins as b, i}
					<li><i style="background:{theme.basins[i]}"></i>{b.label}<em>{fmt(basinCounts[i])}</em></li>
				{/each}
				{#if sizeBy === 'pop'}<li class="foot">Dot size: population. Islands with no figure are the smallest dots.</li>{/if}
			</ul>
		</div>
	{/if}

	{#if hover && ds}
		<div class="tip" style="left:{hover.x + 14}px; top:{hover.y + 14}px">
			<b>{displayName(ds, hover.i)}</b>
			{#if ds.cols.local[hover.i]}<i>{ds.cols.local[hover.i]}</i>{/if}
			<span>{fmt(ds.cols.area[hover.i])} km² · {ds.meta.sovereigns[ds.cols.sov[hover.i]].name}</span>
			{#if sizeBy === 'pop'}<span>{ds.cols.pop[hover.i] ? `${fmt(ds.cols.pop[hover.i]!)} people` : 'no population data'}</span>{/if}
			<span>{ds.meta.basins[ds.cols.basin[hover.i]].label}</span>
		</div>
	{/if}

	{#if showAbout}<About built={ds?.meta.built} onclose={() => (showAbout = false)} />{/if}

	<p class="credit">
		<span class="full">Data: USGS/Esri/UNEP-WCMC Global Islands · Marine Regions · GeoNames · Wikidata · Wikipedia ·</span>
		<span class="short">Data ©</span>
		<button class="link" onclick={() => (showAbout = true)}>sources &amp; licences</button>
	</p>

	{#if selected !== null && ds}
		{#key selected}
			<IslandCard {ds} i={selected} onclose={() => (selected = null)} {loadDetails} />
		{/key}
	{/if}
</div>

<style>
	/* The whole page is the map: the browser must never pan or zoom the page
	   itself (a pinch with one finger on the navbar or card would otherwise zoom
	   the page and leave the map's gesture handling confused). Scrollable panels
	   opt back in to vertical scrolling. */
	:global(html),
	:global(body) {
		touch-action: none;
		overscroll-behavior: none;
	}
	:global(body) {
		margin: 0;
		overflow: hidden;
	}
	.app {
		position: fixed;
		inset: 0;
		background: var(--page);
		color: var(--ink);
		font-family: var(--font);
		transition: background 0.4s;
	}
	.canvas {
		position: absolute;
		inset: 0;
	}
	.panel {
		position: absolute;
		background: var(--panel);
		border: 1px solid var(--panel-edge);
		border-radius: 14px;
		backdrop-filter: blur(6px);
		box-shadow: 0 6px 24px rgb(0 0 0 / 0.08);
	}
	.top {
		z-index: 5;
		top: 12px;
		left: 12px;
		right: 12px;
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 10px;
		padding: 8px 12px;
	}
	h1 {
		margin: 0 8px 0 0;
		font-size: 20px;
		letter-spacing: 0.01em;
	}
	.title {
		font: inherit;
		color: inherit;
		background: none;
		border: 0;
		padding: 0;
		cursor: default;
		border-radius: 6px;
		transition:
			color 0.2s,
			text-shadow 0.2s;
	}
	.brand:hover .title,
	.brand.open .title,
	.title:focus-visible {
		color: var(--accent);
		text-shadow:
			0 0 8px rgb(244 114 48 / 0.55),
			0 0 18px rgb(244 114 48 / 0.35);
	}
	/* The intro drops below the navbar (positioned against the header). */
	.intro {
		position: absolute;
		top: calc(100% + 8px);
		left: 0;
		width: min(440px, calc(100vw - 24px));
		box-sizing: border-box;
		padding: 14px 16px;
		font-size: 14px;
		line-height: 1.5;
		opacity: 0;
		visibility: hidden;
		transform: translateY(-6px);
		transition:
			opacity 0.2s,
			transform 0.2s,
			visibility 0.2s;
		pointer-events: none;
	}
	.intro p {
		margin: 0;
	}
	.intro p + p {
		margin-top: 8px;
		color: var(--ink-soft);
	}
	.intro .lede {
		font-weight: 600;
	}
	@media (hover: hover) {
		.brand:hover .intro {
			opacity: 1;
			visibility: visible;
			transform: none;
		}
	}
	.brand.open .intro,
	.brand:has(.title:focus-visible) .intro {
		opacity: 1;
		visibility: visible;
		transform: none;
	}
	.seg {
		display: inline-flex;
		border: 1px solid var(--panel-edge);
		border-radius: 999px;
		overflow: hidden;
	}
	.seg button {
		border: 0;
		background: transparent;
		color: var(--ink);
		font: inherit;
		font-size: 14px;
		padding: 6px 12px;
		cursor: pointer;
	}
	.seg.small button {
		font-size: 12px;
		padding: 5px 10px;
	}
	.seg button.on {
		background: var(--accent);
		color: #fff;
	}
	.surprise {
		font: inherit;
		font-weight: 700;
		border: 0;
		border-radius: 999px;
		padding: 7px 14px;
		background: var(--accent);
		color: #fff;
		cursor: pointer;
	}
	.check {
		font-size: 13px;
		display: inline-flex;
		gap: 5px;
		align-items: center;
	}
	.about {
		margin-left: auto;
		font: inherit;
		font-size: 13px;
		border: 1px solid var(--panel-edge);
		background: none;
		color: var(--ink);
		border-radius: 999px;
		padding: 6px 12px;
		cursor: pointer;
	}
	.credit {
		position: absolute;
		left: 12px;
		bottom: 8px;
		margin: 0;
		font-size: 11px;
		color: var(--ink-soft);
		background: var(--panel);
		padding: 3px 8px;
		border-radius: 8px;
	}
	.credit .link {
		font-size: 11px;
	}
	.status {
		font-size: 13px;
		color: var(--ink-soft);
		font-style: italic;
	}
	.link {
		border: 0;
		background: none;
		color: var(--accent);
		cursor: pointer;
		padding: 0;
		font: inherit;
	}
	.legend ul {
		list-style: none;
		margin: 0;
		padding: 0;
		display: grid;
		gap: 4px;
	}
	.key-toggle {
		display: none;
		align-items: center;
		gap: 6px;
		border: 0;
		background: none;
		font: inherit;
		font-size: 12px;
		font-weight: 600;
		color: var(--ink);
		padding: 0;
		cursor: pointer;
	}
	.key-toggle .dots {
		display: inline-flex;
		gap: 2px;
	}
	.key-toggle .dots i {
		width: 7px;
		height: 7px;
	}
	.legend {
		left: 12px;
		bottom: 34px;
		margin: 0;
		padding: 10px 12px;
		display: grid;
		gap: 4px;
		font-size: 12px;
		width: 250px;
		box-sizing: border-box;
	}
	.legend .foot {
		display: block;
		margin-top: 4px;
		color: var(--ink-soft);
		font-size: 11px;
	}
	.legend li {
		display: grid;
		grid-template-columns: 12px 1fr auto;
		gap: 8px;
		align-items: center;
	}
	.legend i {
		width: 12px;
		height: 12px;
		border-radius: 50%;
	}
	.legend em {
		font-style: normal;
		color: var(--ink-soft);
		font-variant-numeric: tabular-nums;
	}
	/* --- narrow screens ------------------------------------------------- */
	.surprise.icon,
	.burger,
	.credit .short {
		display: none;
	}
	.menu,
	.opt {
		display: contents;
	}
	.opt-label {
		display: none;
	}
	/* in the full navbar, the two toggles carry a small label */
	.opt.labelled {
		display: inline-flex;
		align-items: center;
		gap: 6px;
	}
	.opt.labelled .opt-label {
		display: inline;
		font-size: 12px;
		color: var(--ink-soft);
		white-space: nowrap;
	}
	.burger {
		border: 1px solid var(--panel-edge);
		background: none;
		color: var(--ink);
		border-radius: 999px;
		width: 36px;
		height: 34px;
		font-size: 16px;
		cursor: pointer;
		flex: none;
	}
	.surprise.icon {
		padding: 6px 10px;
		flex: none;
	}
	@media (max-width: 1100px) {
		.top {
			flex-wrap: nowrap;
			border-radius: 999px;
		}
		.surprise.wide {
			display: none;
		}
		.burger,
		.surprise.icon {
			display: inline-block;
		}
		.burger {
			margin-left: auto;
		}
		.menu {
			display: none;
			position: absolute;
			top: calc(100% + 8px);
			right: 0;
			width: min(300px, calc(100vw - 24px));
			box-sizing: border-box;
			flex-direction: column;
			align-items: flex-start;
			gap: 12px;
			padding: 14px;
			background: var(--panel);
			border: 1px solid var(--panel-edge);
			border-radius: 14px;
			box-shadow: 0 8px 24px rgb(0 0 0 / 0.12);
		}
		.menu.open {
			display: flex;
		}
		.menu .about {
			margin-left: 0;
		}
		.menu .opt {
			display: grid;
			grid-template-columns: 92px 1fr;
			align-items: center;
			gap: 10px;
			width: 100%;
		}
		.menu .opt > :last-child {
			justify-self: start;
		}
		.opt-label {
			display: inline !important;
			font-size: 12px;
			color: var(--ink-soft);
		}
	}
	@media (max-width: 900px) {
		.credit .full {
			display: none;
		}
		.credit .short {
			display: inline;
		}
	}
	@media (max-width: 640px) {
		.top {
			left: 8px;
			right: 8px;
			top: 8px;
			gap: 6px;
			padding: 6px 8px;
		}
		h1 {
			font-size: 17px;
			margin: 0;
		}
		.key-toggle {
			display: inline-flex;
		}
		.legend {
			width: auto;
			left: 8px;
			bottom: 36px;
			padding: 7px 10px;
		}
		.legend ul {
			display: none;
			margin-top: 8px;
		}
		.legend.open ul {
			display: grid;
			width: 230px;
		}
		.legend.hidden {
			display: none;
		}
		.credit {
			left: 8px;
			bottom: 8px;
		}
	}
	.tip {
		position: absolute;
		pointer-events: none;
		background: var(--panel);
		border: 1px solid var(--panel-edge);
		border-radius: 10px;
		padding: 7px 10px;
		font-size: 13px;
		display: flex;
		flex-direction: column;
		gap: 2px;
		max-width: 260px;
		box-shadow: 0 4px 14px rgb(0 0 0 / 0.12);
	}
	.tip i,
	.tip span {
		color: var(--ink-soft);
	}
</style>
