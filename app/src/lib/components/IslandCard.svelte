<script lang="ts">
	import { FLAG, displayName, islandCode, type Dataset, type loadDetails as LoadDetails } from '../data';

	let {
		ds,
		i,
		onclose,
		loadDetails
	}: { ds: Dataset; i: number; onclose: () => void; loadDetails: typeof LoadDetails } = $props();

	const info = $derived(loadDetails(ds, i));
	const c = $derived(ds.cols);
	const fmt = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: n < 10 ? 1 : 0 });
	let fact = $state(0);
	let expanded = $state(false);

	const paragraphs = (text: string, all: boolean) => (all ? text.split('\n\n') : text.split('\n\n').slice(0, 1));
	/** worth a "Read more" if there's another paragraph or the first gets clamped */
	const hasMore = (text: string) => text.includes('\n\n') || text.length > 300;

	/**
	 * Phones: the card is a bottom sheet, and dragging it down (starting with its
	 * content scrolled to the top) slides it away. A short or slow drag springs back.
	 */
	function swipeToClose(card: HTMLElement) {
		const phone = matchMedia('(max-width: 640px)');
		let startY = 0,
			startT = 0,
			dy = 0,
			canDrag = false,
			dragging = false;
		const set = (y: number, animate: boolean) => {
			card.style.transition = animate ? 'transform 0.22s ease-out' : 'none';
			card.style.transform = y ? `translateY(${y}px)` : '';
		};
		const start = (e: TouchEvent) => {
			if (!phone.matches || e.touches.length !== 1) return;
			startY = e.touches[0].clientY;
			startT = performance.now();
			dy = 0;
			canDrag = card.scrollTop <= 0;
			dragging = false;
		};
		const move = (e: TouchEvent) => {
			if (!canDrag) return;
			dy = e.touches[0].clientY - startY;
			if (!dragging) {
				if (dy < -4) canDrag = false; // scrolling the content up: leave it be
				if (dy <= 6) return;
				dragging = true;
			}
			e.preventDefault(); // no scroll or page bounce while dragging the sheet
			set(Math.max(0, dy - 6), false);
		};
		const end = () => {
			if (!dragging) return;
			dragging = false;
			const v = dy / Math.max(1, performance.now() - startT); // px/ms
			if (dy > 110 || (dy > 40 && v > 0.5)) {
				set(card.offsetHeight + 40, true);
				setTimeout(onclose, 200);
			} else set(0, true);
		};
		card.addEventListener('touchstart', start, { passive: true });
		card.addEventListener('touchmove', move, { passive: false });
		card.addEventListener('touchend', end);
		card.addEventListener('touchcancel', end);
		return () => {
			card.removeEventListener('touchstart', start);
			card.removeEventListener('touchmove', move);
			card.removeEventListener('touchend', end);
			card.removeEventListener('touchcancel', end);
		};
	}

	/** 21.3069° N, 157.8583° W */
	function coords(lat: number, lon: number) {
		const f = (v: number, pos: string, neg: string) => `${Math.abs(v).toFixed(4)}° ${v >= 0 ? pos : neg}`;
		return `${f(lat, 'N', 'S')}, ${f(lon, 'E', 'W')}`;
	}
</script>

