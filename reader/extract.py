"""Bounded text extraction for the reader worker. No network or temporary files."""
from collections import Counter
from html.parser import HTMLParser
from math import log
import os
import re
import selectors
import subprocess
import time
from urllib.parse import quote, urldefrag, urljoin, urlsplit

PDFTOTEXT = "/usr/bin/pdftotext"
MAX_PDF = 24 * 1024 * 1024
MAX_HTML = 4 * 1024 * 1024
MAX_OUTPUT = 3 * 1024 * 1024
MAX_PAGES = 200
MAX_CHARS = 1200
MAX_PASSAGES = 5
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff]")
_ABSTRACT = re.compile(r"^(?:abstract|summary of findings)\b", re.I)
_PAYWALL = re.compile(
    r"\b(?:purchase (?:this article|access|the full text)|(?:subscribe|sign in|log in|login) "
    r"(?:now )?to (?:access|read|continue|view)|access (?:denied|restricted)|"
    r"subscription required|you (?:do not|don't) have access|"
    r"this is a preview of subscription content|buy this article|"
    r"please (?:authenticate|subscribe to continue))\b", re.I)
_CHALLENGE = re.compile(
    r"\b(?:verify (?:that )?you are (?:a )?human|just a moment\.{2,}|"
    r"enable javascript and cookies to continue|checking your browser|"
    r"robot check|are you a robot|please complete the captcha)", re.I)
_MAIN_BODY = re.compile(
    r"^(?:\d{1,4}(?:\.\d{1,4}){0,5}\.?\s+)?(?:introduction|background|method(?:s|ology)?|materials and methods|"
    r"implementation|experiments?|evaluation|results|discussion|conclusions?)\b", re.I)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = set("the an and or a on with that this for what when which are of to by in from "
            "at is do how using pdf web find read look up site paper research".split())


class _Limit(Exception):
    pass


def _clean(text):
    return " ".join(_CONTROL.sub(" ", text).split())


def _html(data):
    """Accept HTML or XHTML in UTF-8 or a small set of common declared encodings."""
    hint = re.search(br'''charset\s*=\s*["']?([a-zA-Z0-9_-]+)''', data[:2048], re.I)
    charset = hint[1].lower() if hint else b""
    encoding = "cp1252" if charset in (b"iso-8859-1", b"windows-1252", b"latin1") else "utf-8-sig"
    return data.decode(encoding, "replace")


