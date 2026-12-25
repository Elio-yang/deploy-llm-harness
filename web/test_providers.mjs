// Run with node --test web/test_providers.mjs (Node 20+, no network access).
import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.window = {};
const requests = [];
let respond;
globalThis.fetch = (url, options) => {
    requests.push({ url, options });
    assert.equal(options.referrerPolicy, 'no-referrer');
    assert.equal(options.credentials, 'omit');
    assert.equal(options.cache, 'no-store');
    assert.equal(options.redirect, 'error');
    assert.equal(options.mode, 'cors');
    return respond(url, options);
};
await import('./providers.js');
const { validate, search } = window.YangLookups;

test('loading and reviewing a request are local', () => {
    assert(Object.isFrozen(window.YangLookups));
    assert.deepEqual(validate('web', '  cat fact  '), { query: 'cat fact', provider: 'Exa' });
    assert.deepEqual(validate('paper', 'paper'), { query: 'paper', provider: 'OpenAlex' });
    assert.deepEqual(validate('doi', 'https://doi.org/10.1038%2Fnature14539'),
        { query: '10.1038/nature14539', provider: 'Crossref' });
    assert.equal(validate('doi', '10.48550/arXiv.1706.03762').provider, 'OpenAlex');
    assert.equal(requests.length, 0);
});

test('no request on bad input, arbitrary destinations or prior cancellation', async () => {
    const start = requests.length;
    for (const [kind, query] of [
        ['unknown', 'foo'], ['web', ''], ['web', 'a\nb'], ['web', 'a\u202Ename'],
        ['paper', 'x'.repeat(401)], ['paper', { query: 'test' }], ['doi', 'foo/bar'],
        ['doi', 'https://doi.org.evil.org/10.1038/a'], ['doi', 'https://doi.org/10.1038/%2E./foo'],
        ['doi', 'https://doi.org/10.1038/a?more=b'], ['doi', 'https://doi.org/10.1038/%ZZ'],
        ['doi', '10.1038/../../bar'], ['doi', '10.1038/x//y'], ['doi', '10.1038/a%00']
    ]) {
        assert.throws(() => validate(kind, query));
        await assert.rejects(search(kind, query));
    }
    await assert.rejects(search('web', 'synthetic', AbortSignal.abort()), { name: 'AbortError' });
    assert.equal(requests.length, start);
});

function exaResult(text) {
    return { id: 1, jsonrpc: '2.0', result: { content: [{ type: 'text', text }] } };
}

