<script lang="ts">
	import ToolIcon from './ToolIcon.svelte';
	import { conversationsStore, deviceStore } from '#lib/stores/index.ts';
	import ChatFormActionReasoning from '#lib/components/app/chat/ChatForm/ChatFormActions/ChatFormActionReasoning.svelte';
	import { onMount } from 'svelte';
	import { useControls } from './controls';
	import { groups } from './websites';
	import { workspace } from './workspace.svelte';
	import { FolderOpen, ChevronDown } from '@lucide/svelte';
	import { methods, choices, type Method } from './research';
	import { access, allow, type Policy } from './access.svelte';

	const controls = useControls();
	onMount(() => {
		if (!controls) return;
		controls.requestDeep = () => configure(true);
		return () => { controls.requestDeep = undefined; };
	});
	const prefs = conversationsStore.preferences;
	const id = $derived(conversationsStore.activeConversation?.id);
	const current = $derived(id ? access(id)?.policy : prefs.pendingResearch);
	const enabled = $derived(Boolean(current));
	const firstGroup = Object.keys(groups)[0];
	let group = $state(firstGroup);
	const providers = { web: 'Exa', paper: 'OpenAlex or Crossref', doi: 'Crossref or OpenAlex' };
	let dialog: HTMLDialogElement;
	let owner: string | undefined;
	let tools = $state<Method[]>([]);
	let deep = $state(false);
	let fullText = $state(true);
	const mode = $derived(!current ? 'off' : current.deep === true ? 'deep' : 'standard');
	const modeLabel = $derived(enabled ? 'On' : 'Off');
	let sites = $state<string[]>([]);
	let address = $state('');
	let showSites = $state(false);
	let error = $state('');
	const web = $derived(tools.includes('web'));

	function apply(policy: Policy | null) {
		if (id) allow(id, policy);
		else prefs.pendingResearch = policy;
	}

	function configure(forceDeep = false) {
		owner = id;
		group = firstGroup;
		deep = forceDeep || current?.deep === true;
		fullText = current?.deep ? current.fullText === true : true;
		tools = [...(current?.tools ?? choices)];
		sites = [...(current?.sites ?? [])];
		address = error = '';
		showSites = sites.length > 0;
		dialog.showModal();
		dialog.scrollTop = 0;
	}

	function changeSite(site: string) {
		error = '';
		if (sites.includes(site)) sites = sites.filter(s => s !== site);
		else if (sites.length < 12) sites = [...sites, site];
		else error = 'Choose up to 12 websites.';
	}

	function addSite() {
		const site = window.YangLookups.site(address);
		if (!site) {
			error = address.toLowerCase().includes('scholar.google.')
				? 'Open Google Scholar from the sources for a paper or DOI.'
				: 'Enter a public domain such as docs.python.org, without a path.';
			return false;
		}
		error = '';
		if (!sites.includes(site)) changeSite(site);
		if (error) return false;
		address = '';
		return true;
	}

	function save() {
		if (web && address.trim() && !addSite()) { showSites = true; return; }
		if (id === owner && tools.length) apply({
			deep, fullText: deep && fullText, resumeStandard: deep && Boolean(current && (!current.deep || current.resumeStandard)),
			tools: [...tools], sites: web ? [...sites] : []
		});
		dialog.close();
	}
</script>