<article class="card" {@attach swipeToClose}>
	<button class="x" onclick={onclose} aria-label="Close">×</button>
	{#await info}
		<p class="muted">Loading…</p>
	{:then { details, shape, lead }}
		<div class="head">
			{#if shape}
				<svg viewBox="-210 -210 420 420" class="sil" aria-hidden="true">
					<path d={shape.d} />
				</svg>
			{/if}
			<div>
				<h2>{displayName(ds, i)}</h2>
				{#if c.local[i]}<p class="local">{c.local[i]}</p>{/if}
				{#if details.desc}<p class="desc">{details.desc}</p>{/if}
			</div>
		</div>

		{#if details.img}
			<figure>
				<img src={details.img.thumb} alt={displayName(ds, i)} loading="lazy" />
				<figcaption><a href={details.img.page} target="_blank" rel="noopener">📷 Photo: Wikimedia Commons</a></figcaption>
			</figure>
		{/if}

		<ul class="facts">
			<li><b>{fmt(c.area[i])}</b> km²</li>
			<li>{ds.meta.sovereigns[c.sov[i]].name}{c.terr[i] ? ` · ${c.terr[i]}` : ''}</li>
			{#if c.pop[i]}<li><b>{fmt(c.pop[i]!)}</b> people{details.popYear ? ` (${details.popYear})` : ''}</li>{/if}
			{#if c.elev[i] !== null}<li>▲ <b>{fmt(c.elev[i]!)}</b> m{details.peak ? ` · ${details.peak}` : ''}</li>{/if}
			<li>{ds.meta.basins[c.basin[i]].label}</li>
			<li title="Latitude, longitude of a point on the island">{coords(c.lat[i], c.lon[i])}</li>
			{#if c.flags[i] & FLAG.river}<li>River / delta island</li>{/if}
			{#if c.flags[i] & FLAG.disputed}<li class="warn">Disputed{details.claim ? `: ${details.claim}` : ''}</li>{/if}
		</ul>

		{#if details.hl?.length}
			<section class="fun" aria-label="Fun facts">
				<p aria-live="polite">{details.hl[fact % details.hl.length]}</p>
				{#if details.hl.length > 1}
					<div class="nav">
						<button class="link" onclick={() => (fact = (fact + 1) % details.hl!.length)}>next fact →</button>
						<div class="dots" role="tablist" aria-label="Fun fact {(fact % details.hl.length) + 1} of {details.hl.length}">
							{#each details.hl as _, k}
								<button
									role="tab"
									class={{ dot: true, on: k === fact % details.hl.length }}
									aria-selected={k === fact % details.hl.length}
									aria-label="Fact {k + 1} of {details.hl.length}"
									onclick={() => (fact = k)}
								></button>
							{/each}
						</div>
					</div>
				{/if}
			</section>
		{/if}

		{#if lead}
			<section class={{ lead: true, expanded }}>
				{#each paragraphs(lead.text, expanded) as p}<p>{p}</p>{/each}
			</section>
			{#if hasMore(lead.text)}
				<button class="more" onclick={() => (expanded = !expanded)} aria-expanded={expanded}>
					{expanded ? 'Show less' : 'Read more'}
				</button>
			{/if}
		{/if}

		<footer>
			{#if details.wiki}
				Text from <a href={details.wiki} target="_blank" rel="noopener">Wikipedia</a>, CC BY-SA 4.0 ·
			{/if}
			{#if details.conf === 'low' || c.flags[i] & FLAG.lowConfidence}<span class="warn">low-confidence match</span> ·{/if}
			<span class="muted">{islandCode(ds, i)}</span>
		</footer>
	{/await}
</article>

<style>
	/* phones: a sheet over the bottom half of the map */
	@media (max-width: 640px) {
		.card {
			top: auto !important;
			left: 0 !important;
			right: 0 !important;
			bottom: 0 !important;
			width: auto !important;
			max-height: 50vh;
			overscroll-behavior: contain;
			border-radius: 16px 16px 0 0 !important;
			border-bottom: 0 !important;
			padding: 18px 16px 20px !important;
			box-shadow: 0 -6px 24px rgb(0 0 0 / 0.14) !important;
		}
		.card::before {
			content: '';
			position: absolute;
			top: 6px;
			left: 50%;
			width: 36px;
			height: 4px;
			margin-left: -18px;
			border-radius: 2px;
			background: var(--panel-edge);
		}
	}
	.card {
		touch-action: pan-y; /* scrolls; the page around it doesn't */
		position: absolute;
		top: 76px;
		right: 12px;
		bottom: 12px;
		width: min(380px, calc(100vw - 24px));
		overflow: auto;
		background: var(--panel);
		border: 1px solid var(--panel-edge);
		border-radius: 14px;
		padding: 16px 18px;
		box-shadow: 0 6px 24px rgb(0 0 0 / 0.1);
		font-size: 14px;
		line-height: 1.45;
		box-sizing: border-box;
	}
	.x {
		position: absolute;
		top: 8px;
		right: 10px;
		border: 0;
		background: none;
		font-size: 22px;
		color: var(--ink-soft);
		cursor: pointer;
	}
	.head {
		display: grid;
		grid-template-columns: 72px 1fr;
		gap: 12px;
		align-items: start;
	}
	.sil {
		width: 72px;
		height: 72px;
	}
	.sil path {
		fill: var(--accent);
	}
	h2 {
		margin: 0;
		font-size: 22px;
		line-height: 1.15;
	}
	.local {
		margin: 2px 0 0;
		font-style: italic;
		color: var(--ink-soft);
	}
	.desc {
		margin: 6px 0 0;
		color: var(--ink-soft);
	}
	figure {
		margin: 12px 0 0;
	}
	img {
		width: 100%;
		border-radius: 10px;
		max-height: 220px;
		object-fit: cover;
		display: block;
	}
	figcaption {
		font-size: 11px;
		margin-top: 3px;
	}
	.facts {
		list-style: none;
		padding: 0;
		margin: 12px 0;
		display: flex;
		flex-wrap: wrap;
		gap: 6px;
	}
	.facts li {
		border: 1px solid var(--panel-edge);
		border-radius: 999px;
		padding: 2px 10px;
		font-size: 12px;
	}
	.fun {
		margin: 0 0 12px;
		padding: 10px 12px;
		border-left: 3px solid var(--accent);
		background: color-mix(in srgb, var(--accent) 8%, transparent);
		border-radius: 0 10px 10px 0;
	}
	.fun p {
		margin: 0;
	}
	.nav {
		display: flex;
		align-items: center;
		justify-content: space-between;
		margin-top: 8px;
	}
	.dots {
		display: flex;
		gap: 5px;
	}
	.dot {
		width: 8px;
		height: 8px;
		padding: 0;
		border-radius: 50%;
		border: 0;
		background: color-mix(in srgb, var(--accent) 28%, transparent);
		cursor: pointer;
	}
	.dot.on {
		background: var(--accent);
	}
	.lead p {
		margin: 0 0 8px;
	}
	.lead:not(.expanded) p {
		display: -webkit-box;
		-webkit-line-clamp: 4;
		line-clamp: 4;
		-webkit-box-orient: vertical;
		overflow: hidden;
	}
	.more {
		border: 1px solid var(--panel-edge);
		background: none;
		color: var(--accent);
		font: inherit;
		font-size: 13px;
		font-weight: 600;
		padding: 4px 12px;
		border-radius: 999px;
		cursor: pointer;
		margin-bottom: 12px;
	}
	footer {
		font-size: 11px;
		color: var(--ink-soft);
	}
	a {
		color: var(--accent);
	}
	.link {
		border: 0;
		background: none;
		color: var(--accent);
		cursor: pointer;
		padding: 0;
		font: inherit;
		font-size: 12px;
	}
	.muted {
		color: var(--ink-soft);
	}
	.warn {
		color: #c0392b;
	}
</style>
