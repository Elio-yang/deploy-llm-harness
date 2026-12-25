<script lang="ts">
	import { untrack } from 'svelte';
	import { FolderKanban, X, Maximize2, Minimize2, SquareTerminal } from '@lucide/svelte';
	import { workspace, workspaceOrigin } from './workspace.svelte';
	import { conversationsStore } from '#lib/stores/index.ts';

	let width = $state(480);
	let maximum = $state(750);
	let expanded = $state(false);
	let dragging = $state(false);
	function size(target?: number) {
		maximum = Math.max(340, window.innerWidth - 530);
		width = Math.min(maximum, Math.max(340, Math.round(target ?? width)));
	}
	function resizeKey(event: KeyboardEvent) {
		if (!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)) return;
		event.preventDefault();
		size(event.key === 'Home' ? 340 : event.key === 'End' ? maximum : width + (event.key === 'ArrowLeft' ? 32 : -32));
	}
	let search: HTMLDialogElement;
	$effect(() => {
		const chat = conversationsStore.activeConversation?.id ?? null;
		untrack(() => workspace.select(chat));
	});
	$effect(() => {
		const root = document.documentElement;
		if (!workspace.visible) {
			expanded = false;
			return;
		}
		if (root.classList.contains('term-open')) document.getElementById('yang-hide')?.click();
		untrack(() => size());
		root.classList.add('project-open');
		return () => root.classList.remove('project-open');
	});
	$effect(() => {
		const root = document.documentElement;
		root.style.setProperty('--project-width', width + 'px');
		root.classList.toggle('project-max', expanded && workspace.visible);
		root.classList.toggle('project-resizing', dragging);
	});
	$effect(() => {
		if (workspace.disclosure && !search.open) search.showModal();
		else if (!workspace.disclosure && search.open) search.close();
	});
</script>

<svelte:window onresize={() => size()} onmessage={event => workspace.receive(event)} />

