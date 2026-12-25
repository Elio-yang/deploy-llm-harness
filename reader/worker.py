"""One bounded lookup or source read. The parent enforces a wall-clock deadline."""
import json
import os
from pathlib import Path
import resource
import sys
from urllib.parse import urldefrag

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Only system libraries, the converter and fonts are available to Poppler. No
# project, home, session sockets, inherited network or writable host mounts.
def sandbox():
    command = ['/usr/bin/bwrap', '--unshare-all', '--die-with-parent',
               '--cap-drop', 'ALL', '--clearenv', '--setenv', 'LANG', 'C.UTF-8',
               '--dev', '/dev', '--tmpfs', '/tmp', '--chdir', '/tmp']
    for path in ('/lib', '/lib64', '/usr/lib', '/usr/share/poppler', '/usr/share/fonts',
                 '/etc/fonts', '/etc/ld.so.cache', '/usr/bin/pdftotext'):
        if os.path.exists(path):
            command.extend(['--ro-bind', path, path])
    return command + ['/usr/bin/pdftotext']


def read(params):
    from transport import get_document, FetchProblem, validate_url, provider_fetch
    from providers import oa_candidates
    from extract import extract, pdf_links
    sites = params['sites']
    pending = list(params['candidates'])
    doi = params.get('doi') if params['kind'] != 'web' else None
    attempted = set()
    best = {'status':'unavailable'}
    ranks = ['unavailable', 'unsupported', 'blocked', 'timeout', 'error',
             'too_large', 'paywall', 'scanned', 'abstract', 'read']

    def keep(result):
        nonlocal best
        if result.get('status') in ranks and ranks.index(result['status']) >= ranks.index(best['status']):
            best = result

    while len(attempted) < 4:
        if (not pending or (len(attempted) == 1 and best['status'] != 'read')) and doi:
            extra = oa_candidates(doi, provider_fetch)
            doi = None
            pending = extra[:2] + pending
        if not pending:
            break
        candidate = pending.pop(0)
        try:
            candidate = validate_url(candidate, sites)
            if candidate in attempted:
                continue
            attempted.add(candidate)
            final, kind, data = get_document(candidate, sites)
            final = urldefrag(final).url
            result = extract(data, kind, final, params['focus'], pdf_command=sandbox())
            result['url'] = final
            keep(result)
            if result['status'] == 'read':
                break
            # Publisher hints are limited to the initial landing page.
            if kind == 'html' and len(attempted) == 1:
                pending = pdf_links(data, final)[:2] + pending
        except FetchProblem as err:
            keep({'status':err.code})
    return best


def run(path, params):
    from providers import search, LookupProblem
    from transport import provider_fetch, FetchProblem
    try:
        if path == '/search':
            return search(params['kind'], params['query'], params['sites'], provider_fetch)
        if path == '/read':
            return read(params)
        return {'error':'invalid_request'}
    except (LookupProblem, FetchProblem) as err:
        return {'error':err.code}


if __name__ == '__main__':
    try:
        for key, number in ((resource.RLIMIT_CORE, 0), (resource.RLIMIT_FSIZE, 0),
                            (resource.RLIMIT_AS, 512 * 1024 * 1024),
                            (resource.RLIMIT_CPU, 12), (resource.RLIMIT_NOFILE, 48)):
            resource.setrlimit(key, (number, number))
        request = json.load(sys.stdin)
        result = run(*request)
        print(json.dumps(result, separators=(',', ':'), ensure_ascii=True))
    except Exception:
        print('{"error":"unavailable"}')
