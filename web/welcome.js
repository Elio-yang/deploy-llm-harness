// The chat application mounts and unmounts empty states as tabs change.
// Only decorate the original welcome block. Never inspect or persist messages.
(() => {
    const original = 'h1.mb-2.text-heading.tracking-tight';
    function decorate(node) {
        if (node.nodeType !== Node.ELEMENT_NODE) return;
        const heading = node.matches(original) ? node : node.querySelector(original);
        if (!heading || heading.textContent !== 'Hello there' || heading.hidden) return;
        const hint = heading.nextElementSibling;
        if (!hint?.matches('p.text-muted-foreground') || !heading.closest('.chat-screen')) return;
        const template = document.getElementById('yang-welcome');
        heading.parentElement.appendChild(template.content.cloneNode(true));
        heading.hidden = hint.hidden = true;
    }
    const observer = new MutationObserver(changes => {
        for (const change of changes) change.addedNodes.forEach(decorate);
    });
    observer.observe(document.body, { childList: true, subtree: true });
    document.querySelectorAll(original).forEach(decorate);
})();

// Dock the private terminal on its own origin. The parent never handles
// credentials, commands, terminal output or session tokens.
(() => {
    const get = id => document.getElementById('yang-' + id);
    const panel = get('dock'), split = get('split'), toggle = get('open'), max = get('max');
    const root = document.documentElement;
    const port = get('terminal').dataset.port;
    const address = 'http://127.0.0.1:' + port;
    const chatOrigin = 'http://127.0.0.1:' + (port === '18081' ? '18080' : '8080');
    const narrow = matchMedia('(max-width: 889px)');
    let frame, timer, pending, dragging;
    let requestedWidth = Math.round(innerWidth * .40);
    function resize(width) {
        const largest = Math.max(340, innerWidth - 540);
        requestedWidth = Math.round(Math.max(340, Math.min(width, largest)));
        root.style.setProperty('--term-width', requestedWidth + 'px');
        split.setAttribute('aria-valuemin', '340');
        split.setAttribute('aria-valuemax', String(largest));
        split.setAttribute('aria-valuenow', String(requestedWidth));
    }
    function maximize(on) {
        root.classList.toggle('term-max', on);
        max.setAttribute('aria-pressed', String(on));
        max.title = on ? 'Restore split view' : 'Maximize terminal';
        max.setAttribute('aria-label', max.title);
        max.querySelector('path').setAttribute('d', on
            ? 'M10 4v6H4m10-6v6h6m0 4h-6v6M4 14h6v6' : 'M4 10V4h6m4 0h6v6m0 4v6h-6m-4 0H4v-6');
    }
    function disconnected(text) {
        clearTimeout(timer);
        frame?.remove();
        frame = null;
        get('notice').hidden = false;
        get('notice-title').textContent = text;
        get('repair').hidden = false;
        toggle.classList.remove('connected');
    }
    async function connect() {
        if (frame || pending || panel.hidden) return;
        if (location.origin !== chatOrigin) {
            disconnected('Open chat at ' + chatOrigin);
            return;
        }
        const control = new AbortController();
        pending = control;
        get('repair').hidden = true;
        get('notice-title').textContent = 'Checking the SSH connection…';
        const deadline = setTimeout(() => control.abort(), 4500);
        try {
            // Only a new-style gateway can return this public readiness signal.
            // Avoid embedding a legacy Basic-auth page or an error document.
            const response = await fetch(address + '/ready', {
                credentials: 'omit', mode: 'cors', cache: 'no-store',
                referrerPolicy: 'no-referrer', redirect: 'error', signal: control.signal
            });
            if (pending !== control || panel.hidden) return;
            if (response.status !== 204) throw new Error();
            frame = document.createElement('iframe');
            frame.title = 'Private SSH terminal';
            frame.referrerPolicy = 'no-referrer';
            frame.setAttribute('sandbox', 'allow-scripts allow-same-origin allow-forms');
            frame.src = address + '/';
            get('frame').append(frame);
            timer = setTimeout(() => disconnected('Terminal did not respond'), 12000);
        } catch {
            if (pending === control) disconnected('Terminal tunnel unavailable');
        } finally {
            clearTimeout(deadline);
            if (pending === control) pending = null;
        }
    }
    window.addEventListener('message', e => {
        if (!frame || e.source !== frame.contentWindow || e.origin !== address) return;
        if (e.data?.type !== 'yang-terminal' || !['ready','connected','disconnected'].includes(e.data.state)) return;
        clearTimeout(timer);
        get('notice').hidden = true;
        toggle.classList.toggle('connected', e.data.state === 'connected');
    });
    function show(open) {
        panel.hidden = !open;
        root.classList.toggle('term-open', open);
        toggle.setAttribute('aria-expanded', String(open));
        toggle.title = open ? 'Hide terminal panel' : 'Open terminal panel';
        if (open) {
            resize(requestedWidth);
            if (frame) frame.contentWindow.focus();
            else {
                get('hide').focus({preventScroll:true});
                connect();
            }
        } else {
            maximize(false);
            pending?.abort();
            pending = null;
            toggle.focus({preventScroll:true});
        }
    }
    toggle.onclick = () => show(panel.hidden);
    get('hide').onclick = () => show(false);
    get('retry').onclick = connect;
    max.onclick = () => maximize(!root.classList.contains('term-max'));
    split.onpointerdown = e => {
        if (e.button !== 0) return;
        split.setPointerCapture(e.pointerId);
        dragging = e.pointerId;
        root.classList.add('term-resizing');
    };
    split.onpointermove = e => {
        if (dragging === e.pointerId) resize(innerWidth - e.clientX);
    };
    split.onlostpointercapture = () => {
        dragging = null;
        root.classList.remove('term-resizing');
    };
    split.onkeydown = e => {
        if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(e.key)) return;
        e.preventDefault();
        e.stopPropagation();
        resize(e.key === 'Home' ? 340 : e.key === 'End' ? innerWidth : requestedWidth + (e.key === 'ArrowRight' ? -32 : 32));
    };
    addEventListener('resize', () => {
        if (!panel.hidden && !narrow.matches) resize(requestedWidth);
    });
})();
