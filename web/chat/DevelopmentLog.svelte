<script lang="ts">
	import { BookOpen, ChevronDown } from '@lucide/svelte';
	import raw from './STATUS.md?raw';

	// The public Markdown log is bundled at build time. Render it as text.
	const sections = raw.trim().split(/^## /m).slice(1).map(block => {
		const [title, ...lines] = block.trim().split('\n');
		return { title, entries: lines.filter(line => line.startsWith('- **')).map(line => {
			const [name, text] = line.slice(4).split('** ');
			return { name, text };
		}) };
	});
	let open = $state(false);
	let chosen = $state(0);
</script>

<section class="development-log">
	<button class="headline" type="button" aria-label="Development log" aria-expanded={open} onclick={() => open = !open}>
		<BookOpen size={16} /> Development log
		<small>{sections.at(-1)?.entries[0].name}</small>
		<ChevronDown size={15} />
	</button>
	{#if open}
		<nav aria-label="Development status">
			{#each sections as section, i}
				<button type="button" aria-pressed={chosen === i} onclick={() => chosen = i}>{section.title}</button>
			{/each}
		</nav>
		<ul>
			{#each sections[chosen].entries as entry}
				<li><strong>{entry.name}</strong><p>{entry.text}</p></li>
			{/each}
		</ul>
	{/if}
</section>

<style>
	.development-log {background:var(--lookup-panel); border-radius:14px; font-size:14px;}
	.headline {width:100%; display:flex; gap:9px; align-items:center; font-weight:570; padding:12px 14px;}
	button {cursor:pointer; border-radius:10px;}
	button:focus-visible {outline:2px solid #8875f6;}
	small {margin-left:auto; font-size:12px; color:var(--lookup-ink);}
	nav {display:flex; flex-wrap:wrap; gap:4px; margin:0 10px 10px;}
	nav button {font-size:13px; padding:6px 10px; color:var(--lookup-text);}
	nav button[aria-pressed="true"] {background:var(--lookup-paper);color:var(--lookup-ink);font-weight:590;}
	ul {list-style:none; margin:0; padding:0 16px 5px;}
	li {padding:10px 0; border-top:1px solid var(--lookup-line);}
	strong {font-weight:600;}
	p {font-size:13px;line-height:1.5;color:var(--lookup-text);margin-top:3px;}
</style>
