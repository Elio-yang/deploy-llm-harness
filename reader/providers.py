"""Provider search and result selection for the read-only research service.

The injected transport contacts fixed API hosts only. Candidate links remain
untrusted and the document transport must check DNS and each redirect.
"""
import json
import re
import unicodedata
from urllib.parse import quote, unquote, urlencode, urlsplit, urlunsplit

LIMIT = 4
MAX_BYTES = 2 * 1024 * 1024
FIELDS = "id,title,doi,publication_year,authorships,primary_location,best_oa_location,open_access"
DOI = re.compile(r"10\.[0-9]{4,9}/[-a-zA-Z0-9._;()/:+]+")
DOI_URL = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.I | re.ASCII)
ARXIV_ID = r"(?:[0-9]{4}\.[0-9]{4,5}|[a-z][a-z0-9.-]*/[0-9]{7})(?:v[1-9][0-9]*)?"
ARXIV_DOI = re.compile(r"10\.48550/arxiv\.(" + ARXIV_ID + r")", re.I | re.ASCII)
ARXIV_PATH = re.compile(r"/(?:abs|pdf|html)/(" + ARXIV_ID + r")(?:\.pdf)?/?", re.I | re.ASCII)
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
PRIVATE_SUFFIX = re.compile(r"\.(?:localhost|local|internal|invalid|test|example|lan|home|onion)$")
HIDDEN = {"Cc", "Cf", "Cs", "Zl", "Zp"}


class LookupProblem(Exception):
    """Only fixed error codes, never queries, exception text or upstream bodies."""

    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _clean(text, limit=320):
    if not isinstance(text, str):
        return ""
    safe = "".join(" " if unicodedata.category(c) in HIDDEN else c for c in text[:limit * 4])
    return " ".join(safe.split())[:limit]


def _domain(host):
    return (isinstance(host, str) and len(host) <= 253
            and re.search(r"\.[a-z]{2,63}$", host)
            and not PRIVATE_SUFFIX.search(host)
            and host != "scholar.google.com" and not host.endswith(".scholar.google.com")
            and all(LABEL.fullmatch(label) for label in host.split(".")))


def _link(value, sites=()):
    if (not isinstance(value, str) or len(value) > 1200 or re.search(r"[\s<>\\]", value)
            or any(unicodedata.category(c) in HIDDEN for c in value)):
        return None
    try:
        url = urlsplit(value)
        host = url.hostname
        if (url.scheme != "https" or not _domain(host)
                or url.netloc.lower() not in {host, host + ":443"}):
            return None
        if sites and not any(host == site or host.endswith("." + site) for site in sites):
            return None
        return urlunsplit(("https", host, url.path or "/", url.query, ""))
    except ValueError:
        return None


def _doi(value):
    if not isinstance(value, str) or len(value) > 400:
        return None
    if DOI_URL.match(value):
        value = unquote(DOI_URL.sub("", value))
    if DOI.fullmatch(value) and all(x not in {"", ".", ".."} for x in value.split("/")):
        return value
    return None


def _arxiv(identifier):
    return ["https://arxiv.org/pdf/" + identifier, "https://arxiv.org/abs/" + identifier]


def _candidates(urls, sites=()):
    """Prefer canonical paper PDFs, then publisher and repository locations."""
    selected = []
    for url in urls:
        url = _link(url, sites)
        if not url:
            continue
        parts = urlsplit(url)
        if parts.hostname in ("arxiv.org", "www.arxiv.org", "export.arxiv.org"):
            match = ARXIV_PATH.fullmatch(parts.path)
        else:
            match = ARXIV_DOI.fullmatch(_doi(url) or "")
        if match:
            selected.extend(item for item in _arxiv(match[1]) if _link(item, sites))
        selected.append(url)
    return list(dict.fromkeys(selected))[:5]


def _request(fetch, url, payload=None):
    try:
        status, mime, body = fetch(url, payload)
    except TimeoutError:
        raise LookupProblem("timeout") from None
    except Exception:
        raise LookupProblem("unavailable") from None
    if status == 429:
        raise LookupProblem("rate_limited")
    if status == 404:
        raise LookupProblem("no_results")
    if status != 200:
        raise LookupProblem("server_error" if 500 <= status < 600 else "unavailable")
    if len(body) > MAX_BYTES:
        raise LookupProblem("too_large")
    if mime.split(";", 1)[0].strip().lower() == "text/event-stream":
        for frame in re.split(rb"\r?\n\r?\n", body):
            data = b"\n".join(line[5:].lstrip() for line in frame.splitlines() if line.startswith(b"data:"))
            if data and data != b"[DONE]":
                packet = json.loads(data)
                if packet.get("id") == 1:
                    return packet
        raise LookupProblem("bad_reply")
    return json.loads(body)


