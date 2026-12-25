#!/usr/bin/python3
"""Install a protected, versioned GH200 workspace helper in this account."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile

SOURCE = Path(__file__).resolve().parent
OPENCODE_SHA256 = '0dc19cfbfaa07fbde5a8b574aab2319e898e2215a138618d7a7bd41ae7dee567'
PROGRAMS = ('server.py','permissions.py','projects.py','sandbox.py','guest.py',
            'jobs.py','opencode_adapter.py','studio.py','studio_runner.py','start.sh')
ASSETS = ('image-options.json','qwen.svg','LICENSE-lobe-icons.txt','index.html','workspace.js','workspace.css',
          'diff.min.js','diff-view.js','LICENSE-jsdiff.txt')


def digest(path):
    h=hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda:stream.read(1024*1024),b''):
            h.update(chunk)
    return h.hexdigest()


def private(path,create=True):
    if create:
        path.mkdir(mode=0o700,exist_ok=True)
    st=path.lstat()
    if (not stat.S_ISDIR(st.st_mode) or st.st_uid!=os.getuid()
            or st.st_mode & (0o077 if create else 0o022)):
        raise SystemExit('Installation requires an owner-controlled directory: '+str(path))


def main():
    os.umask(0o077)
    if os.getuid()==0:
        raise SystemExit('Install under the SSH user account.')
    home=Path.home()
    private(home,False)
    parent=home
    for part in ('.local','share','qwen-workspace-service'):
        parent=parent/part
        private(parent)
    client=SOURCE.parent/'gh200/bin/clients/opencode'
    if digest(client)!=OPENCODE_SHA256:
        raise SystemExit('Unexpected OpenCode ARM64 binary. Verify the pinned client first.')
    inventory={**{p:SOURCE/p for p in PROGRAMS},
               **{'web/'+p:SOURCE/'web'/p for p in ASSETS},
               'opencode':client}
    # Bind the installed helper to this checkout, SSH account and machine.
    # The preview driver must see the same tmux server as trial.sh.
    binding = json.dumps({
        'gh': str(SOURCE.parent / 'gh200'),
        'uid': os.getuid(),
        'host': os.uname().nodename,
        'tmux_tmpdir': os.environ.get('TMUX_TMPDIR') or None,
    }, sort_keys=True).encode()
    manifest={name:digest(path) for name,path in inventory.items()}
    manifest['deployment.json'] = hashlib.sha256(binding).hexdigest()
    ident=hashlib.sha256(repr(sorted(manifest.items())).encode()).hexdigest()[:16]
    release=parent/('gh200-'+ident)
    if not release.exists():
        with tempfile.TemporaryDirectory(prefix='.install-',dir=parent) as tmp:
            target=Path(tmp)/'app'
            target.mkdir(mode=0o700)
            (target/'web').mkdir(mode=0o700)
            (target / 'deployment.json').write_bytes(binding)
            os.chmod(target / 'deployment.json', 0o600)
            for name,src in inventory.items():
                dest=target/name
                shutil.copyfile(src,dest)
                os.chmod(dest,0o700 if name in ('opencode','start.sh') else 0o600)
                if digest(dest)!=manifest[name]:
                    raise SystemExit('Installation input changed. Rebuild with a stable source tree.')
            target.rename(release)
    private(release,False)
    for name,h in manifest.items():
        if (release/name).is_symlink() or digest(release/name)!=h:
            raise SystemExit('Unexpected file in existing workspace release.')
    link=parent/'current'
    if link.is_symlink() and not os.readlink(link).startswith('gh200-'):
        raise SystemExit('Refusing to replace an unknown symlink.')
    if link.exists() and not link.is_symlink():
        raise SystemExit('Refusing to replace a non-symlink.')
    temporary=parent/('.current-'+ident+'-'+str(os.getpid()))
    temporary.symlink_to(release.name)
    temporary.replace(link)
    print('Installed GH200 private helper',ident,'at',link/'start.sh')


if __name__=='__main__':
    main()
