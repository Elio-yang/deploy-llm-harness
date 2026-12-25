<script lang="ts">
	import { conversationsStore } from '#lib/stores/index.ts';
	import { phases, progress, limit } from './deep';

	const id = $derived(conversationsStore.activeConversation?.id);
	const status = $derived(id ? progress.get(id) : undefined);
	let now = $state(Date.now());
	const elapsed = $derived(status ? Math.max(0, Math.floor((now - status.started) / 1000)) : 0);
	$effect(() => {
		if (status) {
			now = Date.now();
			const timer = setInterval(() => now = Date.now(), 1000);
			return () => clearInterval(timer);
		}
	});
</script>

{#if status}
	<div class="research-progress" role="status">
		<strong>{status.reading ? 'Reading sources' : phases[status.phase]}</strong>
		<span>{status.attempts}/{limit} lookups</span>
		<span>{status.sources} {status.sources === 1 ? 'source' : 'sources'}</span>
		{#if status.reads}<span>{status.successful} read</span>{/if}
		<time aria-hidden="true">{Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}</time>
	</div>
{/if}

<style>
	.research-progress {display:flex; align-items:center; flex-wrap:wrap; gap:3px 12px;
		margin:0 12px 7px; padding:6px 9px; font-size:12px; color:var(--lookup-ink);
		background:var(--lookup-accent); border-radius:9px; font-variant-numeric:tabular-nums;}
	strong {font-weight:580;}
	time {margin-left:auto;}
</style>
