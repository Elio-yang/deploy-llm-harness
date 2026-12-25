<script lang="ts">
	import { SquareTerminal, FileText, FolderOpen, FilePenLine } from '@lucide/svelte';
	import type { AgenticSection } from '#lib/types/index.ts';
	import { conversationsStore } from '#lib/stores/index.ts';
	import { diffs, type workspaceName } from './workspace.svelte';

	let { name, section, streaming }: {
		name: NonNullable<ReturnType<typeof workspaceName>>;
		section: AgenticSection;
		streaming: boolean;
	} = $props();
	const icons = {edit_file:FilePenLine,run_command:SquareTerminal,read_file:FileText,list_files:FolderOpen,write_file:FilePenLine};
	const labels = {edit_file:'Edit file',run_command:'Command',read_file:'Read file',list_files:'Project files',write_file:'Write file'};
	const Icon = $derived(icons[name]);
	function parse(s: string | undefined) {
		try { return s ? JSON.parse(s) : null; } catch { return null; }
	}
	const args = $derived(parse(section.toolArgs));
	const result = $derived(parse(section.toolResult));
	const diff = $derived(section.toolCallId
		? diffs.get(conversationsStore.activeConversation?.id + '|' + section.toolCallId)
		: undefined);
	const label = $derived(result?.error ? String(result.error).replaceAll('_', ' ')
		: result ? (typeof result.exit_code === 'number' ? 'Exit ' + result.exit_code : 'Done')
		: streaming ? 'In progress' : 'Interrupted');
</script>

<details class="workspace-result">
	<summary>
		<Icon size={15} />
		<strong>{labels[name]}</strong>
		<span>{args?.path || args?.command?.toString().split('\n')[0] || '/workspace'}</span>
		{#if diff}<small class="plus">+{diff.added}</small><small class="minus">−{diff.removed}</small>{/if}
		<b class:bad={result?.error || result?.exit_code}>{label}</b>
	</summary>
	<div>
		{#if diff}
			<div class="patch" dir="ltr">
				{#each diff.hunks as hunk}
					<div class="location">{hunk.label}</div>
					{#each hunk.lines as line}
						<div class="row" class:add={line.sign==='+'} class:del={line.sign==='-'}>
							<i>{line.prior ?? ''}</i><i>{line.next ?? ''}</i>
							<i>{line.sign}</i><code>{line.text || ' '}</code>
						</div>
					{/each}
				{/each}
			</div>
		{:else if name === 'edit_file' && typeof args?.old_text === 'string'}
			<div class="patch" dir="ltr">
				{#each args.old_text.split('\n') as text}
					<div class="row fragment del"><i>−</i><code>{text}</code></div>
				{/each}
				{#if args.new_text}
					{#each String(args.new_text).split('\n') as text}
						<div class="row fragment add"><i>+</i><code>{text}</code></div>
					{/each}
				{/if}
			</div>
		{:else if args?.command || args?.content}
			<pre>{args.command || args.content}</pre>
		{/if}
		{#if result?.output}<pre>{result.output}</pre>{/if}
		{#if result?.truncated}<p>Output truncated.</p>{/if}
		{#if result?.rolled_back}<p>Command failed. File changes discarded.</p>{/if}
		{#if Array.isArray(result?.changed) && result.changed.length}<p>Changed files · {result.changed.join(', ')}</p>{/if}
		{#if result?.error}<p>{result.error === 'unsaved_changes' ? 'Save or discard the unsaved file before retrying.' : 'Workspace · ' + label}</p>{/if}
	</div>
</details>

<style>
	details {font-size:13px; border:1px solid var(--lookup-line); border-radius:12px; margin:7px 0; max-width:100%; min-width:0;}
	summary {display:flex; align-items:center; gap:8px; padding:10px 12px; cursor:pointer; border-radius:11px;}
	summary:hover {background:var(--lookup-panel);}
	summary :global(svg), b, strong {flex:none; color:var(--lookup-ink); font-weight:570;}
	span {flex:1; text-overflow:ellipsis; white-space:nowrap; overflow:hidden; color:var(--lookup-text);}
	.patch {font:12px/20px ui-monospace,Menlo,monospace; color:var(--foreground,inherit); margin:0 10px 10px;
		border:1px solid var(--lookup-line); border-radius:8px; overflow:auto; max-height:300px;}
	.location {padding:3px 10px; background:var(--lookup-panel); color:var(--lookup-text);}
	.row {display:grid; grid-template-columns:3.5ch 3.5ch 2.5ch minmax(0,1fr); padding:0 7px; gap:5px;}
	.fragment {grid-template-columns:2ch minmax(0,1fr);}
	code {white-space:pre-wrap; tab-size:4; overflow-wrap:anywhere; font:inherit; background:none; padding:0;}
	i {font-style:normal; color:var(--lookup-text); font-size:11px; text-align:right; user-select:none;}
	small {font:600 12px ui-monospace,monospace;}
	.add {background:#2da44e1c;}
	.del {background:#d73a491b;}
	.plus,.add i:last-of-type {color:#188453;}
	.minus,.del i:last-of-type {color:#cc4a49;}
	.bad {color:#c46043;}
	pre {background:var(--lookup-panel); padding:10px; margin:0 10px 10px; max-height:280px;
		white-space:pre-wrap; overflow:auto; overflow-wrap:anywhere; font:12px/1.5 ui-monospace,monospace; border-radius:8px;}
	p {margin:0 12px 9px;overflow-wrap:anywhere;}
</style>