class _Article(HTMLParser):
    """Collect visible blocks with heading ancestry and their nearest real anchor."""

    void = set("area base br col embed hr img input link meta param source track wbr".split())
    skip = set("head script style noscript template svg canvas iframe object video audio "
               "nav aside footer form button select textarea dialog menu".split())
    boundary = set("address article blockquote div dl dt dd figcaption figure h1 h2 h3 h4 h5 h6 "
                   "header li main ol p pre section table tr ul".split())
    ignored = re.compile(
        r"(?:^|[\s_-])(?:nav(?:bar|igation)?|breadcrumb[s]?|toc|social|cookie(?:banner)?|"
        r"sidebar|menu|advert(?:ising|isement)?|ads|footer|sr-only|visually-hidden|"
        r"share-buttons|related-articles|hidden)(?:$|[\s_-])", re.I)

    def __init__(self, url, links_only=False):
        super().__init__(convert_charrefs=True)
        self.url = urldefrag(url).url
        self.links_only = links_only
        self.links = []
        self.nodes = 0
        self.stack = []
        self.path = []
        self.heading = None
        self.buffer = []
        self.blocks = []
        self.marker = ""
        self.abstract = ""
        self.title = ""
        self.in_title = False
        self.scientific = False

    def _metadata(self, tag, attrs):
        key = (attrs.get("name") or attrs.get("property") or "").lower()
        content = attrs.get("content", "")
        if key.startswith("citation_") or key == "dc.identifier":
            self.scientific = True
        if key in ("citation_abstract", "dc.description", "dcterms.abstract"):
            self.abstract = _clean(content[:5000])
        href = ""
        if tag == "meta" and key == "citation_pdf_url":
            href = content
        elif (tag == "link" and "alternate" in attrs.get("rel", "").lower().split()
              and attrs.get("type", "").lower().split(";")[0].strip() == "application/pdf"):
            href = attrs.get("href", "")
        if not href or len(href) > 1200 or len(self.links) >= 4:
            return
        if re.search(r'''[\s\x00-\x1f<>"\\]''', href):
            return
        try:
            resolved = urldefrag(urljoin(self.url, href)).url
            u = urlsplit(resolved)
            if (u.scheme == "https" and u.hostname and u.username is None and u.password is None
                    and u.port in (None, 443) and len(resolved) <= 1200 and resolved not in self.links):
                self.links.append(resolved)
        except ValueError:
            return

    def handle_starttag(self, tag, attrs):
        self.nodes += 1
        if self.nodes > 120000 or len(self.stack) >= 256:
            raise _Limit()
        a = {k: v or "" for k, v in attrs}
        if tag in ("meta", "link") and (not self.stack or self.stack[-1][0] in ("html", "head")):
            self._metadata(tag, a)
        if self.links_only:
            if tag not in self.void:
                self.stack.append((tag,))
            return
        if tag == "title" and (not self.stack or self.stack[-1][0] in ("html", "head")):
            self.in_title = True
        _, hidden, main, anchor = self.stack[-1] if self.stack else ("", False, False, "")
        role = a.get("role", "").lower()
        hidden = (hidden or tag in self.skip or "hidden" in a or "inert" in a
                  or a.get("aria-hidden", "").lower() == "true"
                  or role in ("navigation", "banner", "contentinfo", "complementary", "dialog")
                  or self.ignored.search(a.get("class", "") + " " + a.get("id", "")) is not None
                  or re.search(r"(display\s*:\s*none|visibility\s*:\s*hidden)", a.get("style", ""), re.I) is not None)
        main = main or tag in ("main", "article") or role == "main"
        anchor = a.get("id") or (a.get("name") if tag == "a" else "") or anchor
        if not hidden:
            if tag in self.boundary:
                self.flush()
            if tag in ("br", "td", "th"):
                self.buffer.append(" ")
            if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
                self.heading = int(tag[1])
            if anchor and (tag in self.boundary or self.heading or tag == "a" and a.get("name")):
                self.marker = anchor[:240]
        if tag not in self.void:
            self.stack.append((tag, hidden, main, anchor))

    def handle_endtag(self, tag):
        if tag == "title":
            self.in_title = False
        for ix in range(len(self.stack)-1, -1, -1):
            if self.stack[ix][0] == tag:
                if not self.links_only and not self.stack[-1][1] and tag in self.boundary:
                    self.flush()
                del self.stack[ix:]
                break

    def handle_data(self, data):
        if self.links_only:
            return
        if self.in_title:
            self.title += data[:max(0, 240 - len(self.title))]
        elif not self.stack or not self.stack[-1][1]:
            self.buffer.append(data)

    def flush(self):
        text = _clean("".join(self.buffer))
        self.buffer.clear()
        marker, self.marker = self.marker, ""
        if self.heading:
            if text:
                self.path = [h for h in self.path if h[0] < self.heading]
                self.path.append((self.heading, text[:130].rstrip("¶ "), marker))
            self.heading = None
        elif text:
            main = bool(self.stack and self.stack[-1][2])
            section = " › ".join(h[1] for h in self.path)[-240:]
            anchor = marker or next((h[2] for h in reversed(self.path) if h[2]), "")
            self.blocks.append((main, section, anchor, text))


def _parse(data, url, links_only=False):
    parser = _Article(url, links_only)
    parser.feed(_html(data))
    parser.close()
    parser.flush()
    return parser


def pdf_links(data: bytes, url: str) -> list[str]:
    """Return publisher hints only. The caller must enforce the full fetch policy."""
    if not data or len(data) > MAX_HTML:
        return []
    try:
        return _parse(data, url, links_only=True).links
    except (_Limit, ValueError, AssertionError, RecursionError):
        return []