<aside aria-label="Project workspace" class="workspace-panel" hidden={!workspace.visible}>
	<!-- Focusable split panes use a separator with arrow-key resizing. -->
	<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions -->
	<div role="separator"  aria-label="Resize workspace" aria-orientation="vertical"
		class="split" tabindex="0" aria-valuenow={width} aria-valuemin={340} aria-valuemax={maximum}
		onpointerdown={e => {
			if (e.button === 0) { e.currentTarget.setPointerCapture(e.pointerId); dragging = true; }
		}}
		onpointermove={e => { if (dragging) size(window.innerWidth-e.clientX); }}
		onlostpointercapture={() => dragging = false} onkeydown={resizeKey}></div>
	<header>
		<FolderKanban size={17}/>
		<strong>{workspace.openCode ? 'OpenCode' : 'Workspace'}</strong>
		{#if workspace.approval}<small>Review request</small>
		{:else if workspace.running}<small>Running…</small>
		{:else if workspace.connected}<small>{workspace.mode === 'read' ? 'Read only' : workspace.mode === 'ask' ? 'Ask every time' : 'Ask before changes'}</small>{/if}
		<span></span>
		{#if !workspace.approval}
			<button type="button" class="switch" aria-label="Switch to Terminal" title="Switch to Terminal"
				onclick={() => { workspace.close(); document.getElementById('yang-open')?.click(); }}>
				<SquareTerminal size={16}/>
			</button>
		{/if}
		<button type="button" class="size" aria-label={expanded ? 'Restore workspace' : 'Maximize workspace'}
			title={expanded ? 'Restore split view' : 'Maximize workspace'} onclick={() => expanded = !expanded}>
			{#if expanded}<Minimize2 size={16}/>{:else}<Maximize2 size={16}/>{/if}
		</button>
		<button type="button" aria-label="Hide workspace" title={workspace.approval ? 'Cancel and hide' : 'Hide workspace'}
			onclick={() => workspace.close()}><X size={17}/></button>
	</header>
	{#if workspace.mounted}
		<iframe title="Private project" bind:this={workspace.frame}
			src={workspaceOrigin + '/'} referrerpolicy="no-referrer"
			sandbox="allow-same-origin allow-scripts allow-forms allow-downloads"></iframe>
	{:else}
		<section>
			<FolderKanban size={28}/>
			<h2>{workspace.loading ? 'Connecting to workspace…' : 'Connect your private workspace'}</h2>
			{#if !workspace.loading}
				<p>Start the workspace SSH helper from your Mac. Keep the SSH window open, then select Workspace again.</p>
				<p>Use the chat at <b>127.0.0.1:18080</b> with the private workspace forward on <b>18084</b>.</p>
				<p>Chat and Web Search work independently. No files or tools have been shared.</p>
			{/if}
		</section>
	{/if}
</aside>

<dialog bind:this={search} aria-label="Review external search" class="outbound"
	oncancel={(event) => {event.preventDefault(); workspace.decide(false);}}>
	<section>
		<h2>Send this public search?</h2>
		<p>This chat uses project files. Check the proposed lookup for private details before it leaves the workspace.</p>
		<pre>{workspace.disclosure}</pre>
		<footer>
			<button type="button" onclick={() => workspace.decide(false)}>Deny</button>
			<button type="button" class="approve" onclick={() => workspace.decide(true)}>Allow once</button>
		</footer>
	</section>
</dialog>

<style>
	dialog {padding:0; margin:auto; background:var(--lookup-paper); border:1px solid var(--lookup-line);
		color:inherit; width:min(570px,96vw); max-height:94dvh; border-radius:20px; box-shadow:var(--modal-depth);
		text-align:left; pointer-events:auto;}
	dialog::backdrop {background:var(--scrim);}
	.workspace-panel[hidden] {display:none;}
	.workspace-panel {display:flex; flex-direction:column; width:var(--project-width); position:fixed; z-index:40;
		inset:0 0 0 auto; background:var(--lookup-paper); border-left:1px solid var(--lookup-line);}
	.workspace-panel section {overflow:auto; margin:auto; max-width:380px;}
	iframe {width:100%; display:block; border:0; flex:1; min-height:0;}
	header {display:flex; align-items:center; padding:env(safe-area-inset-top) 10px 0 18px; gap:8px;
		height:calc(46px + env(safe-area-inset-top)); font-size:13px; flex:none;
		border-bottom:1px solid var(--lookup-line);}
	header small {color:var(--lookup-ink); font-size:11px; font-weight:550;}
	header span {flex:1;}
	header button {height:28px;width:28px;display:grid;place-items:center;padding:0;border-radius:8px;}
	header strong {font-weight:560;}
	header button {color:var(--tool-fg);}
	header button:hover {color:var(--foreground);}
	.split {position:absolute;left:-5px;inset-block:0;width:9px;cursor:col-resize;touch-action:none;z-index:1;}
	.split::before {display:block;content:'';height:100%;width:3px;margin:auto;}
	.split:hover::before,.split:focus-visible::before,:global(.project-resizing) .split::before {background:var(--accent-solid);}
	:global(.project-resizing) iframe {pointer-events:none;}
	:global(.project-open #yang-terminal) {display:none;}
	:global(.project-max) .workspace-panel {width:100%;z-index:65;}
	:global(.project-max) .split {display:none;}
	@media(min-width:890px) {
		:global(html.project-open:not(.project-max) body) {padding-right:var(--project-width);}
	}
	@media(max-width:889px) {
		.workspace-panel {width:100%;z-index:65;}
		.split, .size {display:none;}
	}
	section {padding:25px;}
	h2 {font-size:21px; line-height:1.2; letter-spacing:-.03em; font-weight:620; margin-top:10px;}
	p {font-size:14px; line-height:1.6; color:var(--lookup-text); margin:10px 0;}
	pre {font-size:13px;white-space:pre-wrap;overflow-wrap:anywhere; background:var(--lookup-panel);padding:12px;border-radius:10px;}
	button {border-radius:10px; padding:9px 13px; font-size:14px; cursor:pointer;}
	button:hover {background:var(--lookup-panel);}
	footer {display:flex; gap:10px; justify-content:flex-end; padding-top:12px;}
	.approve {background:var(--cta);color:var(--cta-fg);}
	.approve:hover {background:var(--cta-hover);}
</style>
