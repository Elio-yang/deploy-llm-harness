<script lang="ts">
	import { BookOpen, Globe, Link2, Moon, Telescope } from '@lucide/svelte';
	let { kind }: { kind: 'web' | 'paper' | 'doi' | 'deep' | 'off' | 'low' | 'high' | 'xhigh' } = $props();
</script>

<span class="tool-icon" data-icon={kind} aria-hidden="true">
	{#if kind === 'web'}<Globe size={16} />
	{:else if kind === 'paper'}<BookOpen size={16} />
	{:else if kind === 'doi'}<Link2 size={16} />
	{:else if kind === 'deep'}<Telescope size={16} />
	{:else if kind === 'off'}<Moon size={16} />
	{:else}
		<svg viewBox="0 0 16 16" width="16" height="16" fill="none" stroke="currentColor" stroke-linecap="round" stroke-width="2.2">
			<path d="M3 12.5V10" />
			<path d="M8 12.5V7" opacity={kind === 'low' ? .24 : 1} />
			<path d="M13 12.5V3.5" opacity={kind === 'xhigh' ? 1 : .24} />
		</svg>
	{/if}
</span>

<style>
	.tool-icon {display:inline-flex; align-items:center; justify-content:center; flex:none; width:16px; height:16px;}
	.tool-icon :global(.lucide) {stroke-width:1.7;}
</style>