def _segments(text):
    """Split long blocks into citation-sized excerpts without joining separate pages."""
    start = 0
    while len(text) - start > MAX_CHARS:
        piece = text[start:start + MAX_CHARS]
        end = max(piece.rfind(stop, MAX_CHARS//2) + 1 for stop in (". ", "? ", "! ", "。"))
        if end <= 0:
            end = piece.rfind(" ", MAX_CHARS//2)
        if end < 1:
            end = MAX_CHARS
        yield piece[:end].strip()
        start += end
        if text[start] == " ":
            start += 1
    if start < len(text):
        yield text[start:]


def _rank(blocks, focus):
    terms = set(_WORD.findall(focus[:400].casefold())) - _STOP
    candidates = []
    seen = set()
    docfreq = Counter()
    for locator, link, body in blocks:
        for text in _segments(body):
            if text in seen:
                continue
            seen.add(text)
            counts = Counter(t for t in _WORD.findall(text.casefold()) if t in terms)
            docfreq.update(counts.keys())
            candidates.append((locator, link, text, counts))
            if len(candidates) > 10000:
                raise _Limit()
    count = len(candidates)
    remaining = Counter()
    chosen = []
    for _ in range(min(count, MAX_PASSAGES)):
        best, score = None, -1
        for index, (locator, link, text, counts) in enumerate(candidates):
            if index in chosen:
                continue
            weights = {t: 1 + log((1+count)/(1+docfreq[t])) for t in counts}
            value = sum(weights[t] * (1 + min(hits-1, 3)*0.12) / (1+remaining[t]*0.35)
                        for t, hits in counts.items())
            value += 0.45 * len(terms.intersection(_WORD.findall(locator.casefold())))
            value += min(1, len(text)/300)*0.10
            if value > score:
                score, best = value, index
        chosen.append(best)
        remaining.update(candidates[best][3].keys())
    return [{"locator": candidates[i][0], "url": candidates[i][1], "text": candidates[i][2]}
            for i in sorted(chosen)]


def _web(data, url, focus):
    result = {"format": "html", "passages": [], "characters": 0, "partial": False}
    article = _parse(data, url)
    blocks = article.blocks
    if any(main for main, *_ in blocks):
        blocks = [b for b in blocks if b[0]]
    characters = sum(len(b[3]) for b in blocks)
    page = " ".join([" ".join((b[1], b[3])) for b in blocks[:48]])[:16000]
    if _CHALLENGE.search(article.title + " " + page):
        return dict(result, status="paywall", reason="access_blocked")
    restricted = _PAYWALL.search(page) is not None
    abstract = bool(article.abstract or any(_ABSTRACT.match(part)
                    for _, section, _, text in blocks[:16] for part in [*section.split(" › "), text[:100]]))
    # The title may contain words like "Introduction" or "Results", even
    # when a publisher releases only the abstract.
    has_body = any(_MAIN_BODY.match(b[1].split(" › ")[-1]) for b in blocks)
    if abstract and not has_body and (restricted or characters < 6000):
        abstract_blocks = [b for b in blocks if not _PAYWALL.search(b[3]) and
                           (_ABSTRACT.match(b[1].split(" › ")[-1]) or _ABSTRACT.match(b[3]))]
        if not abstract_blocks and article.abstract:
            abstract_blocks = [(True, "Abstract", "", article.abstract)]
        blocks = abstract_blocks
        status = "abstract"
    elif restricted and (not has_body or characters < 500):
        return dict(result, status="paywall", reason="access_blocked")
    elif not blocks or not _WORD.search(page):
        return dict(result, status="unsupported", reason="no_text")
    elif characters < 850 and re.search(r"\b(?:enable javascript|requires javascript|"
                                          r"please log in|loading\.\.\.)", page, re.I):
        return dict(result, status="unsupported", reason="no_text")
    elif article.scientific and not has_body and characters < 800:
        return dict(result, status="unsupported", reason="metadata_only")
    else:
        status = "read"
    if not blocks:
        return dict(result, status="unsupported", reason="no_text")
    sections = []
    for index, (_, heading, anchor, text) in enumerate(blocks, 1):
        locator = heading or "Paragraph " + str(index)
        link = article.url + ("#" + quote(anchor, safe="-._~:") if anchor else "")
        if sections and sections[-1][:2] == (locator, link) and len(sections[-1][2]) + len(text) < MAX_CHARS:
            sections[-1] = (locator, link, sections[-1][2] + " " + text)
        else:
            sections.append((locator, link, text))
    passages = _rank(sections, focus)
    return dict(result, status=status, passages=passages, characters=sum(len(b[3]) for b in blocks),
                partial=len(sections) > len(passages) or any(len(b[2]) > MAX_CHARS for b in sections))


def _pdf_text(data, prefix):
    """Use bounded pipes and leave Poppler in the caller's process group."""
    command = [*(prefix or [PDFTOTEXT]), "-q", "-f", "1", "-l", str(MAX_PAGES+1),
               "-enc", "UTF-8", "-eol", "unix", "-", "-"]
    end = time.monotonic()+9
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, close_fds=True, cwd="/",
                          env={"LANG":"C.UTF-8", "HOME":"/nonexistent", "PATH":"/usr/bin:/bin"}) as proc:
        try:
            result = bytearray()
            with selectors.DefaultSelector() as selector:
                for pipe, action in ((proc.stdin, selectors.EVENT_WRITE), (proc.stdout, selectors.EVENT_READ)):
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, action)
                pos = 0
                while selector.get_map():
                    if end <= time.monotonic():
                        raise TimeoutError()
                    for key, action in selector.select(max(0, end - time.monotonic())):
                        if action == selectors.EVENT_WRITE:
                            try:
                                pos += os.write(key.fd, data[pos:pos+65536])
                            except BrokenPipeError:
                                pos = len(data)
                            if pos == len(data):
                                selector.unregister(proc.stdin)
                                proc.stdin.close()
                        else:
                            part = os.read(key.fd, 65536)
                            if not part:
                                selector.unregister(proc.stdout)
                                break
                            result.extend(part)
                            if len(result) > MAX_OUTPUT:
                                raise _Limit()
            if proc.wait(timeout=max(0, end-time.monotonic())):
                raise ValueError("PDF extraction failed")
            return bytes(result)
        finally:
            if proc.poll() is None:
                proc.kill()


def _pdf(data, url, focus, command):
    result = {"format": "pdf", "passages": [], "characters": 0, "partial": False}
    if not data.startswith(b"%PDF-"):
        return dict(result, status="unsupported", reason="invalid_pdf")
    if re.search(rb"/Encrypt\b", data):
        return dict(result, status="unsupported", reason="encrypted_pdf")
    raw = _pdf_text(data, command)
    pages = raw.decode("utf-8", "replace").split("\f")
    if pages and not pages[-1]:
        pages.pop()
    total = len(pages)
    pages = [_clean(text) for text in pages[:MAX_PAGES]]
    blocks = [(f"p. {i}", url + f"#page={i}", text) for i, text in enumerate(pages,1)
              if re.search(r"[^\W\d_]", text)]
    if not blocks:
        return dict(result, status="scanned", reason="no_text", pages=len(pages))
    passages = _rank(blocks, focus)
    return dict(result, status="read", pages=len(pages), passages=passages,
                characters=sum(len(text) for text in pages),
                partial=total > MAX_PAGES or len(blocks) > len(passages)
                or any(len(b[2]) > MAX_CHARS for b in blocks))


def extract(data: bytes, kind: str, url: str, focus: str, *, pdf_command: list[str] | None = None) -> dict:
    """Read bounded bytes, keeping exact PDF pages or source heading anchors.

    The worker alone may provide pdf_command, for a trusted sandbox prefix.
    It must enforce a separate overall resource limit and validated public URL.
    """
    if not data or kind not in ("html", "pdf"):
        return {"status":"unsupported", "format":kind, "passages":[], "reason":"empty_or_unknown"}
    if len(data) > (MAX_PDF if kind == "pdf" else MAX_HTML):
        return {"status":"too_large", "format":kind, "passages":[]}
    try:
        url = urldefrag(url).url
        if kind == "html":
            return _web(data,url,focus)
        return _pdf(data,url,focus,pdf_command)
    except _Limit:
        status, reason = "too_large", "extraction_limit"
    except (TimeoutError, subprocess.TimeoutExpired):
        status, reason = "error", "timeout"
    except FileNotFoundError:
        status, reason = "error", "missing_extractor"
    except (ValueError, AssertionError, RecursionError, OSError):
        status, reason = "error", "extraction_failed"
    return {"format": kind, "status": status, "reason": reason, "passages": []}
