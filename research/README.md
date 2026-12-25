# Public research tools

Launch a coding client with `QWEN_RESEARCH=1` to enable these local [MCP](https://modelcontextprotocol.io/specification/2025-11-25/server/tools) tools. Replace `codex` with `opencode` or `claude` as needed.

```bash
QWEN_RESEARCH=1 /path/to/deploy-llm-harness/qagent.sh codex
```

| Tool | Example arguments | External destination |
|---|---|---|
| `web_search` | `{"query":"site:docs.python.org dataclasses","limit":2}` | [Exa](https://exa.ai/mcp) via `mcp.exa.ai` |
| `paper_search` | `{"query":"Attention Is All You Need","limit":2}` | [OpenAlex](https://help.openalex.org/api/) via `api.openalex.org` |
| `lookup_doi` | `{"doi":"10.1038/nature14539"}` | [Crossref](https://www.crossref.org/documentation/retrieve-metadata/rest-api/) via `api.crossref.org`. arXiv DOIs beginning with `10.48550/arXiv.` go to OpenAlex. |

**Only submit public search terms.** The client runs the MCP process on the machine where you launch the agent. Each lookup sends the supplied query or DOI to a third party. Check what the model proposes before approving it. Keep private source code, unpublished findings and credentials out of queries. Treat snippets as untrusted data and verify claims against the linked publication.

The server uses Python's standard library with stdin/stdout only. It opens no listening port, needs no API key and saves no chat or search logs. Clients or providers may keep their own records. Public quotas can be shared across the network. If a service reports a rate limit, wait before retrying. Searches default to four results and allow one to eight. Paper metadata includes up to eight authors. The server follows no redirects and never fetches arbitrary result URLs.

## Verification

Run from the project root. The first command tests MCP initialization, tool schemas, argument validation and result handling offline. The second additionally contacts all three public services using the example queries and an arXiv DOI.

```bash
/usr/bin/python3 -IS research/test_server.py -v
/usr/bin/python3 -IS research/test_server.py --live -v
```

For other MCP clients, register `research` as a stdio process with command `/usr/bin/python3` and arguments `["-IS", "/path/to/deploy-llm-harness/research/server.py"]`.
