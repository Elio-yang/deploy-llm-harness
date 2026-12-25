<script lang="ts">
	import ToolIcon from './ToolIcon.svelte';
	import { workspace } from './workspace.svelte';
	import { useControls, type PrivateModel } from './controls';
	import { allow, access } from './access.svelte';
	import { tick } from 'svelte';
	import { ArrowLeft, Check, ChevronRight, CodeXml, Image, Layers, LockKeyhole, X } from '@lucide/svelte';
	import { conversationsStore, modelsStore, serverStore } from '#lib/stores/index.ts';
	import { ReasoningEffort } from '#lib/enums/index.ts';
	import { useModelsSelector } from '#lib/hooks/use-models-selector.svelte.ts';
	import type { ReasoningEffortLevel } from '#lib/types/index.ts';

	let { onDone }: { onDone: () => void } = $props();
	const picker = useModelsSelector({ currentModel: () => modelsStore.selectedModelName });
	const controls = useControls();
	const prefs = conversationsStore.preferences;
	// These entries open an owner-only panel. Keep them out of the inference
	// model list so the active model and quick thinking menu stay unchanged.
	const previews = [
		{ id: 'mistral', title: 'Mistral 5 Nano Spellbreaker', hint: 'Text and code · Open in Workspace', icon: CodeXml },
		{ id: 'image', title: 'Qwen Image 2.1 Omni', hint: 'Default image · /figure', icon: Image },
		{ id: 'moss', title: 'MOSS Image Uncensored Q8', hint: 'Text to image · /figure --model moss', icon: Layers }
	] as const;
	const models = $derived.by(() => {
		if (!serverStore.isRouterMode) {
			const model = modelsStore.singleModelName || modelsStore.models[0]?.model;
			return model ? [{ id: model, model }] : [];
		}
		return picker.options.filter(m => !modelsStore.isHidden(m.id));
	});
	const selected = $derived(modelsStore.selectedModelName ?? modelsStore.singleModelName);
	let dialog: HTMLDialogElement;
	let candidate = $state<{ id: string; model: string } | null>(null);
	let busy = $state(false);
	let error = $state('');
	let owner: string | undefined;
	const deployed = $derived(candidate?.model === 'qwen4-v3-q8');
	const levels = $derived.by(() => {
		if (!candidate) return [];
		void modelsStore.props.cacheVersion;
		const available = modelsStore.props.getReasoningLevels(candidate.model);
		return deployed && available.some(l => l.value === ReasoningEffort.XHIGH)
			? available.filter(l => l.value !== ReasoningEffort.DEFAULT) : available;
	});
	const current = $derived(prefs.getReasoningEffort());
	const effort = $derived(deployed && current === ReasoningEffort.DEFAULT ? ReasoningEffort.XHIGH : current);

	async function focusRow(index: number) {
		await tick();
		const rows = dialog.querySelectorAll<HTMLButtonElement>('button[data-option]');
		(rows[Math.max(0, index)] ?? rows[0])?.focus();
	}

	export async function open(quick = false) {
		if (dialog.open) return;
		error = '';
		busy = false;
		candidate = null;
		owner = conversationsStore.activeConversation?.id;
		await tick();
		if (!dialog.isConnected || dialog.open || owner !== conversationsStore.activeConversation?.id) return;
		dialog.showModal();
		if (quick && models.length === 1) {
			await choose(models[0]);
			return;
		}
		void focusRow(models.findIndex(m => m.model === selected));
	}

	function close() {
		if (busy) return;
		dialog.close();
		onDone();
	}

	function back() {
		if (busy) return;
		const index = models.findIndex(m => m.id === candidate?.id);
		candidate = null;
		error = '';
		void focusRow(index);
	}

	async function choose(model: { id: string; model: string }) {
		if (busy) return;
		candidate = model;
		if (serverStore.isRouterMode && !modelsStore.props.getModelProps(model.model)) {
			busy = true;
			try {
				await modelsStore.props.fetchModelProps(model.model);
			} catch {
				error = 'Could not read the model settings. Try again.';
				candidate = null;
			} finally {
				busy = false;
			}
		}
		void focusRow(controls?.deep && deployed ? levels.length : levels.findIndex(l => l.value === effort));
	}

	function requestDeep() {
		if (owner !== conversationsStore.activeConversation?.id || !controls?.requestDeep) return close();
		dialog.close();
		controls.requestDeep();
	}

	function preview(model: PrivateModel) {
		if (owner !== conversationsStore.activeConversation?.id || !controls?.active) return close();
		if (workspace.loading || workspace.running || workspace.working || workspace.approval) {
			error = 'Finish the current workspace action first.';
			return;
		}
		dialog.close();
		controls.openWorkspace(model);
	}

	async function commit(level: ReasoningEffortLevel) {
		if (busy || !candidate) return;
		if (owner !== conversationsStore.activeConversation?.id) return close();
		busy = true;
		try {
			if (serverStore.isRouterMode && selected !== candidate.model) {
				await picker.handleSelect(candidate.id);
			}
			if (owner === conversationsStore.activeConversation?.id) {
				const next = level.value as ReasoningEffort;
				// A change before the first message belongs to this draft only.
				if (owner) await prefs.setReasoningEffort(next);
				else prefs.pendingReasoningEffort = next;
				const policy = owner ? access(owner)?.policy : prefs.pendingResearch;
				if (policy?.deep) {
					const standard = policy.resumeStandard ? { ...policy, deep: false, resumeStandard: false } : null;
					if (owner) allow(owner, standard);
					else prefs.pendingResearch = standard;
				}
			}
		} catch {
			error = 'Could not apply these settings. Try again.';
			return;
		} finally {
			busy = false;
		}
		close();
	}

	function navigate(event: KeyboardEvent) {
		event.stopPropagation();
		if (event.isComposing) return;
		const rows = Array.from(dialog.querySelectorAll<HTMLButtonElement>('button[data-option]'));
		const index = rows.findIndex(row => row === document.activeElement);
		if (event.key === 'Escape') { event.preventDefault(); close(); return; }
		if (candidate && ['ArrowLeft', 'Backspace'].includes(event.key)) {
			event.preventDefault(); back(); return;
		}
		if (!rows.length) return;
		if (['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
			event.preventDefault();
			const delta = event.key === 'ArrowUp' ? -1 : 1;
			const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1
				: (index + delta + rows.length) % rows.length;
			rows[next].focus();
		} else if (index >= 0 && (event.key === 'Enter' || (!candidate && event.key === 'ArrowRight'))) {
			event.preventDefault();
			if (!event.repeat) rows[index].click();
		}
	}
</script>

<dialog bind:this={dialog} class="model-chooser" aria-labelledby="chooser-title"
	onkeydown={navigate} oncancel={(e) => { e.preventDefault(); close(); }}>
	<div class="top">
		{#if candidate}
			<button type="button" aria-label="Back to models" onclick={back}><ArrowLeft size={17} /></button>
		{/if}
		<span>{candidate ? '2 of 2  ·  ' + candidate.model : '1 of 2  ·  /model'}</span>
		<button type="button" aria-label="Close model menu" onclick={close}><X size={17}/></button>
	</div>
	<h2 id="chooser-title">{candidate ? 'Thinking level' : 'Choose a model'}</h2>
	<div class="options" role="group" aria-labelledby="chooser-title">
		{#if !candidate}
			{#each models as model (model.id)}
				{@const qwen = model.model === 'qwen4-v3-q8'}
				<button type="button" data-option={model.id} onclick={() => choose(model)}>
					{#if qwen}<img src="./yang/qwen.svg" alt="" />{/if}
					<span><b>{qwen ? 'Qwen4' : model.model}</b>
						{#if qwen}<small>35B-A3B · Heretic v3 · Q8</small>{/if}
					</span>
					{#if model.model === selected}<Check size={16} />{/if}
					<ChevronRight size={17} />
				</button>
			{:else}
				<p>No models available. Check the server connection.</p>
			{/each}
			{#if controls?.active}
				<div class="previews" role="group" aria-label="Private previews">
					<div class="preview-heading">
						<LockKeyhole size={13} aria-hidden="true" />
						<b>Private previews</b>
						<small>Owner SSH required</small>
					</div>
					{#each previews as item (item.id)}
						{@const Icon = item.icon}
						<button type="button" data-option={item.id} onclick={() => preview(item.id)}
							title="Open in the private workspace when the owner service is connected">
							<span class="preview-icon" class:moss={item.id === 'moss'}><Icon size={17} aria-hidden="true" /></span>
							<span><b>{item.title}</b><small>{item.hint}</small></span>
							<ChevronRight size={16} aria-hidden="true" />
						</button>
					{/each}
				</div>
			{/if}
		{:else if busy}
			<p>Loading…</p>
		{:else}
			{#each levels as level (level.value)}
				{@const off = level.value === ReasoningEffort.OFF}
				{@const xhigh = level.value === ReasoningEffort.XHIGH}
				<button type="button" data-option={level.value} aria-pressed={!controls?.deep && level.value === effort}
					onclick={() => commit(level)}>
					<ToolIcon kind={off ? 'off' : xhigh ? 'xhigh' : level.value === ReasoningEffort.LOW ? 'low' : 'high'} />
					<b>{xhigh ? 'XHigh' : level.label}</b>
					{#if deployed && xhigh}<small>Default</small>{/if}
					{#if !controls?.deep && level.value === effort}<Check size={16} />{/if}
				</button>
			{/each}
			{#if deployed && controls?.active && !workspace.openCode}
				<button class="research-choice" type="button" data-option="deep" aria-pressed={Boolean(controls.deep)}
					onclick={requestDeep}>
					<ToolIcon kind="deep" />
					<span><b>Deep research</b><small>XHigh · Plan, compare sources and write a report</small></span>
					{#if controls.deep}<Check size={16} />{/if}
					<ChevronRight size={16} />
				</button>
			{/if}
		{/if}
	</div>
	{#if error}<p role="alert">{error}</p>{/if}
	<p class="hint"><kbd>↑</kbd> <kbd>↓</kbd> Move <kbd>Enter</kbd> {candidate ? 'Apply' : 'Next'} <kbd>Esc</kbd> Cancel</p>
</dialog>

<style>
	dialog {margin:auto; width:min(410px,94vw); max-height:88dvh; background:var(--lookup-paper);
		color:inherit; border:1px solid var(--lookup-line); padding:18px; border-radius:18px;
		text-align:left; pointer-events:auto; box-shadow:var(--modal-depth);}
	dialog::backdrop {background:var(--scrim);}
	.top, button {display:flex; align-items:center; gap:10px;}
	.top {font-size:13px; color:var(--lookup-text); margin-bottom:5px; overflow-wrap:anywhere;}
	.top span {flex:1;}
	h2 {font-size:19px; font-weight:600; letter-spacing:-.03em; margin-bottom:16px;}
	button {cursor:pointer; border-radius:10px; padding:6px;}
	button:hover {background:var(--lookup-panel);}
	.options {display:grid; gap:3px;}
	.options button {width:100%; text-align:left; padding:10px; font-size:14px; min-width:0;
		border:1px solid transparent; overflow-wrap:anywhere;}
	.options button > span, .options button > b {flex:1;}
	.previews {display:grid; gap:3px; margin-top:8px; padding-top:12px; border-top:1px solid var(--lookup-line);}
	.preview-heading {display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin:0 10px 5px;
		font-size:13px; color:var(--lookup-text);}
	.preview-heading small {margin-left:auto; font-size:11px;}
	.options button > .preview-icon {display:grid; place-items:center; flex:0 0 29px; height:29px;
		border-radius:8px; color:var(--lookup-ink); background:var(--lookup-accent);}
	.options button > .preview-icon.moss {color:#157356; background:#e0f5ed;}
	:global(.dark) .options button > .preview-icon.moss {color:#8de0bc; background:#183f35;}
	button:focus {outline:1px solid var(--lookup-outline); outline-offset:-1px; background:var(--lookup-accent); color:var(--lookup-ink);}
	.research-choice {margin-top:4px; background:var(--lookup-panel);}
	b {font-weight:530;}
	small {display:block; font-size:12px; color:var(--lookup-text);}
	img {width:29px; height:29px;}
	.hint {font-size:12px; color:var(--lookup-text); margin:16px 0 0; text-align:center;}
	[role="alert"] {font-size:13px; color:var(--lookup-ink);}
	kbd {font:inherit; background:var(--lookup-panel); padding:2px 5px; border:1px solid var(--lookup-line); border-radius:5px;}
	kbd:nth-child(n+3) {margin-left:8px;}
	@media (pointer:coarse) { .hint {display:none;} }
	@media (max-width:390px), (max-height:550px) {
		dialog {padding:14px; overflow-y:auto;}
		h2 {margin-bottom:9px;}
		.options button {padding:8px 6px; gap:8px;}
		.previews {margin-top:5px; padding-top:9px;}
		.preview-heading {margin-inline:6px;}
	}
</style>
