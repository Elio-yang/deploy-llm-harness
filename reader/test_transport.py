"""Network-free tests for the public document transport. Run python3 -BIS reader/test_transport.py."""
from email.message import Message
import json
from pathlib import Path
import socket
import ssl
import sys
import time
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import transport as tr

URL = "https://docs.example.org/guide"
EXA = "https://mcp.exa.ai/mcp"
WEB = {"method": "tools/call", "params": {"name": "web_search_exa"}}
CROSSREF = "https://api.crossref.org/works/10.9999%2Fexample"
OPENALEX = "https://api.openalex.org/works?search=biology"


def dns(*ips):
    return [(socket.AF_INET6 if ":" in ip else socket.AF_INET,
             socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (ip, 443, 0, 0) if ":" in ip else (ip, 443))
            for ip in ips]


def response(status=200, data=b"article", mime="text/html; charset=UTF-8", **headers):
    result = MagicMock()
    result.__enter__.return_value = result
    result.status = status
    result.headers = Message()
    result.headers["Content-Type"] = mime
    for name, value in headers.items():
        result.headers[name.replace("_", "-")] = value
    result.read.side_effect = lambda size: data[:size]
    return result


class Tests(unittest.TestCase):
    def setUp(self):
        # No accidental network, including when a validation check regresses.
        for name in ("socket", "getaddrinfo"):
            mocker = patch.object(socket, name, side_effect=AssertionError("network access"))
            setattr(self, name, mocker.start())
            self.addCleanup(mocker.stop)

    def expect(self, code, fn, *args):
        with self.assertRaises(tr.FetchProblem) as error:
            fn(*args)
        self.assertEqual(str(error.exception), code)
        self.assertEqual(error.exception.code, code)

    def transport(self, *responses):
        mock = MagicMock()
        mock.return_value.getresponse.side_effect = list(responses)
        mocker = patch.object(tr, "_PinnedHTTPS", mock)
        mocker.start()
        self.addCleanup(mocker.stop)
        return mock.return_value

    def test_validate(self):
        self.assertEqual(tr.validate_url("HTTPS://Docs.Example.ORG:443/café?x=23#page=4", ["example.org"]),
                         "https://docs.example.org/caf%C3%A9?x=23")
        self.assertEqual(tr.validate_url("https://example.org", ["example.org"]), "https://example.org/")
        for bad in (None, "", "ftp://docs.example.org", "http://example.org", "file:///tmp/demo",
                    "https://127.0.0.1/", "https://[::1]/", "https://2130706433/",
                    "https://0x7f000001", "https://10.0.0.1:443/", "https://test.internal/",
                    "https://example.localhost", "https://myhost", "https://scholar.google.com/scholar",
                    "https://a..org", "https://a.-host.org", "https://name%2eexample.org/",
                    "https://example.org.", "https://example.org:", "https://example.org:8080",
                    "https://example.org:443:443", "https://example.org:0443/",
                    "https://test:x@example.org/", "https://@example.org/", "https://a.example.org\\@attacker.org",
                    "https://example.org//reinterpreted", "https://\texample.org/path",
                    URL + "%0d%0aCookie:a", URL + "\n", URL + "\u200e", URL + "a"*4096):
            with self.subTest(value=str(bad)[:45]):
                self.expect("blocked", tr.get_document, bad, [])
        for sites in (None, "example.org", ["org"], ["other.org"], ["docs.example.org", "*"],
                      ["example.org"]*13):
            self.expect("blocked", tr.get_document, URL, sites)
        for host in ("notexample.org", "example.org.lookalike.net"):
            self.expect("blocked", tr.get_document, "https://" + host, ["example.org"])
        self.getaddrinfo.assert_not_called()

    def test_mixed_or_private_answers_never_connect(self):
        for address in ("127.0.0.1","0.0.0.0","10.0.0.1","169.254.169.254","100.64.0.1","192.0.0.7",
                        "224.0.0.1","192.88.99.1","240.1.2.3","::1","fd00::1","fe80::1","ff02::1",
                        "::ffff:8.8.8.8", "2002:0808:0808::1", "2001:db8::1","64:ff9b::808:808",
                        "2001:0000:0000:0000:0000:0000:0000:0001","3fff:1::1"):
            self.getaddrinfo.side_effect = [dns("8.8.8.8",address)]
            with self.subTest(address=address):
                self.expect("blocked",tr.get_document,URL,[])
        self.socket.assert_not_called()

    def test_dns_and_tls_pinning(self):
        self.getaddrinfo.side_effect = [dns("8.8.8.8"),dns("127.0.0.1")]
        sock = MagicMock()
        self.socket.side_effect = [sock]
        with patch.object(ssl,"SSLContext") as ctx:
            conn = tr._PinnedHTTPS("docs.example.org", time.monotonic()+8)
            conn.connect()
            self.assertEqual(self.getaddrinfo.call_count, 1)
            self.assertEqual(self.getaddrinfo.call_args.args[0],"docs.example.org.")
            sock.connect.assert_called_once_with(("8.8.8.8",443))
            ctx.assert_called_once_with(ssl.PROTOCOL_TLS_CLIENT)
            ctx.return_value.wrap_socket.assert_called_once_with(sock,server_hostname="docs.example.org")
            self.expect("blocked", tr.get_document,URL,[])
            self.assertEqual(self.socket.call_count,1)

    def test_pin_ipv6_and_check_certificate(self):
        self.getaddrinfo.side_effect = [dns("2606:4700:4700::1111")]
        sock = MagicMock()
        self.socket.side_effect = [sock]
        with patch.object(ssl,"SSLContext") as ctx:
            ctx.return_value.wrap_socket.side_effect = ssl.SSLCertVerificationError()
            self.expect("blocked", tr.get_document,URL,[])
        sock.connect.assert_called_once_with(("2606:4700:4700::1111",443))
        sock.close.assert_called()

    def test_redirect_scope(self):
        redirects = ["http://docs.example.org/path", "https://docs.example.org:555/path",
                     "https://docs.example.org.outside.com/path", "//other.org/path", "//127.0.0.1/",
                     "https://root@docs.example.org", "/guide#top", "///other.org"]
        sock = self.transport(*(response(302,Location=url) for url in redirects))
        for i, target in enumerate(redirects,1):
            self.expect("blocked",tr.get_document,URL,["example.org"])
            self.assertEqual(sock.request.call_count,i,target)

    def test_redirect_valid(self):
        first = response(301,Location="/paper",Set_Cookie="session=do-not-forward")
        sock = self.transport(first,response(303,Location="//sub.example.org/access"),
                              response(200,b"%PDF-1.7","application/pdf"))
        self.assertEqual(tr.get_document(URL,["example.org"]),
                         ("https://sub.example.org/access","pdf",b"%PDF-1.7"))
        self.assertEqual([c.args for c in sock.request.call_args_list],
                         [("GET","/guide"),("GET","/paper"),("GET","/access")])
        first.read.assert_not_called()
        for req in sock.request.call_args_list:
            self.assertEqual(set(req.kwargs["headers"]),{"User-Agent","Accept-Encoding","Accept","Connection"})
            self.assertIsNone(req.kwargs["body"])

    def test_redirect_limit(self):
        sock = self.transport(*(response(307,Location="/next"+str(n)) for n in range(6)))
        self.expect("blocked",tr.get_document,URL,[])
        self.assertEqual(sock.request.call_count,6)

    def test_size_and_content_type(self):
        big = response(Content_Length=str(tr.HTML_LIMIT+1))
        compressed = response(Content_Encoding="gzip")
        self.transport(big, compressed, response(data=b"a"*(tr.HTML_LIMIT+1)),
                       response(data=b"%PDF-"+b"b"*tr.PDF_LIMIT,mime="application/pdf"),
                       response(data=b"not a document",mime="application/pdf"),
                       response(mime="application/zip"),response(Content_Length="99"),
                       response(Content_Length="7",Transfer_Encoding="chunked"),response())
        for code in ("too_large","unsupported","too_large","too_large","unsupported","unsupported",
                     "unavailable","unsupported"):
            self.expect(code,tr.get_document,URL,[])
        big.read.assert_not_called()
        compressed.read.assert_not_called()
        self.assertEqual(tr.get_document(URL,[]),(URL,"html",b"article"))

    def test_unavailable(self):
        sock = self.transport(response(402),response(403),response(404),response(500))
        for code in ("paywall","blocked","unavailable","unavailable"):
            self.expect(code,tr.get_document,URL,[])
        sock.request.side_effect = socket.timeout("sensitive detail")
        self.expect("timeout",tr.get_document,URL,[])
        sock.request.side_effect = socket.gaierror("sensitive detail")
        self.expect("unavailable",tr.get_document,URL,[])

    def test_provider_host_and_method(self):
        for url, body in [(URL,None),(EXA,None),(OPENALEX,WEB),(CROSSREF,WEB),
                          (EXA+"?token=123",WEB),("https://api.openalex.org/other",None),
                          (EXA,{"method":"tools/call","params":{"name":"web_fetch_exa"}})]:
            self.expect("blocked",tr.provider_fetch,url,body)
        self.getaddrinfo.assert_not_called()

    def test_provider_status_and_bounds(self):
        sock = self.transport(response(200,b"data: {}","text/event-stream"),
                              response(429),response(502),response(301,Location=URL),
                              response(data=b"a"*(tr.PROVIDER_LIMIT+1)))
        self.assertEqual(tr.provider_fetch(EXA,WEB),(200,"text/event-stream",b"data: {}"))
        self.assertEqual(sock.request.call_args.args,("POST","/mcp"))
        self.assertEqual(json.loads(sock.request.call_args.kwargs["body"]), WEB)
        self.assertEqual(tr.provider_fetch(OPENALEX)[0],429)
        self.assertEqual(tr.provider_fetch(CROSSREF)[0],502)
        self.expect("blocked",tr.provider_fetch,OPENALEX)
        self.expect("too_large",tr.provider_fetch,CROSSREF)


if __name__ == "__main__":
    unittest.main()
