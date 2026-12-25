"""Check GH200 Llama Chat in an isolated Firefox context. Never print page content."""
import http.client
import json
import secrets
import sys
import traceback

from playwright.sync_api import sync_playwright

ORIGIN = "http://127.0.0.1:8080"
ENTRY = "textarea:visible, [contenteditable=true]:visible"
TABS = 'nav[aria-label="Open conversations"]'


def idle():
    c = http.client.HTTPConnection("127.0.0.1", 8080, timeout=5)
    c.request("GET", "/slots")
    r = c.getresponse()
    assert r.status == 200
    slots = json.load(r)
    c.close()
    assert len(slots) == 2 and all(s["is_processing"] is False and s["n_ctx"] == 1048576 for s in slots)


def loaded(page):
    page.locator(ENTRY).first.wait_for(state="visible", timeout=30000)
    assert page.locator("#qwen-private,script[src*='qwen-memory']").count() == 0


def welcome(page):
    panel = page.locator(".yang-intro")
    panel.wait_for(state="visible", timeout=20000)
    assert panel.count() == 1
    labels = " ".join(panel.inner_text().split())
    for label in ("Qwen4", "llama.cpp", "NVIDIA GH200", "Deployed by Yang"):
        assert label in labels, label
    assert panel.locator("img").evaluate_all("a => a.length === 3 && a.every(i => i.complete && i.naturalWidth > 0)")
    link = page.locator("#yang-terminal a")
    assert link.is_visible() and link.get_attribute("href") == "http://127.0.0.1:18081/"
    assert link.get_attribute("target") == "_blank"
    assert {"noopener", "noreferrer"} <= set(link.get_attribute("rel").split())
    setup = page.locator("#yang-terminal button")
    assert setup.is_visible() and setup.inner_text().strip() == "?"
    setup.click()
    info = page.locator("#yang-info")
    info.wait_for(state="visible")
    assert "SSH" in info.inner_text() and "password" in info.inner_text()
    page.keyboard.press("Escape")
    info.wait_for(state="hidden")
    print("PASS welcome labels, icons, loopback terminal URL, separate SSH help", flush=True)


def send(page, prompt, answer):
    idle()
    box = page.locator(ENTRY).first
    box.click()
    page.keyboard.insert_text(prompt)
    with page.expect_response(lambda r: r.request.method == "POST" and
                              r.url.endswith("/chat/completions"), timeout=60000) as stream:
        box.press("Enter")
    assert stream.value.ok
    page.get_by_text(answer, exact=True).first.wait_for(timeout=90000)
    page.wait_for_timeout(1200)


def check_history(page):
    # Opt into the stock desktop tab setting only in this empty browser context.
    page.evaluate("""() => {
        const config = JSON.parse(localStorage.getItem("LlamaUi.config") || "{}");
        localStorage.setItem("LlamaUi.config", JSON.stringify({...config, conversationTabs:true}));
    }""")
    page.reload(wait_until="domcontentloaded")
    loaded(page)
    code = "GH" + secrets.token_hex(5).upper()
    send(page, "Remember this code for this chat only: " + code + ". Reply with just READY.", "READY")
    send(page, "What exact code did I give you? Reply with just the code.", code)
    assert not page.locator(".yang-intro").is_visible()
    print("PASS two live turns with recall", flush=True)
    assert page.evaluate("""async token => {
        if (!(await indexedDB.databases()).some(d => d.name === 'LlamaUi')) return false;
        const db = await new Promise((ok, fail) => {
            const req = indexedDB.open("LlamaUi");
            req.onsuccess = () => ok(req.result);
            req.onerror = () => fail();
        });
        const match = await new Promise((ok, fail) => {
            const req = db.transaction("messages").objectStore("messages").getAll();
            req.onsuccess = () => ok(req.result.some(m => m.role === "assistant" && m.content.includes(token)));
            req.onerror = () => fail();
        });
        db.close();
        return match;
    }""", code)
    page.reload(wait_until="domcontentloaded")
    loaded(page)
    page.get_by_text(code, exact=True).first.wait_for(timeout=15000)
    print("PASS IndexedDB and conversation restored on refresh", flush=True)
    nav = page.locator(TABS)
    nav.wait_for(state="visible", timeout=10000)
    draft = secrets.token_hex(10)
    entry = page.locator(ENTRY).first
    entry.click()
    page.keyboard.insert_text(draft)
    nav.locator('button[aria-label="New chat"]').click()
    page.wait_for_function("() => document.querySelectorAll('nav[aria-label=\"Open conversations\"] a').length === 2")
    page.wait_for_timeout(500)
    if "--welcome" in sys.argv:
        welcome(page)
    assert entry.evaluate("(e, text) => !(e.value || e.innerText || '').includes(text)", draft)
    assert page.evaluate("JSON.parse(localStorage.getItem('LlamaUi.conversationTabs')).length === 2")
    nav.locator("a:not([aria-current])").first.click()
    page.get_by_text(code, exact=True).first.wait_for(timeout=15000)
    page.wait_for_timeout(500)
    assert entry.evaluate("(e, text) => (e.value || e.innerText || '').includes(text)", draft)
    print("PASS two tabs and draft restored on switching back", flush=True)


def main():
    with sync_playwright() as pw:
        browser = pw.firefox.launch(headless=True, firefox_user_prefs={
            "webgl.disabled": True, "media.hardware-video-decoding.enabled": False})
        try:
            ctx = browser.new_context(viewport={"width": 1360, "height": 900}, service_workers="block")
            ctx.route("**/*", lambda r: r.continue_() if r.request.url.startswith(ORIGIN + "/") else r.abort())
            page = ctx.new_page()
            page.goto(ORIGIN + "/", wait_until="domcontentloaded")
            loaded(page)
            print("PASS UI ready", flush=True)
            if "--welcome" in sys.argv:
                welcome(page)
            if "--history" in sys.argv:
                check_history(page)
            elif "--chat" in sys.argv:
                send(page, "What is 376 plus 147? Reply with just the number.", "523")
                print("PASS UI chat", flush=True)
        finally:
            browser.close()


if __name__ == "__main__":
    if not __debug__:
        sys.exit("Run without -O")
    try:
        main()
    except Exception as exc:
        lines = [f.lineno for f in traceback.extract_tb(exc.__traceback__) if f.filename == __file__]
        print("FAIL", type(exc).__name__, "check lines", lines)
        sys.exit(1)
