"""Stage the pinned text and image checkpoints for owner-only evaluation, without a server."""
import argparse
import concurrent.futures
import fcntl
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time
import urllib.error
import urllib.request

BASE = Path(__file__).resolve().parent
ROOT = BASE / 'models-private'
IMAGE = ROOT / 'qwen-image-omni-v02'
MOSS = ROOT / 'moss-image-uncensored-q8'
TEXT = ROOT / 'mistral5-nano-spellbreaker'
BLOCK = 8 * 1024**2
PART = 384 * 1024**2


def folder(path):
    if path != BASE:
        folder(path.parent)
        path.mkdir(mode=0o700, exist_ok=True)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
        raise RuntimeError(f'Owner-only directory required: {path}')


def inventory():
    plan = json.loads((BASE / 'evaluation-files.json').read_text())
    if plan['format'] != 1:
        raise ValueError('Unexpected file manifest')
    items = {}
    for key, repo in plan['sources'].items():
        prefix = {'mistral5-nano-spellbreaker': TEXT, 'moss-image-uncensored-q8': MOSS, 'qwen-image-base': IMAGE,
                  'qwen-image-omni-v02': IMAGE}[key]
        if not re.fullmatch('[0-9a-f]{40}', repo['revision']):
            raise ValueError('An immutable revision is required')
        for name, meta in repo['files'].items():
            if key == 'qwen-image-base' and name in ('LICENSE', 'README.md'):
                name = 'upstream/' + name
            path = prefix / name
            if path in items or not path.is_relative_to(prefix) or '..' in path.parts:
                raise ValueError(name)
            url = 'https://huggingface.co/{repository}/resolve/{revision}/'.format(**repo) + meta['source']
            items[path] = (url, meta)
    return items


def existing(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return 0
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_nlink != 1:
        raise RuntimeError(f'Unexpected file type or permissions: {path}')
    return st.st_size


def verify(path, meta):
    if existing(path) != meta['bytes']:
        raise RuntimeError(f'Unexpected size: {path}')
    if 'sha256' in meta:
        digest, expected = hashlib.sha256(), meta['sha256']
    else:
        digest = hashlib.sha1(f"blob {meta['bytes']}\0".encode())
        expected = meta['git_blob_sha1']
    with path.open('rb') as src:
        for block in iter(lambda: src.read(BLOCK), b''):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise RuntimeError(f'Checksum mismatch: {path}')


def fetch(target, item):
    url, meta = item
    size = meta['bytes']
    if existing(target):
        verify(target, meta)
        return
    part = target.with_name(target.name+'.part')
    existing(part)
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'ab', buffering=0) as stream:
        offset = stream.tell()
        failures = 0
        while offset < size:
            end = min(offset+PART, size)-1
            ranged = offset > 0 or end+1 < size
            headers = {'Range': f'bytes={offset}-{end}'} if ranged else {}
            try:
                with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=90) as response:
                    if ranged:
                        expected = f'bytes {offset}-{end}/{size}'
                        if response.status != 206 or response.headers.get('Content-Range') != expected:
                            raise RuntimeError(f'Unexpected byte range for {target.name}')
                    elif response.status != 200:
                        raise RuntimeError(f'Unexpected response for {target.name}')
                    while offset <= end:
                        data = response.read(min(BLOCK, end+1-offset))
                        if not data:
                            raise EOFError()
                        if stream.write(data) != len(data):
                            raise RuntimeError('Short local write')
                        offset += len(data)
                # Bound outstanding writes on the shared volume during large transfers.
                if ranged:
                    os.fdatasync(fd)
                failures = 0
            except (urllib.error.URLError, http.client.HTTPException, ConnectionError, EOFError, TimeoutError) as exc:
                failures += 1
                if failures > 5:
                    raise RuntimeError(f'Transfer interrupted: {target.name} {type(exc).__name__}') from None
                time.sleep(2**failures)
        os.fsync(fd)
    verify(part, meta)
    part.rename(target)
    print('Verified', target.relative_to(ROOT), size, flush=True)


def main():
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--fetch', action='store_true', help='Download missing files, including large weights')
    args.add_argument('--verify', action='store_true', help='Verify existing files locally')
    args.add_argument('--model', choices=['image','mistral','moss'], help='Limit staging to one model')
    opts = args.parse_args()
    os.umask(0o077)
    items = inventory()
    if opts.model:
        selected = {'image': IMAGE, 'mistral': TEXT, 'moss': MOSS}[opts.model]
        items = {path:item for path,item in items.items() if path.is_relative_to(selected)}
        if not items:
            raise ValueError('No pinned files for the requested model')
    total = sum(meta['bytes'] for _, meta in items.values())
    print(f'{len(items)} files, {total/1e9:.3f} GB total', flush=True)
    if not opts.fetch and not opts.verify:
        return
    folder(ROOT)
    lock_fd = os.open(ROOT/'.staging.lock', os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    with os.fdopen(lock_fd, 'r+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        for path in items:
            folder(path.parent)
        if opts.fetch:
            missing = sum(meta['bytes'] for path,(_,meta) in items.items() if not existing(path))
            if missing > shutil.disk_usage(ROOT).free:
                raise RuntimeError('Insufficient project disk space')
        ordered = sorted(items, key=lambda path: items[path][1]['bytes'], reverse=True)
        with concurrent.futures.ThreadPoolExecutor(4) as pool:
            tasks = [pool.submit(fetch, p, items[p]) if opts.fetch else
                     pool.submit(verify, p, items[p][1]) for p in ordered]
            for future in concurrent.futures.as_completed(tasks):
                future.result()
        print('All pinned files verified.', flush=True)


if __name__ == '__main__':
    main()
