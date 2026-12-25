// Standalone browser counterpart of research/server.py. The caller owns the
// approval UI. Only search() may make a request; validate() is always local.
(() => {
    'use strict';
    const LIMIT = 4;
    const MAX_BYTES = 2 * 1024 * 1024;
    const FIELDS = 'id,title,doi,publication_year,authorships,primary_location';
    const DOI = /^10\.\d{4,9}\/[-a-z0-9._;()/:+]+$/i;
    const DOI_URL = /^https?:\/\/(?:dx\.)?doi\.org\//i;
    const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/u;
    class Problem extends Error {}

    function normalizeDOI(value) {
        if (typeof value !== 'string' || value.length > 400) return null;
        if (DOI_URL.test(value)) {
            try {
                value = decodeURIComponent(value.replace(DOI_URL, ''));
            } catch {
                return null;
            }
        }
        if (!DOI.test(value) || value.split('/').some(part => ['', '.', '..'].includes(part))) {
            return null;
        }
        return value;
    }

    function validate(kind, text) {
        if (typeof text !== 'string' || text.length > 400 || HIDDEN.test(text) || !text.trim()) {
            throw new Problem('Enter a single line of public text, up to 400 characters.');
        }
        const query = text.trim();
        if (kind === 'web') return { query, provider: 'Exa' };
        if (kind === 'paper') return { query, provider: 'OpenAlex' };
        if (kind !== 'doi') throw new Problem('Choose web, papers or DOI.');
        const doi = normalizeDOI(query);
        if (!doi) throw new Problem('Enter a DOI or a doi.org link, for example 10.1038/nature14539.');
        const provider = /^10\.48550\/arxiv\./i.test(doi) ? 'OpenAlex' : 'Crossref';
        return { query: doi, provider };
    }

    function clean(value, length = 320) {
        if (typeof value !== 'string') return '';
        return value.replace(/[\p{Cc}\p{Cf}\s]+/gu, ' ').trim().slice(0, length);
    }

    // Return public links for citation rendering, never fetch result URLs.
    function link(value) {
        if (typeof value !== 'string' || value.length > 1200 || HIDDEN.test(value)
            || !/^https?:\/\//i.test(value) || /[\s<>\\]/.test(value)) return null;
        try {
            const url = new URL(value);
            const host = url.hostname.replace(/\.$/, '');
            if (url.username || url.password || !host.includes('.') || /^\d+\.\d+\.\d+\.\d+$/.test(host)
                || /\.(?:local|localhost|internal)$/.test(host)) return null;
            return url.href;
        } catch {
            return null;
        }
    }

    // Only public DNS names are accepted. These are filters, never destinations.
    function site(input) {
        if (typeof input !== 'string') return null;
        const host = input.trim().toLowerCase().replace(/^https?:\/\//, '').replace(/\/$/, '');
        if (!host.includes('.') || host.length > 253 || !/\.[a-z]{2,63}$/.test(host)) return null;
        if (/\.(localhost|local|internal|invalid|test|example|lan|home|onion)$/.test(host)) return null;
        if (host === 'scholar.google.com' || host.endsWith('.scholar.google.com')) return null;
        return host.split('.').every(part => /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/.test(part)) ? host : null;
    }

    function apiQuery(kind, query, provider, sites) {
        if (kind === 'web') {
            const scoped = sites.length > 0;
            const name = scoped ? 'web_search_advanced_exa' : 'web_search_exa';
            const args = { query, numResults: LIMIT };
            if (scoped) Object.assign(args, { includeDomains: sites, textMaxCharacters: 1400 });
            return ['https://mcp.exa.ai/mcp' + (scoped ? '?tools=' + name : ''), {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', Accept: 'application/json, text/event-stream' },
                body: JSON.stringify({
                    jsonrpc: '2.0', id: 1, method: 'tools/call',
                    params: { name, arguments: args }
                })
            }];
        }
        if (kind === 'paper' && provider === 'Crossref') {
            const params = new URLSearchParams({
                'query.bibliographic': query, rows: LIMIT, select: 'DOI,title,author,published,container-title'
            });
            return ['https://api.crossref.org/works?' + params];
        }
        if (kind === 'paper') {
            const params = new URLSearchParams({ search: query, per_page: LIMIT, select: FIELDS });
            return ['https://api.openalex.org/works?' + params];
        }
        if (provider === 'OpenAlex') {
            return ['https://api.openalex.org/works/https://doi.org/' + encodeURI(query) + '?select=' + FIELDS];
        }
        return ['https://api.crossref.org/works/' + encodeURIComponent(query)];
    }

    function eventData(frame) {
        const data = frame.split(/\r?\n/).filter(line => line.startsWith('data:'))
            .map(line => line.slice(5).trimStart()).join('\n');
        if (!data || data === '[DONE]') return null;
        const packet = JSON.parse(data);
        return packet?.id === 1 ? packet : null;
    }

    async function readReply(response, provider) {
        if (!response.ok) {
            if (response.status === 429) throw new Problem(provider + ' is rate limited. Try again later.');
            if (response.status === 404) throw new Problem('No matching record found.');
            throw new Problem(provider + ' is unavailable (HTTP ' + response.status + ').');
        }
        const sse = response.headers.get('Content-Type')?.startsWith('text/event-stream');
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let size = 0, buffer = '';
        try {
            while (true) {
                const { done, value } = await reader.read();
                size += value?.byteLength || 0;
                if (size > MAX_BYTES) throw new Problem(provider + ' returned too much data. Refine the query.');
                buffer += decoder.decode(value, { stream: !done });
                if (sse) {
                    const frames = buffer.split(/\r?\n\r?\n/);
                    buffer = done ? '' : frames.pop();
                    for (const frame of frames) {
                        const packet = eventData(frame);
                        if (packet) return packet;
                    }
                }
                if (done) break;
            }
            return JSON.parse(buffer);
        } finally {
            reader.cancel().catch(() => {});
        }
    }

    function pages(reply, sites) {
        if (reply.id !== 1 || reply.error || reply.result?.isError || !Array.isArray(reply.result?.content)) {
            throw new Problem('Exa could not complete this search. Try again later.');
        }
        const results = [];
        for (const item of reply.result.content) {
            if (item.type !== 'text' || typeof item.text !== 'string') continue;
            if (sites.length) {
                // The advanced endpoint returns JSON inside MCP text. Enforce scope
                // again here so neither snippets nor links from other hosts reach Qwen.
                const records = JSON.parse(item.text)?.results;
                if (!Array.isArray(records)) continue;
                for (const record of records) {
                    const url = link(record?.url);
                    if (!url || results.some(r => r.url === url)) continue;
                    const host = new URL(url).hostname.toLowerCase();
                    if (!sites.some(domain => host === domain || host.endsWith('.' + domain))) continue;
                    const title = clean(record.title) || clean(record.text?.split?.('\n')[0]) || host;
                    const snippet = clean(record.text, 450);
                    const year = Number(String(record.publishedDate).match(/^(\d{4})-/)?.[1]) || undefined;
                    results.push({ title, url, snippet, year });
                    if (results.length === LIMIT) return results;
                }
                continue;
            }
            for (const block of item.text.split(/^Title: +/m).slice(1)) {
                const title = clean(block.split('\n', 1)[0]);
                const url = link(block.match(/^URL: +(\S+)/m)?.[1]);
                if (!title || !url || results.some(r => r.url === url)) continue;
                const snippet = clean(block.split(/^(?:Highlights|Text|Summary): */m, 2)[1], 450);
                const year = Number(block.match(/^Published: +(\d{4})\b/m)?.[1]) || undefined;
                results.push({ title, url, snippet, year });
                if (results.length === LIMIT) return results;
            }
        }
        return results;
    }

    function citation(work, crossref, requestedDOI) {
        if (!work || typeof work !== 'object') return null;
        const title = clean(crossref ? work.title?.[0] : work.title);
        const year = crossref ? work.published?.['date-parts']?.[0]?.[0] : work.publication_year;
        const venue = clean(crossref ? work['container-title']?.[0] : work.primary_location?.source?.display_name);
        const id = requestedDOI || normalizeDOI(crossref ? work.DOI : work.doi);
        const doi = id ? 'https://doi.org/' + id : undefined;
        const url = crossref ? doi : link(work.primary_location?.landing_page_url) || doi || link(work.id);
        if (!title || !url) return null;
        const names = crossref ? work.author : work.authorships;
        const authors = (Array.isArray(names) ? names : []).slice(0, 8).map(a => clean(crossref
            ? a?.name || [a?.given, a?.family].filter(Boolean).join(' ')
            : a?.author?.display_name, 100)).filter(Boolean);
        return { title, url, doi, authors, venue, year: Number.isInteger(year) ? year : undefined };
    }

    async function search(kind, text, signal, sites = []) {
        if (!Array.isArray(sites) || sites.length > 12 || sites.some(s => !s || site(s) !== s)) {
            throw new Problem('Invalid website filter.');
        }
        let { query, provider } = validate(kind, text);
        if (signal?.aborted) throw new DOMException('Search cancelled.', 'AbortError');
        const controller = new AbortController();
        const abort = () => controller.abort();
        signal?.addEventListener('abort', abort, { once: true });
        const timer = setTimeout(abort, 15000);
        try {
            const request = () => {
                controller.signal.throwIfAborted();
                const [url, options] = apiQuery(kind, query, provider, sites);
                return fetch(url, {
                    ...options, signal: controller.signal, mode: 'cors', credentials: 'omit',
                    redirect: 'error', cache: 'no-store', referrerPolicy: 'no-referrer'
                });
            };
            let response = await request();
            // Both attempts share the same timeout and cancellation signal.
            if (kind === 'paper' && (response.status === 429 || response.status >= 500)) {
                response.body?.cancel().catch(() => {});
                provider = 'Crossref';
                response = await request();
            }
            const data = await readReply(response, provider);
            if (controller.signal.aborted) throw new Error();
            let results;
            if (kind === 'web') results = pages(data, sites);
            else if (kind === 'paper') {
                const crossref = provider === 'Crossref';
                const works = crossref ? data.message.items : data.results;
                results = works.slice(0, LIMIT).map(w => citation(w, crossref)).filter(Boolean);
            }
            else results = [citation(provider === 'Crossref' ? data.message : data, provider === 'Crossref', query)].filter(Boolean);
            if (!results.length) throw new Problem('No matching sources found. Try another query.');
            return { provider, results };
        } catch (error) {
            if (signal?.aborted) throw new DOMException('Search cancelled.', 'AbortError');
            if (controller.signal.aborted) throw new Problem(provider + ' timed out. Please retry.');
            if (error instanceof Problem) throw error;
            throw new Problem('Could not read results from ' + provider + '. Please try again.');
        } finally {
            clearTimeout(timer);
            signal?.removeEventListener('abort', abort);
            abort();
        }
    }

    window.YangLookups = Object.freeze({ validate, search, site });
})();
