<script lang="ts">
	import ToolIcon from './ToolIcon.svelte';
	import type { AgenticSection } from '#lib/types/index.ts';
	import { methods, type Method, type Research } from './research';

	let { kind, section, active }: { kind: Method | 'read'; section: AgenticSection; active: boolean } = $props();
	const method = $derived(kind === 'read' ? {icon:'📚',title:'Read source'} : methods[kind]);
	const labels: Record<string, string> = {
		abstract: 'Abstract only', paywall: 'Access restricted', scanned: 'No text layer',
		unavailable: 'Unavailable', unsupported: 'No readable body', error: 'Extraction failed',
		too_large: 'Over size limit', blocked: 'Outside allowed scope', timeout: 'Timed out',
		limit: 'Read limit reached'
	};
	const data = $derived.by((): Research | undefined => {
		if (!section.toolResult) return;
		try { return JSON.parse(section.toolResult); } catch { return; }
	});
	const query = $derived.by(() => {
		if (data?.query) return data.query;
		try { return JSON.parse(section.toolArgs || '{}').query; } catch { return ''; }
	});
	const results = $derived(Array.isArray(data?.results) ? data.results.slice(0, 4) : []);

	function safeLink(value: unknown) {
		if (typeof value !== 'string') return;
		try {
			const url = new URL(value);
			if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return;
			return url;
		} catch { return; }
	}
</script>

<details class="yang-sources">
	<summary>
		<ToolIcon kind={kind === 'read' ? 'paper' : kind} />
		<strong>{method.title}</strong>
		{#if !section.toolResult}
			{active ? ' · Searching…' : ' · Interrupted'}
		{:else if !results.length}
			· No sources
		{:else}
			· {results.length} {results.length === 1 ? 'source' : 'sources'} · {data?.provider}
		{/if}
		{#if results.some(item => item?.reading)}
			<span class="read-count"> · {results.filter(item => item?.reading?.status === 'read').length} read</span>
		{:else if data?.notice}<span> · Excerpts only</span>{/if}
		{#if query}<span class="query"> “<bdi>{query}</bdi>”</span>{/if}
	</summary>
	{#if kind === 'paper' && data?.provider === 'Crossref'}
		<p>OpenAlex was unavailable. These matches came from Crossref.</p>
	{/if}
	{#if data?.notice}<p>{data.notice}</p>{/if}
	{#if data?.error}<p>{data.error}</p>{/if}
	{#each results as item, index}
		{@const link = safeLink(item?.doi || item?.url)}
		{#if link}
			<div class="record">
				<a href={link.href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">
					[{item.source_id || index + 1}] {item.title || link.hostname} ↗
				</a>
				<p>{[item.year, item.venue || link.hostname, Array.isArray(item.authors) && item.authors.slice(0, 3).join(', ')].filter(Boolean).join(' · ')}</p>
				{#if item.snippet}<p>{item.snippet}</p>{/if}
				{#if item.reading}
					{@const reading = item.reading}
					<div class="read-info">
						{#if reading.status === 'read'}
							<strong>{reading.format === 'pdf' ? 'PDF' : 'Web page'} · Passages read</strong>
							{#if reading.pages} · {reading.pages} pages processed{/if}
						{:else}
							<strong>{labels[reading.status] || 'Unavailable'}</strong>
						{/if}
					</div>
					{#if Array.isArray(reading.passages) && reading.passages.length}
						<details class="passages">
							<summary>View {reading.passages.length} {reading.passages.length === 1 ? 'passage' : 'passages'}</summary>
							{#each reading.passages.slice(0,5) as passage}
								{@const source = safeLink(passage?.url)}
								{#if source}
									<div class="passage">
										<a href={source.href} target="_blank" rel="noopener noreferrer" referrerpolicy="no-referrer">
											{passage.locator} ↗
										</a>
										<p>{passage.text}</p>
									</div>
								{/if}
							{/each}
						</details>
					{/if}
				{:else if item.source_id}<p class="unread">Search result only</p>{/if}
			</div>
		{/if}
	{/each}
	{#if kind === 'web' && typeof data?.query === 'string' && data.query.length && results.length}
		{#if Array.isArray(data.sites) && data.sites.length}
			<p>Websites searched · {data.sites.join(', ')}</p>
		{:else if Array.isArray(data.sites)}
			<p>
				<a class="google-search" href={'https://www.google.com/search?q=' + encodeURIComponent(data.query)}
					rel="noopener noreferrer" referrerpolicy="no-referrer" target="_blank"
					title="Open this query in Google Search">Search Google ↗</a>
			</p>
		{/if}
	{:else if kind !== 'web' && kind !== 'read' && typeof data?.query === 'string' && data.query.length && results.length}
		<p>
			<a class="scholar" href={'https://scholar.google.com/scholar?q=' + encodeURIComponent(data.query)}
				rel="noopener noreferrer" referrerpolicy="no-referrer" target="_blank"
				title="Send this query to Google Scholar in a new tab">Search Google Scholar ↗</a>
		</p>
	{/if}
</details>

<style>
	.yang-sources {margin:7px 0; font-size:13px; line-height:1.55; color:var(--lookup-text); overflow-wrap:anywhere;
		border:1px solid var(--lookup-line); border-radius:13px; max-width:100%;}
	summary {cursor:pointer; padding:9px 12px; border-radius:12px; list-style-position:inside;}
	summary:hover {background:var(--lookup-panel);}
	strong {margin-left:4px; color:var(--lookup-ink);}
	.query {margin-left:5px;}
	.record, details > p {margin:0 12px; padding:10px 0; border-top:1px solid var(--lookup-line);}
	a {display:block; font-weight:600; color:var(--lookup-ink);}
	a:hover {text-decoration:underline;}
	p {margin:4px 0 0;}
	.read-info {margin-top:6px; font-size:12px; color:var(--lookup-ink);}
	.read-info strong {margin:0;}
	.read-count {color:var(--lookup-ink);}
	.passages {margin-top:6px; border-radius:10px; background:var(--lookup-panel);}
	.passages > summary {padding:5px 10px; font-size:12px; font-weight:550;}
	.passage {margin:0 10px; padding:8px 0; border-top:1px solid var(--lookup-line);}
	.passage p {white-space:pre-wrap; line-height:1.55; color:inherit;}
	.unread {font-size:12px;}
</style>
