import type { OpenAIToolDefinition } from '#lib/types/index.ts';
import type { Method, Source, Research } from './research';

export interface Passage { locator: string; text: string; url: string }
export interface Reading {
	status: string;
	format?: 'html' | 'pdf';
	url?: string;
	passages?: Passage[];
	pages?: number;
	characters?: number;
	partial?: boolean;
}

export const readTool: OpenAIToolDefinition = {
	type: 'function',
	function: {
		name: 'read_source',
		description: 'Read an additional search result, or select passages about a different detail. Use only a source_id actually returned in THIS run. Supply short public topic keywords in focus. Avoid repeating passages you already have. Never supply a URL.',
		parameters: {
			type: 'object', additionalProperties: false, required: ['source_id'],
			properties: {
				source_id: { type: 'string', description: 'Result ID such as S3' },
				focus: { type: 'string', maxLength: 400, description: 'Topic or terms to locate in the document' }
			}
		}
	}
};

export const maxReads = 8;
const origin = 'http://127.0.0.1:18083';
type Discovery = { provider: string; results: (Source & {ticket?: string})[] };
type RecordRef = { source: Source; ticket?: string; sites: string[]; focus: string; provider: string };

async function request<T>(path: '/search' | '/read' | '/ready', signal: AbortSignal, body?: object): Promise<T> {
	signal.throwIfAborted();
	const timeout = AbortSignal.timeout(path === '/ready' ? 2500 : path === '/search' ? 18000 : 28000);
	const response = await fetch(origin + path, {
		method: body ? 'POST' : 'GET',
		headers: body ? { 'Content-Type': 'application/json', 'X-Qwen-Reader': '1' } : {},
		body: body ? JSON.stringify(body) : undefined,
		signal: AbortSignal.any([signal, timeout]), credentials: 'omit', cache: 'no-store',
		mode: 'cors', referrerPolicy: 'no-referrer', redirect: 'error'
	});
	if (!response.ok) throw new Error('Reader unavailable.');
	const data = await response.json();
	signal.throwIfAborted();
	return data;
}

function allowed(value: string, sites: string[]) {
	try {
		const url = new URL(value);
		return url.protocol === 'https:' && !url.port && !url.username && !url.password &&
			(!sites.length || sites.some(site => url.hostname === site || url.hostname.endsWith('.' + site)));
	} catch { return false; }
}

// Only the session-local map holds signed tickets. The model, chat database and
// source cards receive ordinary source IDs and bounded text, never a ticket.
export class Reader {
	private catalog = new Map<string, RecordRef>();
	private byURL = new Map<string, string>();
	private requests = new Map<string, Promise<Reading>>();
	private available?: boolean;
	private changed: (count: number, pending: number, successful: number) => void;
	private pending = 0;
	private successful = 0;

	constructor(changed: (count: number, pending: number, successful: number) => void) {
		this.changed = changed;
	}

	private async read(ref: RecordRef, focus: string, signal: AbortSignal): Promise<Reading> {
		if (!ref.ticket) return { status: 'unavailable' };
		const key = ref.source.source_id + ':' + focus.trim().toLowerCase().replace(/\s+/g, ' ');
		const prior = this.requests.get(key);
		if (prior) return prior;
		if (this.requests.size >= maxReads) return { status: 'limit' };
		const task = this.load(ref, focus, signal);
		this.requests.set(key, task);
		this.changed(this.requests.size, ++this.pending, this.successful);
		return task;
	}

	private async load(ref: RecordRef, focus: string, signal: AbortSignal): Promise<Reading> {
		try {
			const payload = await request<Reading & {error?: string}>('/read', signal, { ticket: ref.ticket, focus });
			if (!['abstract','read'].includes(payload.status)) return { status: payload.status || payload.error || 'unavailable' };
			const { status, format, url, pages, characters, partial } = payload;
			if (!url || !allowed(url, ref.sites) || !Array.isArray(payload.passages)) return {status:'blocked'};
			const passages = payload.passages.filter(p => p && typeof p.text === 'string' &&
				typeof p.locator === 'string' && allowed(p.url, ref.sites) &&
				p.url.split('#')[0] === url.split('#')[0]).slice(0,5).map(p => ({
					locator: p.locator.slice(0,240), text: p.text.slice(0,1200), url: p.url
				}));
			if (!passages.length) return {status:'unavailable'};
			if (status === 'read') this.successful++;
			return { status, format, url, pages, characters, partial, passages };
		} catch {
			signal.throwIfAborted();
			return {status:'unavailable'};
		} finally {
			this.changed(this.requests.size, --this.pending, this.successful);
		}
	}

	async lookup(kind: Method, query: string, focus: string, sites: string[], signal: AbortSignal): Promise<Research> {
		if (this.available === undefined) {
			try {
				this.available = (await request<{reader:number}>('/ready',signal)).reader === 1;
			} catch {
				signal.throwIfAborted();
				this.available = false;
			}
		}
		if (!this.available) {
			const fallback = await window.YangLookups.search(kind, query, signal, sites);
			return { query, ...fallback, notice: 'Full text unavailable. Connect the reader on port 18083. Only search results were returned.' };
		}
		const data = await request<Discovery & {error?: string}>('/search',signal,{kind,query,sites});
		if (!Array.isArray(data.results)) {
			if (data.error === 'no_results') throw new Error('No matching records.');
			if (data.error === 'rate_limited') throw new Error('Search provider rate limited. Try later.');
			throw new Error('Search provider unavailable. No documents retrieved.');
		}
		const results: Source[] = [];
		for (const row of data.results.slice(0,4)) {
			if (!allowed(row.url, sites)) continue;
			const {ticket, title, url, year, authors, doi, venue, snippet} = row;
			const key = (doi || url).split('#')[0];
			let id = this.byURL.get(key);
			if (!id) {
				id = 'S' + (this.catalog.size + 1);
				this.byURL.set(key,id);
				this.catalog.set(id, {
					source:{source_id:id,title,url,year,authors,doi,venue,snippet}, ticket, sites, focus, provider:data.provider
				});
			}
			results.push({...this.catalog.get(id)!.source});
		}
		if (!results.length) throw new Error('No eligible sources.');
		await Promise.all(results.slice(0,2).map(async item => {
			item.reading = await this.read(this.catalog.get(item.source_id!)!,focus,signal);
		}));
		signal.throwIfAborted();
		return { provider:data.provider, query, results };
	}

	async follow(id: string, focus: string, signal: AbortSignal): Promise<Research> {
		const ref = this.catalog.get(id);
		if (!ref) throw new Error('Unknown source. Use a source_id from this research run.');
		const query = focus || ref.focus;
		const reading = await this.read(ref,query,signal);
		signal.throwIfAborted();
		return {provider:ref.provider, query, results:[{...ref.source,reading}]};
	}
}
