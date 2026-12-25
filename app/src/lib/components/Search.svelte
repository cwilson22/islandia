<script lang="ts">
	import { displayName, type Dataset } from '../data';
	import { buildSearchIndex, searchIslands } from '../search';

	let {
		ds,
		notability,
		onpick
	}: { ds: Dataset; notability: ArrayLike<number>; onpick: (i: number) => void } = $props();

	const index = $derived(buildSearchIndex(ds));
	let query = $state('');
	let open = $state(false);
	let active = $state(0);
	const results = $derived(searchIslands(index, query, notability));
	const fmt = (n: number) => n.toLocaleString(undefined, { maximumFractionDigits: n < 10 ? 1 : 0 });

	function pick(i: number) {
		onpick(i);
		query = displayName(ds, i);
		open = false;
		(document.activeElement as HTMLElement | null)?.blur();
	}

	function onkeydown(e: KeyboardEvent) {
		if (e.key === 'ArrowDown') {
			active = Math.min(active + 1, results.length - 1);
			e.preventDefault();
		} else if (e.key === 'ArrowUp') {
			active = Math.max(active - 1, 0);
			e.preventDefault();
		} else if (e.key === 'Enter' && results[active] !== undefined) {
			pick(results[active]);
		} else if (e.key === 'Escape') {
			open = false;
		}
	}
</script>

<div class="search">
	<input
		type="search"
		placeholder="Search islands…"
		aria-label="Search islands"
		role="combobox"
		aria-expanded={open && results.length > 0}
		aria-controls="search-results"
		bind:value={query}
		oninput={() => {
			open = true;
			active = 0;
		}}
		onfocus={() => (open = true)}
		onblur={() => setTimeout(() => (open = false), 150)}
		{onkeydown}
	/>
	{#if open && results.length}
		<ul id="search-results" role="listbox">
			{#each results as i, k (i)}
				<li role="option" aria-selected={k === active}>
					<button class={{ active: k === active }} onmousedown={() => pick(i)} onmouseenter={() => (active = k)}>
						<b>{displayName(ds, i)}</b>
						{#if ds.cols.local[i]}<i>{ds.cols.local[i]}</i>{/if}
						<span>{ds.meta.sovereigns[ds.cols.sov[i]].name} · {fmt(ds.cols.area[i])} km²</span>
					</button>
				</li>
			{/each}
		</ul>
	{:else if open && query.trim().length >= 2}
		<ul id="search-results"><li class="none">No island by that name</li></ul>
	{/if}
</div>

<style>
	.search {
		position: relative;
		flex: 0 1 240px;
		min-width: 0;
	}
	input {
		width: 100%;
		box-sizing: border-box;
		font: inherit;
		font-size: 14px;
		padding: 7px 12px;
		border-radius: 999px;
		border: 1px solid var(--panel-edge);
		background: #fff;
		color: var(--ink);
		outline-color: var(--accent);
	}
	ul {
		position: absolute;
		top: calc(100% + 6px);
		left: 0;
		width: min(320px, calc(100vw - 32px));
		margin: 0;
		padding: 4px;
		list-style: none;
		background: var(--panel);
		border: 1px solid var(--panel-edge);
		border-radius: 12px;
		box-shadow: 0 8px 24px rgb(0 0 0 / 0.12);
		backdrop-filter: blur(6px);
		z-index: 10;
	}
	button {
		display: grid;
		width: 100%;
		text-align: left;
		border: 0;
		background: none;
		font: inherit;
		color: var(--ink);
		padding: 6px 10px;
		border-radius: 8px;
		cursor: pointer;
	}
	button.active {
		background: color-mix(in srgb, var(--accent) 12%, transparent);
	}
	button i,
	button span,
	.none {
		font-size: 12px;
		color: var(--ink-soft);
	}
	.none {
		padding: 6px 10px;
	}
</style>
