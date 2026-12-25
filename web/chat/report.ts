import type { InferenceClient, InferenceEvent, Message } from '@ggml-org/llama-harness';

// The Qwen template can imitate a previous call as ordinary text when tools
// are omitted. Never parse such text into an action, even on a retry.
const protocol = /(?:<|&lt;)\s*\/?\s*\|?(?:tool[_-]?calls?\b|function\s*=|parameter\s*=|tool[_-]?response\b)|(?:<|&lt;)\s*\/?\s*\|?tool(?:[_-]c(?:a(?:l(?:l)?)?)?)?\s*$/i;

export function containsCall(text: string): boolean {
	return protocol.test(text);
}

// Convert each turn's results to inert, quoted records for the no-tool phases.
// Preserve user attachments, the order of completed answers and the original
// stored messages. Leave tool-call IDs and prior reasoning out of this copy.
export function evidenceHistory(history: Message[]): Message[] {
	const output: Message[] = [];
	let user = -1;
	let evidence: string[] = [];
	function flush() {
		const message = output[user];
		if (message?.role === 'user' && evidence.length) {
			const appendix = '\n\n[Research evidence]\n' + evidence.join('\n');
			output[user] = {
				role: 'user',
				content: typeof message.content === 'string'
					? message.content + appendix
					: [...message.content, { type: 'text', text: appendix }]
			};
		}
		evidence = [];
	}
	for (const message of history) {
		if (message.role === 'tool') {
			if (typeof message.content !== 'string') continue;
			try {
				const record = JSON.parse(message.content);
				if (Array.isArray(record?.results) || typeof record?.workspace === 'string' || typeof record?.error === 'string') {
					// Keep tool-like text inside an excerpt from becoming template markup.
					evidence.push(JSON.stringify(record).replaceAll('<', '\\u003c').replaceAll('>', '\\u003e'));
				}
			} catch { /* Ignore unrelated tool output. */ }
		} else if (message.role === 'assistant') {
			if (message.tool_calls?.length || !message.content) continue;
			if (typeof message.content === 'string' && containsCall(message.content)) continue;
			output.push({ role: 'assistant', content: message.content });
		} else {
			if (message.role === 'user') {
				flush();
				user = output.length;
			}
			output.push(message);
		}
	}
	flush();
	return output;
}

// A partial final answer cannot be retracted once it reaches the chat store.
// Keep the two candidate bodies private until one passes validation. The UI
// still gets live progress and completion IDs so Stop works during either pass.
export async function* writeReport(
	client: InferenceClient,
	makeMessages: (retry: boolean) => Message[],
	signal: AbortSignal | undefined,
	sourceCount: number
): AsyncGenerator<InferenceEvent> {
	for (const retry of [false, true]) {
		signal?.throwIfAborted();
		let text = '';
		let reasoning = '';
		let finish = 'stop';
		let invoked = false;
		for await (const event of client.stream({ messages: makeMessages(retry), signal })) {
			signal?.throwIfAborted();
			switch (event.type) {
				case 'text': text += event.delta; break;
				case 'reasoning': reasoning += event.delta; break;
				case 'finish': finish = event.reason; break;
				case 'tool_calls': invoked ||= event.toolCalls.length > 0; break;
				default: yield event;
			}
		}
		signal?.throwIfAborted();
		if (invoked || finish === 'tool_calls' || finish === 'function_call' || containsCall(text)
			|| !text.trim() || /^READY[.!]?$/i.test(text.trim())) continue;

		if (reasoning && !containsCall(reasoning)) yield { type: 'reasoning', delta: reasoning };
		yield { type: 'text', delta: text };
		yield { type: 'finish', reason: finish };
		return;
	}
	yield {
		type: 'text',
		delta: 'I could not finish the report after two attempts. ' + (sourceCount
			? 'The sources I found are still available in the cards above. You can turn off Web Search and ask me to summarize those sources.'
			: 'I have no usable sources for this question. Try a narrower query.')
	};
	yield { type: 'finish', reason: 'stop' };
}
