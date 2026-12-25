"""Offline provider tests. Run python3 -B -IS reader/test_providers.py -v."""
import json
from pathlib import Path
import sys
import unittest
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from providers import LookupProblem, MAX_BYTES, oa_candidates, search

ARXIV = "10.48550/arXiv.1706.03762"
PDF = "https://arxiv.org/pdf/1706.03762"
ABS = "https://arxiv.org/abs/1706.03762"
DOI = "https://doi.org/10.1038/nature14539"
PUBLIC = "https://repo.example.org/paper.pdf"
CROSSREF = {
    "title": ["Deep learning"], "DOI": "10.1038/nature14539",
    "container-title": ["Nature"], "published": {"date-parts": [[2015]]},
    "author": [{"given": "Yann", "family": "LeCun"}]
}


def reply(data, status=200):
    return status, "application/json", json.dumps(data).encode()


def exa(text):
    return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": text}]}}


class Stub:
    def __init__(self, *responses):
        self.calls = []
        self.responses = iter(responses)

    def __call__(self, url, payload=None):
        self.calls.append((url, payload))
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


class ProviderTests(unittest.TestCase):
    def test_invalid_lookup_never_fetches(self):
        stub = Stub()
        cases = [("else", "ok", []), ("web", "a\nnew line", []),
                 ("paper", "x" * 401, []), ("paper", "\u202equery", []),
                 ("web", " ", []), ("web", "x", "eg.org"), ("web", "x", ["eg.org"] * 13)]
        cases += [("doi", value, []) for value in (
            "10.1038/a%00", "https://doi.org/10.1234/%2e%2e/a", "10.1/not-a-doi",
            "https://doi.org.example.org/10.1234/example", "10.1234/a//b", "10.1234/a?token=abc")]
        cases += [("web", "ok", [host]) for host in (
            "http://abc.org", "127.0.0.1", "*.org", "private.local", "[::1]", "example.org:4444",
            "x@public.org", "a.org/path", "scholar.google.com", "example.internal", "EXAMPLE.ORG")]
        for case in cases:
            with self.subTest(case=case), self.assertRaises(LookupProblem):
                search(*case, stub)
        self.assertEqual(stub.calls, [])

    def test_mcp_multiline_sse_filters_dedupes_and_limits(self):
        urls = ["127.0.0.1", "localhost", "host.internal", "a:b@public.org", "[::1]",
                "example.org/doc", "example.org/doc#fragment", "example.org:8081"]
        urls += ["example.org/" + str(n) for n in range(8)]
        raw = json.dumps(exa("".join(
            "Title: Web title\nURL: https://" + url +
            "\nPublished: 2024-09-13\nHighlights: " + "x" * 900 + "\n" for url in urls)))
        data = ("event: heartbeat\r\ndata: {\"id\":3}\r\n\r\ndata: " + raw[:1] +
                "\r\ndata: " + raw[1:] + "\r\n\r\ndata: [DONE]\r\n\r\n")
        stub = Stub((200, "text/event-stream; charset=utf-8", data.encode()))
        result = search("web", "  test title  ", [], stub)
        self.assertEqual(result["provider"], "Exa")
        self.assertEqual(stub.calls, [("https://mcp.exa.ai/mcp",
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "web_search_exa", "arguments": {"query": "test title", "numResults": 4}}})])
        self.assertEqual(len(result["results"]), 4)
        row = result["results"][0]
        self.assertEqual(row["candidates"], ["https://example.org/doc"])
        self.assertEqual(row["year"], 2024)
        self.assertEqual(len(row["snippet"]), 450)

    def test_advanced_search_does_not_trust_provider_scope(self):
        entries = [{"url": url, "text": "Text", "publishedDate": "2023-10-11"} for url in (
            "https://notpython.org/", "https://python.org.example.com/", "https://docs.python.org/3/",
            "http://docs.python.org/other", "https://python.org/")]
        stub = Stub(reply(exa(json.dumps({"results": entries}))))
        result = search("web", "Python", ["python.org"], stub)
        url, data = stub.calls[0]
        self.assertEqual(url, "https://mcp.exa.ai/mcp?tools=web_search_advanced_exa")
        self.assertEqual(data["params"]["arguments"]["includeDomains"], ["python.org"])
        self.assertEqual([r["url"] for r in result["results"]], ["https://docs.python.org/3/", "https://python.org/"])
        self.assertEqual(result["results"][0]["year"], 2023)

    def test_arxiv_web_mapping_keeps_domain_filter(self):
        for domain, expected in [("arxiv.org", PDF), ("export.arxiv.org", "https://export.arxiv.org/abs/1706.03762")]:
            url = "https://" + domain + "/abs/1706.03762"
            stub = Stub(reply(exa(json.dumps({"results": [{"url": url}]}))))
            row = search("web", "Attention", [domain], stub)["results"][0]
            self.assertEqual(row["candidates"][0], expected)
            self.assertTrue(all(urlsplit(link).hostname == domain for link in row["candidates"]))

    def test_openalex_selects_oa_pdf_before_landing(self):
        work = {"title": "A paper", "publication_year": 2015, "doi": DOI,
                "primary_location": {"source": {"display_name": "Nature"}, "landing_page_url": DOI},
                "best_oa_location": {"pdf_url": PUBLIC}, "open_access": {"oa_url": PUBLIC},
                "authorships": [{"author": {"display_name": "First Author"}}]}
        stub = Stub(reply({"results": [None, work]}))
        results = search("paper", "graphs & trees #1", [], stub)
        url = urlsplit(stub.calls[0][0])
        self.assertEqual(url.hostname, "api.openalex.org")
        self.assertEqual(parse_qs(url.query)["search"], ["graphs & trees #1"])
        self.assertEqual(results["provider"], "OpenAlex")
        self.assertEqual(len(results["results"]), 1)
        row = results["results"][0]
        self.assertEqual(row["authors"], ["First Author"])
        self.assertEqual(row["venue"], "Nature")
        self.assertEqual(row["candidates"], [PUBLIC, DOI])

    def test_crossref_doi_uses_encoded_path_and_publisher_hints(self):
        work = dict(CROSSREF, link=[{"content-type": "application/pdf", "URL": PUBLIC},
                                    {"content-type": "text/plain", "URL": "https://ignored.org/text"}],
                    resource={"primary": {"URL": "https://nature.com/article"}})
        stub = Stub(reply({"message": work}))
        row = search("doi", "https://doi.org/10.1038%2Fnature14539", [], stub)["results"][0]
        self.assertEqual(stub.calls, [("https://api.crossref.org/works/10.1038%2Fnature14539", None)])
        self.assertEqual(row["candidates"], [PUBLIC, "https://nature.com/article", DOI])
        self.assertEqual(row["authors"], ["Yann LeCun"])
        self.assertEqual(row["year"], 2015)

    def test_crossref_backup_only_on_rate_or_server_error(self):
        for status in (429, 503):
            stub = Stub(reply({}, status), reply({"message": {"items": [CROSSREF]}}))
            data = search("paper", "test & title", [], stub)
            self.assertEqual(data["provider"], "Crossref")
            self.assertEqual(data["results"][0]["url"], DOI)
            url = urlsplit(stub.calls[1][0])
            self.assertEqual(url.hostname, "api.crossref.org")
            self.assertEqual(parse_qs(url.query)["query.bibliographic"], ["test & title"])
        stub = Stub(reply({}, 400))
        with self.assertRaises(LookupProblem):
            search("paper", "test", [], stub)
        self.assertEqual(len(stub.calls), 1)

    def test_arxiv_canonical_mapping_survives_metadata_failure(self):
        work = {"title": "Attention Is All You Need", "doi": "https://doi.org/" + ARXIV}
        for response, provider in [(reply(work), "OpenAlex"), (reply({}, 429), "arXiv"),
                                    (reply({}, 503), "arXiv"), (TimeoutError(), "arXiv")]:
            stub = Stub(response)
            data = search("doi", ARXIV, [], stub)
            self.assertEqual(data["provider"], provider)
            self.assertEqual(data["results"][0]["candidates"][:2], [PDF, ABS])
            self.assertEqual(urlsplit(stub.calls[0][0]).path, "/works/https://doi.org/" + ARXIV)
        row = search("doi", "10.48550/arxiv.cs/9901001v2", [], Stub(reply({}, 503)))["results"][0]
        self.assertEqual(row["candidates"][0], "https://arxiv.org/pdf/cs/9901001v2")

    def test_optional_oa_lookup_requires_matching_identifier_and_public_location(self):
        oa = {"doi": DOI.upper(), "open_access": {"is_oa": True},
              "best_oa_location": {"pdf_url": PUBLIC, "is_oa": True},
              "locations": [{"is_oa": True, "pdf_url": PUBLIC, "landing_page_url": DOI},
                            {"is_oa": False, "pdf_url": "https://closed.example.org/file.pdf"},
                            {"is_oa": True, "pdf_url": "https://127.0.0.1/file.pdf"}]}
        stub = Stub(reply(oa))
        self.assertEqual(oa_candidates(DOI, stub), [PUBLIC])
        self.assertEqual(len(stub.calls), 1)
        self.assertEqual(urlsplit(stub.calls[0][0]).hostname, "api.openalex.org")
        for answer in (reply(dict(oa, doi="10.1234/other")), reply(dict(oa, open_access={"is_oa": False})),
                       reply({}, 429), TimeoutError("private error"), (200, "application/json", b"bad")):
            self.assertEqual(oa_candidates(DOI, Stub(answer)), [])
        stub = Stub()
        self.assertEqual(oa_candidates("https://other.org/10.1038/nature14539", stub), [])
        self.assertEqual(stub.calls, [])

    def test_oa_resolution_recognizes_single_locations_with_exact_doi(self):
        for field, location, expected in [
                ("primary_location", {"is_oa": True, "pdf_url": PUBLIC}, [PUBLIC]),
                ("primary_location", {"is_oa": False, "pdf_url": PUBLIC}, []),
                ("best_oa_location", {"pdf_url": PUBLIC}, [PUBLIC]),
                ("best_oa_location", {"landing_page_url": PUBLIC}, [PUBLIC]),
                ("best_oa_location", {"is_oa": False, "pdf_url": PUBLIC}, [])]:
            work = {"doi": DOI, field: location}
            stub = Stub(reply(work))
            self.assertEqual(oa_candidates(DOI, stub), expected)
            self.assertIn(field, parse_qs(urlsplit(stub.calls[0][0]).query)["select"][0].split(","))
            self.assertEqual(oa_candidates(DOI, Stub(reply(dict(work, doi="10.1234/other")))), [])

    def test_sanitized_errors_no_query_or_upstream_echo(self):
        for answer in [reply({"id": 1, "error": "Private error"}), reply({}, 403), reply({}, 429),
                       reply(exa("")), ConnectionError("Secret connection error"), TimeoutError(),
                       (200, "application/json", b"x" * (MAX_BYTES + 1)), (200, "application/json", b"{bad")]:
            with self.assertRaises(LookupProblem) as got:
                search("web", "secret search", [], Stub(answer))
            self.assertIn(got.exception.code, {"bad_reply", "too_large", "rate_limited", "timeout",
                                               "no_results", "unavailable"})
            self.assertEqual(str(got.exception), got.exception.code)


if __name__ == "__main__":
    unittest.main()
