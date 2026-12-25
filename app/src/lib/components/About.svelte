<script lang="ts">
	let { onclose, built }: { onclose: () => void; built?: string } = $props();
	let dialog: HTMLDialogElement;
	$effect(() => {
		dialog.showModal();
	});
</script>

<dialog bind:this={dialog} onclose={onclose} onclick={(e) => e.target === dialog && dialog.close()}>
	<article>
		<button class="x" onclick={() => dialog.close()} aria-label="Close">×</button>
		<h2>About the data</h2>
		<p>
			Islandia maps every island on Earth larger than 1 km², roughly 22.5k of them. It was assembled from the open datasets below. All
			credit for the underlying data goes to their makers.
		</p>

		<h3>Sources</h3>
		<dl>
			<dt>Island outlines, areas and positions</dt>
			<dd>
				USGS, Esri & UNEP-WCMC <cite>Global Islands</cite> database (“big islands” class, &gt;1 km²), built from 2014
				Landsat imagery at 30 m resolution.
				<br />Sayre, R., et al. (2019). A new 30 meter resolution global shoreline vector and associated global
				islands database for the development of standardized ecological coastal units.
				<i>Journal of Operational Oceanography</i>, 12(sup2), S47–S56.
				<a href="https://doi.org/10.1080/1755876X.2018.1529714" target="_blank" rel="noopener">doi:10.1080/1755876X.2018.1529714</a>
				· data release
				<a href="https://doi.org/10.5066/P91ZCSGM" target="_blank" rel="noopener">doi:10.5066/P91ZCSGM</a>.
				The same database's continental mainlands are drawn as background land (Antarctica, which it doesn't include, comes from the Marine Regions data below).
			</dd>

			<dt>Country of ownership</dt>
			<dd>
				Flanders Marine Institute (2024). <cite>The union of world country boundaries and EEZs, version 4</cite>.
				Available at <a href="https://www.marineregions.org/" target="_blank" rel="noopener">marineregions.org</a>.
				Licensed CC BY 4.0. Disputed areas list their other claimants. Its Antarctic land outline is also used for the background map.
			</dd>

			<dt>Names</dt>
			<dd>
				<a href="https://www.geonames.org/" target="_blank" rel="noopener">GeoNames</a> (CC BY 4.0) island names
				matched to the island outlines, with English names and corrections from Wikidata where a confident match
				was found.
			</dd>

			<dt>Facts, descriptions and links</dt>
			<dd>
				<a href="https://www.wikidata.org/" target="_blank" rel="noopener">Wikidata</a> (CC0): descriptions,
				population, elevation, archipelago, heritage status and more.
			</dd>

			<dt>Article text and fun facts</dt>
			<dd>
				<a href="https://en.wikipedia.org/" target="_blank" rel="noopener">English Wikipedia</a>, licensed
				<a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener">CC BY-SA 4.0</a>. Each
				island card links to the article its text comes from.
			</dd>

			<dt>Photos</dt>
			<dd>
				<a href="https://commons.wikimedia.org/" target="_blank" rel="noopener">Wikimedia Commons</a>, under each
				file's own licence. Every photo links to its Commons page, which names the author and licence.
			</dd>
		</dl>

		<h3>Data collection methodology</h3>
		<ol>
			<li>Island polygons over 1 km² were taken from the USGS Global Islands data and their areas recomputed in an equal-area projection.</li>
			<li>Each island was assigned to the country whose land or exclusive economic zone contains it (or the nearest one).</li>
			<li>Names come from GeoNames points falling with the island's borders, with some corrected or assigned a more common English name via Wikidata.</li>
			<li>Islands were matched to Wikidata by name and location, with a match score. Low-confidence matches are labelled as such on their cards.</li>
			<li>Wikipedia articles were fetched for matched islands, with fun facts selected from them by a keyword scoring system.</li>
		</ol>

		<h3>Things to keep in mind</h3>
		<ul>
			<li>About a third of the islands have no name in these sources, instead shown as “Unnamed island”.</li>
			<li>Automatic matching can make mistakes: a card may occasionally show facts or a photo for a different island with a similar name.</li>
			<li>Color codes for the oceans are not assigned using official hydrographic boundaries.</li>
			<li>The dataset counts islands as mapped from satellite imagery in 2014. Coastlines can and have changed in the 13 years since.</li>
		</ul>
		<p class="signature">
			App created by <a href="https://cwilson22.github.io/connorwilson.phd" target="_blank" rel="noopener">Connor Wilson</a>
		</p>
		{#if built}<p class="muted">Assets built {built}.</p>{/if}
	</article>
</dialog>

<style>
	dialog {
		border: 1px solid var(--panel-edge);
		border-radius: 16px;
		padding: 0;
		max-width: min(680px, calc(100vw - 24px));
		/* dvh: the visible height on phones, excluding the browser's toolbars */
		max-height: calc(100vh - 48px);
		max-height: calc(100dvh - 24px);
		margin: auto;
		overflow: auto;
		overscroll-behavior: contain;
		touch-action: pan-y;
		background: #fffaf0;
		color: var(--ink);
		font-family: var(--font);
		box-shadow: 0 20px 60px rgb(0 0 0 / 0.25);
	}
	dialog::backdrop {
		background: rgb(29 58 69 / 0.35);
	}
	article {
		padding: 22px 26px;
		font-size: 14px;
		line-height: 1.5;
		position: relative;
	}
	.signature {
		margin: 22px 0 0;
		padding-top: 12px;
		border-top: 1px solid var(--panel-edge);
		font-weight: 600;
	}
	h2 {
		margin: 0 0 8px;
	}
	h3 {
		margin: 18px 0 6px;
		font-size: 15px;
	}
	dt {
		font-weight: 700;
		margin-top: 10px;
	}
	dd {
		margin: 2px 0 0;
	}
	ol,
	ul {
		padding-left: 20px;
		margin: 0;
	}
	a {
		color: var(--accent);
	}
	.x {
		position: absolute;
		top: 10px;
		right: 14px;
		border: 0;
		background: none;
		font-size: 24px;
		color: var(--ink-soft);
		cursor: pointer;
	}
	.muted {
		color: var(--ink-soft);
		font-size: 12px;
	}
</style>
