"""Offline Chromium regression for the private sidebar. Requires Playwright."""
import http.client
import os
from pathlib import Path
import secrets
import socket
import tempfile
import threading
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright

import server
import projects


def exercise(page, address, code, store):
    chat, other = str(uuid4()), str(uuid4())
    before = 'demo/example/before/src/main.py'
    after = 'demo/example/after/src/main.py'
    fixture = {before:b'print(1)', after:b'print(2)', 'demo/example/before/notes/plan.md':b'Plan',
               'demo/example/after/notes/plan.md':b'Updated', 'demo/run.py':b'# run', 'README.md':b'Demo'}
    store.create(chat)
    store.commit(chat, fixture)
    store.create(other)
    store.commit(other, {before:b'Other chat'})

    # Route every request locally. No SSH session, model, or real browser profile.
    parent = f"""<style>body{{margin:0}}iframe{{border:0;width:100%;height:100%}}</style>
        <script>
        function select(chat) {{
          frames[0].postMessage({{type:'qwen-workspace',event:'select',chat}},'{server.ORIGIN}');
        }}
        onmessage = e => {{
          if (e.origin === '{server.ORIGIN}' && e.data.event === 'ready') select('{chat}');
        }};
        </script>
        <iframe sandbox="allow-same-origin allow-scripts allow-forms allow-downloads" src="{server.ORIGIN}/"></iframe>"""

    def route_request(route):
        req = route.request
        if req.url == server.PARENT + '/':
            return route.fulfill(content_type='text/html', body=parent)
        if not req.url.startswith(server.ORIGIN + '/'):
            return route.abort()
        conn = http.client.HTTPConnection(server.HOST)
        conn.sock = socket.socket(socket.AF_UNIX)
        conn.sock.settimeout(5)
        try:
            conn.sock.connect(str(address))
            headers = {k:v for k,v in req.headers.items() if k in ('origin','content-type','authorization')}
            conn.request(req.method, req.url[len(server.ORIGIN):], req.post_data_buffer, headers)
            result = conn.getresponse()
            route.fulfill(status=result.status, headers=dict(result.getheaders()), body=result.read())
        finally:
            conn.close()

    page.context.route('**/*', route_request)
    page.goto(server.PARENT + '/')
    panel = page.frame_locator('iframe')
    find = panel.locator
    find('#code').fill(code)
    find('#login').click()
    expect(find('#file-count')).to_have_text('Files · 6')
    expect(find('#rows > li > details > summary')).to_have_text(['demo'])
    expect(find('#rows > li > .filename')).to_have_text(['README.md'])
    expect(find('#rows summary')).to_have_text(['demo','example','after','notes','src','before','notes','src'])
    expect(find('#rows .filename')).to_have_text(['plan.md','main.py','plan.md','main.py','run.py','README.md'])

    def folder(path):
        return find(f'#rows summary[title="{path}"]')

    def action(verb, path):
        return panel.get_by_role('button', name=verb + ' ' + path, exact=True)

    names = ['demo','demo/example','demo/example/before','demo/example/before/src']
    for width in (320, 440):
        page.set_viewport_size({'width':width, 'height':900})
        offsets = [folder(path).locator('span').bounding_box()['x'] for path in names]
        offsets.append(action('Preview',before).locator('span').bounding_box()['x'])
        assert all(a < b for a,b in zip(offsets, offsets[1:]))
        assert find('#files').evaluate('e => e.scrollWidth === e.clientWidth')
    folder('demo/example/before').click()
    expect(action('Preview',before)).to_be_hidden()
    expect(action('Preview',after)).to_be_visible()
    folder('demo').press('Enter')
    expect(find('#rows summary:visible')).to_have_count(1)
    expect(find('#rows .filename:visible')).to_have_count(1)
    folder('demo').press('Enter')
    expect(find('#rows .filename:visible')).to_have_count(4)
    with page.expect_response(server.ORIGIN + '/files'):
        find('#refresh').click()
    expect(find('#refresh')).to_be_enabled()
    expect(find('#rows .filename:visible')).to_have_count(4)

    action('Preview',after).click()
    expect(find('#preview')).to_have_text('print(2)')
    find('#edit-text').click()
    find('#contents').fill('print(3)')
    find('#save').click()
    expect(find('#rows .changed .filename')).to_have_text('main.py')
    expect(find('#rows .filename:visible')).to_have_count(4)
    assert store.load(chat) == {**fixture, after:b'print(3)'}
    with page.expect_download() as download:
        action('Download',after).click()
    assert download.value.path().read_bytes() == b'print(3)'
    action('Rename',after).click()
    moved = 'demo/output/main.py'
    find('#path').fill(moved)
    find('#save').click()
    expect(action('Preview',moved)).to_be_visible()
    expect(folder('demo/example/after/src')).to_have_count(0)
    action('Delete',moved).click()
    find('#save').click()
    expect(find('#file-count')).to_have_text('Files · 5')
    expect(folder('demo/output')).to_have_count(0)
    assert store.load(chat) == {p:data for p,data in fixture.items() if p != after}

    page.evaluate('chat => select(chat)', other)
    expect(find('#file-count')).to_have_text('Files · 1')
    expect(action('Preview',before)).to_be_visible()
    action('Preview',before).click()
    expect(find('#preview')).to_have_text('Other chat')


def main():
    os.umask(0o077)
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        store = projects.Projects(Path(tmp) / 'store')
        address = Path(tmp) / 'sandbox.sock'
        code = secrets.token_urlsafe(18)
        with server.Service(address, store, code) as service:
            threading.Thread(target=service.serve_forever, daemon=True).start()
            try:
                with pw.chromium.launch() as browser:
                    page = browser.new_page(viewport={'width':440,'height':900}, service_workers='block')
                    page.set_default_timeout(5000)
                    exercise(page, address, code, store)
            finally:
                service.stop.set()
                service.shutdown()
                store.close()
    print('PASS nested folders, collapse, keyboard, refresh, file actions and chat switch')


if __name__ == '__main__':
    main()
