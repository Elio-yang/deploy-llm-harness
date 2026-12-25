import type { InferenceClient, Message } from '@ggml-org/llama-harness';

export interface Step {
	waiting?: boolean;
	cancelled?: boolean;
	error?: string;
	answer?: string;
	call?: { id: string; name: string; args: Record<string,string> };
}
interface Action {
	action: 'start' | 'poll' | 'reply';
	prompt?: string;
	effort?: string;
	call?: string;
	result?: object;
}
type Request = (action: Action, signal: AbortSignal) => Promise<Step>;

function prompt(messages: Message[]) {
	const last = [...messages].reverse().find(m => m.role==='user');
	if (!last || last.role !== 'user') throw new Error('OpenCode needs a text request.');
	const text = typeof last.content === 'string' ? last.content
		: last.content.map(part => part.type === 'text' ? part.text : '').join('\n');
	if (!text.trim()) throw new Error('Send text to OpenCode. Add files through Workspace.');
	if (new TextEncoder().encode(text).length > 65536) throw new Error('Keep each OpenCode request under 64 KiB.');
	return text;
}

// OpenCode plans and consumes the MCP results. Adapt its requests to the
// existing llama.cpp tool-event stream so the same review UI and Stop work.
export function openCodeClient(request:Request, grant:AbortSignal, effort:string): InferenceClient {
	let pending = '';
	return {
		async *stream({messages,signal,tools}) {
			const active = signal ? AbortSignal.any([grant,signal]) : grant;
			active.throwIfAborted();
			let action: Action;
			if (!pending) {
				action = {action:'start',prompt:prompt(messages),effort};
			} else {
				const result = messages.at(-1);
				if (result?.role!=='tool' || result.tool_call_id!==pending || typeof result.content!=='string')
					throw new Error('Missing OpenCode tool result. Start a new request.');
				const data = JSON.parse(result.content);
				const {output,exit_code,truncated,changed,rolled_back,error} = data;
				action = {action:'reply',call:pending,
					result:error ? {error} : {output,exit_code,truncated,changed,rolled_back}};
			}
			for (;;) {
				active.throwIfAborted();
				const step = await request(action,active);
				active.throwIfAborted();
				if (step.waiting) {
					await new Promise(resolve => setTimeout(resolve,450));
					action = {action:'poll'};
					continue;
				}
				if (step.call && tools?.some(tool => tool.function.name === step.call?.name)) {
					pending = step.call.id;
					yield {type:'tool_calls',toolCalls:[{type:'function',id:pending,
						function:{name:step.call.name,arguments:JSON.stringify(step.call.args)}}]};
					yield {type:'finish',reason:'tool_calls'};
					return;
				}
				if (typeof step.answer === 'string' && step.answer.trim()) {
					yield {type:'text',delta:step.answer};
					yield {type:'finish',reason:'stop'};
					return;
				}
				if (step.cancelled) throw new DOMException('OpenCode stopped','AbortError');
				const reason = (step.error ?? 'invalid reply').replaceAll('_',' ');
				throw new Error('OpenCode: ' + reason + '. Check the workspace connection and retry.');
			}
		}
	};
}