<div class="research-bar">
	<button type="button" class="search-toggle" aria-pressed={enabled} disabled={workspace.openCode} data-mode={mode} aria-label="Web Search" aria-haspopup="dialog"
		title={workspace.openCode ? 'Disconnect OpenCode to use research' : 'Web Search · ' + modeLabel + ' · Configure tools and websites for this chat'} onclick={() => configure()}>
		<ToolIcon kind="web" />
		<span class="label">Web Search</span>
		<span class="mode">{modeLabel}</span>
		<ChevronDown size={13} aria-hidden="true" />
	</button>
	<button type="button" class="project" aria-label="Workspace" aria-expanded={workspace.visible}
		class:linked={workspace.connected} title={workspace.connected ? 'Manage connected project' : 'Open a private project workspace'}
		onclick={() => controls?.openWorkspace()}>
		<FolderOpen size={16}/>
		<span>{workspace.running ? 'Working…' : workspace.openCode ? (workspace.working ? 'OpenCode…' : 'OpenCode') : 'Workspace'}</span>
		{#if workspace.connected}<i aria-hidden="true"></i>{/if}
	</button>
	{#if deviceStore.isMobile}
		<ChatFormActionReasoning />
	{/if}
</div>

<dialog bind:this={dialog} aria-labelledby="research-heading">
	<h2 id="research-heading">Web Search</h2>
	<p>Choose how Qwen researches answers in this chat.</p>
	<div class="depth" role="group" aria-label="Research depth">
		<button type="button" aria-pressed={!deep} onclick={() => deep = false}>Standard</button>
		<button type="button" aria-pressed={deep} onclick={() => deep = true}>Deep research</button>
	</div>
	<p class="explain">{deep
		? 'Use XHigh to plan, search in rounds, check gaps and write a sourced report. Up to 12 lookups. This can take several minutes.'
		: 'Search when needed while answering. Up to 5 lookups per response.'}</p>
	{#if deep}
		<div class="reading">
			<button type="button" role="switch" aria-checked={fullText} aria-label="Read full text"
				onclick={() => fullText = !fullText}>
				<ToolIcon kind="paper" />
				Read full text
				<span class="track" aria-hidden="true"></span>
			</button>
			{#if fullText}
				<p>Open public pages and PDFs, then cite selected passages by section or page. Up to 8 reads. Requires the SSH forward on port 18083.</p>
			{:else}
				<p>Use only search excerpts and publication records.</p>
			{/if}
		</div>
	{/if}
	<div class="directory">
		{#each choices as kind}
			<label>
				<input type="checkbox" value={kind} bind:group={tools} />
				<ToolIcon kind={kind} />
				<strong>{methods[kind].title}</strong>
				<span>{providers[kind]}</span>
			</label>
		{/each}
	</div>
	{#if web}
		<details bind:open={showSites}>
			<summary>Choose websites <span>{sites.length ? sites.length + ' selected' : 'All websites'}</span></summary>
			<p>Applies to Web only. Choose up to 12 domains across categories. Subdomains are included.</p>
			<div class="filters">
				<select aria-label="Website category" bind:value={group}>
					{#each Object.keys(groups) as name}<option value={name}>{name}</option>{/each}
				</select>
				<button type="button" aria-pressed={sites.length === 0}
					onclick={() => { sites = []; address = error = ''; }}>All websites</button>
			</div>
			<div class="sites">
				{#each [...new Set([...Object.keys(groups[group]), ...sites])] as site (site)}
					<button type="button" title={site} aria-pressed={sites.includes(site)}
						onclick={() => changeSite(site)}>{groups[group][site] ?? site}</button>
				{/each}
			</div>
			<div class="add">
				<input type="url" placeholder="docs.example.org" aria-label="Add a website" maxlength="264"
					autocomplete="off" autocapitalize="none" spellcheck="false" bind:value={address}
					oninput={() => error = ''} onkeydown={(e) => {
						if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); addSite(); }
					}} />
				<button type="button" onclick={addSite}>Add</button>
			</div>
			{#if error}<p role="alert">{error}</p>{/if}
		</details>
	{/if}
	{#if !tools.length}<p role="alert">Choose at least one tool.</p>{/if}
	{#if deep && fullText}
		<p>The GH200 reader sends public searches to providers and opens selected results. If disconnected, your browser searches directly using excerpts only. Queries may include chat details. Keep this off for sensitive work.</p>
	{:else}
		<p>Your browser automatically sends Qwen’s queries to the selected providers. Queries can include details from your chat or files. Keep research off for sensitive work.</p>
	{/if}
	<p class="hint">Google Search and Google Scholar open only when you click their links in the sources.</p>
	<div class="actions">
		{#if enabled}
			<button type="button" class="turn-off" onclick={() => { if (id === owner) apply(null); dialog.close(); }}>Turn off</button>
		{/if}
		<button type="button" onclick={() => dialog.close()}>Cancel</button>
		<button type="button" class="approve" onclick={save} disabled={!tools.length}>
			{enabled ? 'Save changes' : 'Enable for this chat'}
		</button>
	</div>
</dialog>
<style>
	.research-bar, button, .actions, .directory > label {
		display:flex; align-items:center;
	}
	.research-bar {gap:3px; font-size:13px; white-space:nowrap;}
	button {cursor:pointer; padding:8px 12px; border-radius:10px; font-size:14px; font-weight:500;}
	button:focus-visible {outline:2px solid var(--accent-solid); outline-offset:1px;}
	button:hover {background:var(--lookup-panel);}
	.research-bar button {font-size:13px; font-weight:480; color:var(--tool-fg); min-height:32px; padding:5px 8px; gap:6px; border-radius:9px;}
	.search-toggle[data-mode="off"] .mode {display:none;}
	.research-bar button:hover {color:var(--foreground); background:var(--lookup-panel);}
	.research-bar :global(.lucide) {stroke-width:1.75;}
	.search-toggle:not([data-mode="off"]) {color:var(--lookup-ink); background:var(--lookup-accent); }
	.mode {font-size:12px; font-weight:500; opacity:.85;}
	.depth {display:grid; grid-template-columns:1fr 1fr; padding:4px; gap:4px; background:var(--lookup-panel); border-radius:12px;}
	.depth button {justify-content:center; font-size:13px; padding:8px 4px; color:var(--lookup-text); border:1px solid transparent;}
	.depth button[aria-pressed="true"] {background:var(--lookup-paper); color:var(--lookup-ink); }
	.explain {font-size:13px;}
	.turn-off {color:var(--lookup-ink); margin-right:auto;}
	dialog {color:inherit; background:var(--lookup-paper); margin:auto; border-radius:18px;
		border:1px solid var(--lookup-line); box-shadow:var(--modal-depth);
		width:min(466px,94vw); max-height:92dvh; padding:clamp(16px,4vw,24px); text-align:left; pointer-events:auto;}
	dialog::backdrop {background:var(--scrim);}
	h2 {font-size:19px; font-weight:600; letter-spacing:-.03em; line-height:1.25;}
	p {font-size:14px; line-height:1.5; margin:10px 0; color:var(--lookup-text);}
	.directory {background:var(--lookup-panel); padding:8px 14px; margin:16px 0; border-radius:12px;}
	.directory > label {gap:9px; font-size:13px; padding:5px 0;}
	.directory span:last-child {margin-left:auto; color:var(--lookup-text);}
	.actions {justify-content:flex-end; position:sticky; bottom:-1px; background:var(--lookup-paper); padding-top:10px; gap:6px;}
	.approve {color:var(--cta-fg); background:var(--cta);}
	.approve:hover {background:var(--cta-hover);}
	@container (width < 700px) {
		.research-bar {gap:4px;}
	}
	@container (width < 462px) {
		.research-bar .search-toggle {padding:6px 7px; gap:5px;}
		.label {display:none;}
	}
	@container (width < 390px) {
		.search-toggle > :global(svg) {display:none;}
		.research-bar .search-toggle {padding-inline:5px;}
		.actions button {font-size:12px; padding-inline:7px;}
	}
	@container (width < 349px) {
		.research-bar :global(.effort-name) {display:none;}
	}
	.directory > label {cursor:pointer; min-height:32px;}
	.directory input {accent-color:var(--accent-solid); width:15px; height:15px;}
	.directory label:has(input:not(:checked)) {opacity:.68;}
	details {padding:10px 12px; border:1px solid var(--lookup-line); border-radius:12px;}
	summary {font-size:14px; cursor:pointer; font-weight:550;}
	summary span {float:right; font-size:12px; color:var(--lookup-text); font-weight:400;}
	.filters {display:flex; gap:6px; align-items:center; margin-bottom:10px;}
	.filters select {cursor:pointer; font-size:13px; border:1px solid var(--lookup-line); background:var(--lookup-paper); color:inherit;
		min-width:0; height:32px; flex:1; border-radius:9px; padding:3px 5px;}
	.filters button {white-space:nowrap;}
	.filters button[aria-pressed="true"] {color:var(--lookup-ink);background:var(--lookup-accent);}
	.sites, .add {display:flex; gap:6px;}
	.sites {flex-wrap:wrap;}
	.sites button, .filters button, .add button {border:1px solid var(--lookup-line); font-size:12px; padding:6px 9px; font-weight:500; overflow-wrap:anywhere; min-width:0;}
	.sites button[aria-pressed="true"] {background:var(--lookup-accent); color:var(--lookup-ink); border-color:var(--lookup-outline);}
	.add {margin-top:10px;}
	.add input {flex:1; min-width:0; padding:7px 10px; border:1px solid var(--lookup-line); border-radius:10px; font-size:16px;}
	.add button {padding-inline:14px; background:var(--lookup-panel);}
	.hint, details p {font-size:12px;}
	[role="alert"] {color:var(--lookup-ink); font-weight:550;}
	button:disabled {opacity:.5; cursor:default;}
	@container (width < 462px) {
		.research-bar {gap:0;}
		.directory > label {gap:5px; font-size:12px;}
		.directory {padding-inline:8px;}
	}
	.reading {padding:10px 13px; border:1px solid var(--lookup-outline); border-radius:12px;}
	.reading button {display:flex; width:100%; padding:0; gap:7px; align-items:center; font-size:14px; color:var(--lookup-ink);}
	.reading p {margin:5px 0 0; font-size:12px;}
	.track {padding:3px; margin-left:auto; width:32px; display:flex; border-radius:12px; background:var(--lookup-track);}
	.track::before {content:''; width:13px; height:13px; background:white; border-radius:50%;}
	[aria-checked="true"] .track {background:var(--accent-solid); justify-content:end;}
	.project {position:relative;}
	.research-bar .project.linked, .research-bar .project[aria-expanded="true"] {color:var(--lookup-ink); background:var(--lookup-accent); }
	.project i {background:#229b70; width:7px; height:7px; border-radius:50%;}
	@container (width < 605px) {
		.research-bar .project {padding:6px;}
		.project span {display:none;}
		.project i {position:absolute;top:2px;right:1px;}
	}
	@container (width < 370px) {
		.search-toggle .mode {display:none;}
		.search-toggle {width:30px;justify-content:center;}
		.project {margin-inline:2px;}
	}
</style>
