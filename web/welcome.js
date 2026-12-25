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
