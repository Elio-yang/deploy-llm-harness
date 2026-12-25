"""Run with /usr/bin/python3 -IS research/test_server.py [--live]."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit


SCRIPT = Path(__file__).resolve().with_name("server.py")
spec = importlib.util.spec_from_file_location("research_server", SCRIPT)
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
LIVE = "--live" in sys.argv
if LIVE:
    sys.argv.remove("--live")


def call(name, **arguments):
    return {"id": name, "jsonrpc": "2.0", "method": "tools/call",
            "params": {"name": name, "arguments": arguments}}


def stdio(*messages, timeout=10):
    data = "".join((line if isinstance(line, str) else json.dumps(line)) + "\n" for line in messages)
    proc = subprocess.run([sys.executable, "-IS", str(SCRIPT)], input=data, capture_output=True,
                          text=True, timeout=timeout, check=True)
    if proc.stderr:
        raise AssertionError("Unexpected server diagnostics")
    return [json.loads(line) for line in proc.stdout.splitlines()]


def records(reply):
    result = reply["result"]
    if result["isError"]:
        raise AssertionError(result["content"][0]["text"])
    return json.loads(result["content"][0]["text"])["results"]


class ResearchTests(unittest.TestCase):
    def test_stdio(self):
        init, tools, pong = stdio(
            {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual({t["name"] for t in tools["result"]["tools"]},
                         {"paper_search", "web_search", "lookup_doi"})
        self.assertEqual(pong["result"], {})

    def test_rejects_malformed_and_oversized_lines_and_recovers(self):
        a, b, c = stdio("{", "x" * (server.MAX_LINE + 1), {"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual([x["error"]["code"] for x in (a, b)], [-32700, -32700])
        self.assertEqual(c["result"], {})

    def test_invalid_args_never_reach_network(self):
        bad = [call("web_search", query=""), call("paper_search", query="test", limit=True),
               call("paper_search", query="test", limit=9), call("paper_search", query="x"*401),
               call("web_search", query="test", url="https://example.com"),
               call("lookup_doi", doi="https://example.com/"), call("lookup_doi", doi="10.1234/../../page")]
        with patch.object(server, "fetch") as fetch:
            for request in bad:
                self.assertTrue(server.respond(request)["result"]["isError"])
            self.assertIn("error", server.respond(call("unknown")))
            fetch.assert_not_called()

    def test_web_search_sanitizes_and_caps(self):
        block = ("Title: hidden\nURL: javascript:alert(1)\nTitle: Documentation\n"
                 "URL: https://example.com/page\nHighlights:\n" + "a"*801 +
                 "\nTitle: Second\nURL: https://example.com/next\n")
        body = {"result": {"content": [{"type": "text", "text": block}]}}
        with patch.object(server, "fetch", return_value=body) as fetch:
            rows = records(server.respond(call("web_search", query="public keywords", limit=1)))
            self.assertEqual(fetch.call_args.args[:2], ("mcp.exa.ai", "/mcp"))
            self.assertEqual([r["title"] for r in rows], ["Documentation"])
            self.assertLessEqual(len(rows[0]["snippet"]), 450)

    def test_paper_search_encodes_query(self):
        query = "graphs & trees #1"
        with patch.object(server, "fetch", return_value={"results": []}) as fetch:
            records(server.respond(call("paper_search", query=query)))
            host, path = fetch.call_args.args
            self.assertEqual(host, "api.openalex.org")
            self.assertEqual(parse_qs(urlsplit(path).query)["search"], [query])

    def test_unexpected_errors_do_not_echo_query(self):
        with patch.object(server, "fetch", side_effect=TimeoutError("sensitive-value")):
            reply = server.respond(call("paper_search", query="sensitive-value"))
            self.assertTrue(reply["result"]["isError"])
            self.assertNotIn("sensitive-value", json.dumps(reply))

    @unittest.skipUnless(LIVE, "add --live to contact public APIs")
    def test_live(self):
        web, papers, doi, arxiv = stdio(
            call("web_search", query="site:docs.python.org dataclasses dataclass decorator", limit=3),
            call("paper_search", query="Attention Is All You Need", limit=2),
            call("lookup_doi", doi="10.1038/nature14539"),
            call("lookup_doi", doi="10.48550/arXiv.1706.03762"), timeout=65)
        self.assertTrue(any("docs.python.org" == urlsplit(r["url"]).hostname for r in records(web)))
        self.assertTrue(any(r["year"] == 2017 and "Attention Is All You Need" == r["title"]
                            for r in records(papers)))
        self.assertEqual(records(doi)[0]["title"], "Deep learning")
        self.assertEqual(records(arxiv)[0]["year"], 2017)


if __name__ == "__main__":
    unittest.main()
