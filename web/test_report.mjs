// Run with Node 24. Uses synthetic function events, no model or provider.
import test from 'node:test';
import assert from 'node:assert/strict';
import { evidenceHistory, writeReport } from './chat/report.ts';

const raw = '<tool_call><function=web_search><parameter=query>synthetic</parameter></function></tool_call>';
const record = { provider: 'Example', query: 'topic', results: [{ url: 'https://example.org/', snippet: raw }] };
const input = [
    { role: 'system', content: 'Keep the context.' },
    { role: 'user', content: 'First question' },
    { role: 'assistant', content: 'A completed answer', reasoning_content: 'unused' },
    { role: 'user', content: [{ type: 'text', text: 'Follow-up' }, { type: 'image_url', image_url: { url: 'fixture' } }] },
    { role: 'assistant', tool_calls: [{ id: 'id', function: { name: 'web_search', arguments: '{}' } }] },
    { role: 'tool', tool_call_id: 'id', content: JSON.stringify(record) },
    { role: 'assistant', content: raw }
];
const text = delta => ({ type: 'text', delta });
const stop = { type: 'finish', reason: 'stop' };
const valid = [text('Report with [a source]'), text('(https://example.org/).'), stop];

test('evidence stays with its question and the original transcript is untouched', () => {
    const source = structuredClone(input);
    const history = evidenceHistory(source);
    assert.deepEqual(source, input);
    assert.deepEqual(history.map(m => m.role), ['system','user','assistant','user']);
    assert.equal(history[2].content, 'A completed answer');
    assert.deepEqual(history.at(-1).content.slice(0,2), input[3].content);
    const encoded = history.at(-1).content.at(-1).text.split('\n').at(-1);
    assert.deepEqual(JSON.parse(encoded), record);
    assert.doesNotMatch(JSON.stringify(history), /tool_calls|<tool_call>|reasoning_content/);
});

async function run(attempts, controller = new AbortController()) {
    let n = 0;
    const client = {
        async *stream(req) {
            assert.equal(req.tools, undefined);
            assert.equal(req.signal, controller.signal);
            assert.deepEqual(req.messages, [{ role: 'user', content: n ? 'retry' : 'first' }]);
            yield* attempts[n++];
        }
    };
    const output = [];
    for await (const e of writeReport(client, retry => [{ role:'user', content: retry ? 'retry' : 'first' }], controller.signal, 5)) {
        output.push(e);
    }
    assert.equal(n, attempts.length);
    assert.deepEqual(output.at(-1), stop);
    assert.doesNotMatch(JSON.stringify(output), /tool_call|first draft|parameter=query|unwanted/);
    return output.filter(e=>e.type==='text').map(e=>e.delta).join('');
}

test('no retry on a good first answer', async () => {
    assert.match(await run([valid]), /Report with/);
});

test('retry text fragments, incomplete tags, native calls, empty answers and planning tokens', async () => {
    for (const attempt of [
        [text('first draft'), ...Array.from(raw, text), stop],
        [text('first draft <tool_ca'), stop],
        [text('first draft &lt;tool_call&gt;'), stop],
        [text('first draft'), { type: 'tool_calls', toolCalls: [{ id: 'unwanted' }] }, stop],
        [text('first draft'), { type: 'finish', reason: 'tool_calls' }],
        [stop], [text(' READY. '), stop]
    ]) assert.match(await run([attempt, valid]), /Report with/);
});

test('two failed attempts leave a clear message and no executable action', async () => {
    const failure = await run([[text(raw),stop],[text(raw),stop]]);
    assert.match(failure, /could not finish/);
    assert.match(failure, /cards above/);
});

test('cancellation stops recovery even if the transport ends normally', async () => {
    const controller = new AbortController();
    function* interrupted() {
        yield text(raw);
        controller.abort();
    }
    await assert.rejects(run([interrupted(), valid], controller), { name: 'AbortError' });
});