test('web query sends only reviewed text, handles split SSE and discards invalid URLs', async () => {
    const block = ['javascript:alert(1)', 'http://127.1', 'https://[::1]', 'https://a:b@example.org/',
                   'http://localhost', 'https://user.example.org/path', 'https://user.example.org/path']
        .map(url => 'Title: Document\nURL: ' + url + '\nPublished: 2021-02-03\nHighlights:\n' + 'x'.repeat(800))
        .join('\n');
    const packet = JSON.stringify(exaResult(block));
    const chunks = ['event: heartbeat\r\ndata: {"id":9}\r\n\r\n', 'event: message\r\ndata:',
        packet.slice(0, 25), packet.slice(25), '\r\n', '\r\n'];
    let cancelled = false;
    respond = () => new Response(new ReadableStream({
        start(controller) {
            for (const chunk of chunks) controller.enqueue(new TextEncoder().encode(chunk));
        },
        cancel() { cancelled = true; }
    }), { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
    const { provider, results } = await search('web', ' some docs ');
    const { url, options } = requests.at(-1);
    assert.equal(provider, 'Exa');
    assert.equal(url, 'https://mcp.exa.ai/mcp');
    assert.deepEqual(JSON.parse(options.body), {
        jsonrpc: '2.0', method: 'tools/call', id: 1,
        params: { name: 'web_search_exa', arguments: { query: 'some docs', numResults: 4 } }
    });
    assert.deepEqual(results, [{ title: 'Document', url: 'https://user.example.org/path',
                                 snippet: 'x'.repeat(450), year: 2021 }]);
    assert(cancelled);
});

test('JSON web results are bounded', async () => {
    respond = () => Response.json(exaResult(Array.from({ length: 8 }, (_, i) =>
        'Title: Document\nURL: https://example.org/' + i).join('\n')));
    assert.equal((await search('web', 'docs')).results.length, 4);
});

const work = {
    title: 'The paper', publication_year: 2017, doi: 'https://doi.org/10.48550/arXiv.1706.03762',
    id: 'https://openalex.org/W123', primary_location: { landing_page_url: 'javascript:x' },
    authorships: [{ author: { display_name: 'A. Author' } }]
};

test('OpenAlex URL-encodes query and uses a validated DOI for citation fallback', async () => {
    respond = () => Response.json({ results: [null, work] });
    const { provider, results } = await search('paper', 'graphs & trees #1');
    const url = new URL(requests.at(-1).url);
    assert.equal(url.origin, 'https://api.openalex.org');
    assert.deepEqual([...url.searchParams.keys()], ['search', 'per_page', 'select']);
    assert.equal(url.searchParams.get('search'), 'graphs & trees #1');
    assert.equal(provider, 'OpenAlex');
    assert.equal(results.length, 1);
    assert.equal(results[0].url, work.doi);
    assert.deepEqual(results[0].authors, ['A. Author']);
});

test('DOI routing and bibliographic fields', async () => {
    respond = () => Response.json(work);
    const arxiv = await search('doi', work.doi);
    assert.equal(arxiv.provider, 'OpenAlex');
    assert.equal(new URL(requests.at(-1).url).pathname, '/works/https://doi.org/10.48550/arXiv.1706.03762');
    respond = () => Response.json({ message: {
        title: ['Deep learning'], author: [{ given: 'Yann', family: 'LeCun' }],
        'container-title': ['Nature'], published: { 'date-parts': [[2015]] }
    } });
    const record = await search('doi', '10.1038/nature14539');
    assert.equal(requests.at(-1).url, 'https://api.crossref.org/works/10.1038%2Fnature14539');
    assert.equal(record.provider, 'Crossref');
    assert.equal(record.results[0].year, 2015);
    assert.equal(record.results[0].venue, 'Nature');
    assert.deepEqual(record.results[0].authors, ['Yann LeCun']);
});

test('in-flight cancellation and deadline', async () => {
    respond = (_, { signal }) => new Promise((resolve, reject) => {
        signal.addEventListener('abort', () => reject(signal.reason));
    });
    const controller = new AbortController();
    const pending = search('web', 'query', controller.signal);
    controller.abort();
    await assert.rejects(pending, { name: 'AbortError' });
    const original = globalThis.setTimeout;
    try {
        globalThis.setTimeout = callback => original(callback, 1);
        await assert.rejects(search('paper', 'query'), /timed out/);
    } finally { globalThis.setTimeout = original; }
});

test('safe failure on provider errors, empty, oversized and malformed responses', async () => {
    for (const [handler, message] of [
        [() => new Response('untrusted', { status: 429 }), /rate limited/],
        [() => new Response('untrusted', { status: 404 }), /No matching/],
        [() => new Response('untrusted', { status: 500 }), /unavailable/],
        [() => new Response('x'.repeat(2 * 1024 * 1024 + 1)), /too much/],
        [() => Response.json({ id: 1, error: { message: 'untrusted' } }), /Exa/],
        [() => Response.json(exaResult('')), /No matching/],
        [() => new Response('untrusted'), /Could not read/],
        [() => { throw new Error('untrusted'); }, /Could not read/]
    ]) {
        respond = handler;
        await assert.rejects(search('web', 'secret'), e => message.test(e.message)
            && !e.message.includes('secret') && !e.message.includes('untrusted'));
    }
});

test('paper search tries Crossref only on OpenAlex rate limits or server errors', async () => {
    for (const status of [429, 503]) {
        const start = requests.length;
        respond = url => new URL(url).hostname === 'api.openalex.org'
            ? new Response('', { status })
            : Response.json({ message: { items: [
                { title: ['Study'], DOI: '10.1038/nature14539', author: [{ family: 'Hinton' }] },
                { title: ['Bad DOI'], DOI: 'javascript:unsafe' }
            ] } });
        const data = await search('paper', 'study & papers');
        assert.equal(requests.length, start + 2);
        const url = new URL(requests.at(-1).url);
        assert.equal(url.origin + url.pathname, 'https://api.crossref.org/works');
        assert.equal(url.searchParams.get('query.bibliographic'), 'study & papers');
        assert.equal(url.searchParams.get('rows'), '4');
        assert.equal(data.provider, 'Crossref');
        assert.equal(data.results.length, 1);
        assert.equal(data.results[0].url, 'https://doi.org/10.1038/nature14539');
        assert.deepEqual(data.results[0].authors, ['Hinton']);
    }
    const start = requests.length;
    respond = () => new Response('', { status: 400 });
    await assert.rejects(search('paper', 'invalid example'), /unavailable/);
    assert.equal(requests.length, start + 1);
});

test('revocation while receiving a server error prevents backup lookup', async () => {
    const start = requests.length;
    const ctrl = new AbortController();
    respond = () => {
        ctrl.abort();
        return new Response('', { status: 503 });
    };
    await assert.rejects(search('paper', 'example', ctrl.signal), { name: 'AbortError' });
    assert.equal(requests.length, start + 1);
});

test('website scope validates names and sends only a fixed advanced Exa request', async () => {
    const { site } = window.YangLookups;
    assert.equal(site('HTTPS://Docs.Python.org/'), 'docs.python.org');
    const before = requests.length;
    for (const value of ['localhost','localhost.local','127.0.0.1','10.0.0.1','foo.test','x.org/private',
        'user@x.org', 'example.org:443','*.com','http://','javascript:bad','x.org#y','scholar.google.com']) {
        assert.equal(site(value), null);
        await assert.rejects(search('web', 'test', undefined, [value]), /filter/);
    }
    assert.equal(requests.length, before);
    respond = () => Response.json(exaResult(JSON.stringify({ results: [
        { title: 'Drop suffix', url: 'https://notpython.org/forged' },
        { title: 'Drop prefix', url: 'https://python.org.example.com/' },
        { title: 'Wrong', url: 'https://github.com/' },
        { title: 'Keep', url: 'https://docs.python.org/3/', text: 'Public information' },
        { title: 'Keep direct', url: 'https://python.org/' }
    ] })));
    const { results } = await search('web', 'functions', undefined, ['python.org']);
    assert.deepEqual(results.map(r => r.title), ['Keep', 'Keep direct']);
    assert.equal(requests.at(-1).url, 'https://mcp.exa.ai/mcp?tools=web_search_advanced_exa');
    const { name, arguments: args } = JSON.parse(requests.at(-1).options.body).params;
    assert.equal(name, 'web_search_advanced_exa');
    assert.deepEqual(args.includeDomains, ['python.org']);
    await assert.rejects(search('web', 'functions', undefined, ['arxiv.org']), /No matching/);
});