def _web_items(text, scoped):
    if scoped:
        for row in json.loads(text)["results"][:32]:
            if isinstance(row, dict):
                yield row.get("url"), row.get("title"), row.get("text"), row.get("publishedDate")
        return
    for block in re.split(r"(?m)^Title: +", text)[1:33]:
        title, _, rest = block.partition("\n")
        url = re.search(r"(?m)^URL: +(\S+)", rest)
        if url:
            snippet = re.split(r"(?m)^(?:Highlights|Text|Summary): *", rest, maxsplit=1)
            year = re.search(r"(?m)^Published: +([0-9]{4})\b", rest)
            yield url[1], title, snippet[1] if len(snippet) > 1 else "", year[1] if year else ""


def _web(fetch, query, sites):
    name = "web_search_advanced_exa" if sites else "web_search_exa"
    args = {"query": query, "numResults": LIMIT}
    if sites:
        args.update(includeDomains=sites, textMaxCharacters=1400)
    endpoint = "https://mcp.exa.ai/mcp" + ("?tools=" + name if sites else "")
    reply = _request(fetch, endpoint, {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                     "params": {"name": name, "arguments": args}})
    if reply.get("id") != 1 or reply.get("error") or reply.get("result", {}).get("isError"):
        raise LookupProblem("unavailable")
    results = []
    for item in reply["result"]["content"]:
        if item.get("type") != "text" or not isinstance(item.get("text"), str):
            continue
        for raw, title, snippet, published in _web_items(item["text"], sites):
            url = _link(raw, sites)
            if not url or any(row["url"] == url for row in results):
                continue
            row = {"url": url, "title": _clean(title) or urlsplit(url).hostname,
                   "snippet": _clean(snippet, 450), "candidates": _candidates([url], sites)}
            year = re.match(r"([0-9]{4})\b", _clean(published))
            if year:
                row["year"] = int(year[1])
            results.append(row)
            if len(results) == LIMIT:
                return results
    return results


def _citation(work, crossref, requested=None):
    if not isinstance(work, dict):
        return None
    identifier = requested or _doi(work.get("DOI" if crossref else "doi"))
    doi = "https://doi.org/" + identifier if identifier else None
    arxiv = ARXIV_DOI.fullmatch(identifier or "")
    locations = _arxiv(arxiv[1]) if arxiv else []
    if crossref:
        title = _clean((work.get("title") or [""])[0])
        venue = _clean((work.get("container-title") or [""])[0])
        year = ((work.get("published") or {}).get("date-parts") or [[None]])[0][0]
        authors = [a.get("name") or " ".join(filter(None, [a.get("given"), a.get("family")]))
                   for a in (work.get("author") or [])[:8] if isinstance(a, dict)]
        url = doi
        locations.extend(item.get("URL") for item in (work.get("link") or [])[:10]
                         if isinstance(item, dict) and item.get("content-type") == "application/pdf")
        locations.extend([((work.get("resource") or {}).get("primary") or {}).get("URL"), doi])
    else:
        title, year = _clean(work.get("title")), work.get("publication_year")
        primary, oa = work.get("primary_location") or {}, work.get("best_oa_location") or {}
        venue = _clean((primary.get("source") or {}).get("display_name"))
        authors = [(a.get("author") or {}).get("display_name")
                   for a in (work.get("authorships") or [])[:8] if isinstance(a, dict)]
        url = _link(primary.get("landing_page_url")) or doi or _link(work.get("id"))
        locations.extend([oa.get("pdf_url"), primary.get("pdf_url"), (work.get("open_access") or {}).get("oa_url"),
                          oa.get("landing_page_url"), primary.get("landing_page_url"), doi])
    if not title or not url:
        return None
    row = {"title": title, "url": url, "authors": list(filter(None, (_clean(a, 100) for a in authors))),
           "venue": venue, "candidates": _candidates(locations)}
    if doi:
        row["doi"] = doi
    if type(year) is int:
        row["year"] = year
    return row


def _papers(fetch, query):
    params = urlencode({"search": query, "per_page": LIMIT, "select": FIELDS})
    try:
        works = _request(fetch, "https://api.openalex.org/works?" + params)["results"]
        source = "OpenAlex"
    except LookupProblem as exc:
        if exc.code not in {"rate_limited", "server_error"}:
            raise
        params = urlencode({"query.bibliographic": query, "rows": LIMIT,
                            "select": "DOI,title,author,published,container-title"})
        works = _request(fetch, "https://api.crossref.org/works?" + params)["message"]["items"]
        source = "Crossref"
    return source, [row for work in works[:LIMIT] if (row := _citation(work, source == "Crossref"))]


def _lookup(fetch, doi):
    arxiv = ARXIV_DOI.fullmatch(doi)
    if not arxiv:
        work = _request(fetch, "https://api.crossref.org/works/" + quote(doi, safe=""))["message"]
        return "Crossref", _citation(work, True, doi)
    path = "https://api.openalex.org/works/https://doi.org/" + quote(doi) + "?select=" + FIELDS
    try:
        row = _citation(_request(fetch, path), False, doi)
        if row:
            return "OpenAlex", row
    except LookupProblem as exc:
        if exc.code not in {"rate_limited", "server_error", "timeout", "unavailable", "no_results"}:
            raise
    # This is a canonical ID mapping, not a claim that the paper exists.
    urls = _arxiv(arxiv[1])
    return "arXiv", {"title": "arXiv " + arxiv[1], "doi": "https://doi.org/" + doi,
                     "url": urls[1], "candidates": urls}


def search(kind, query, sites, fetch):
    """Look up a single public query and return at most four result records."""
    if kind not in ("web", "paper", "doi"):
        raise LookupProblem("invalid_kind")
    if (not isinstance(query, str) or not 0 < len(query) <= 400 or not query.strip()
            or any(unicodedata.category(c) in HIDDEN for c in query)):
        raise LookupProblem("invalid_query")
    if not isinstance(sites, list) or len(sites) > 12 or not all(_domain(s) for s in sites):
        raise LookupProblem("invalid_sites")
    query = query.strip()
    try:
        if kind == "web":
            source, rows = "Exa", _web(fetch, query, sites)
        elif kind == "paper":
            source, rows = _papers(fetch, query)
        else:
            doi = _doi(query)
            if not doi:
                raise LookupProblem("invalid_doi")
            source, row = _lookup(fetch, doi)
            rows = [row] if row else []
    except LookupProblem:
        raise
    except (TypeError, IndexError, KeyError, AttributeError, ValueError, RecursionError, OverflowError):
        raise LookupProblem("bad_reply") from None
    if not rows:
        raise LookupProblem("no_results")
    return {"provider": source, "results": rows}


def oa_candidates(doi, fetch):
    """Find public OA copies on demand, accepting only an exact DOI match."""
    if not isinstance(doi, str) or not doi.startswith("https://doi.org/"):
        return []
    identifier = _doi(doi)
    if not identifier:
        return []
    params = urlencode({"select": "doi,open_access,best_oa_location,primary_location,locations"})
    url = "https://api.openalex.org/works/https://doi.org/" + quote(identifier) + "?" + params
    try:
        work = _request(fetch, url)
        if (_doi(work.get("doi")) or "").lower() != identifier.lower():
            return []
        oa = work.get("open_access") or {}
        if oa.get("is_oa") is False:
            return []
        # best_oa_location is itself an OA assertion. Other locations, including
        # the primary publisher page, need an explicit OA flag of their own.
        best = work.get("best_oa_location")
        public = [best] if isinstance(best, dict) and best.get("is_oa", True) is True else []
        locations = [work.get("primary_location")] + (work.get("locations") or [])[:32]
        public.extend(loc for loc in locations if isinstance(loc, dict) and loc.get("is_oa") is True)
        links = [loc.get("pdf_url") for loc in public] + [oa.get("oa_url")]
        links.extend(loc.get("landing_page_url") for loc in public)
        return _candidates(link for link in links if not _doi(link))
    except (LookupProblem, TypeError, IndexError, KeyError, AttributeError, ValueError, RecursionError):
        return []
