"""Build the source module from tracked library files; no publishing, no arbitrary ZIP extraction."""

import argparse
import io
import subprocess
from pathlib import Path
from zipfile import ZipFile

from native import ROOT
from analyzers.package import analyze


LIBRARIES = ('seedworks', 'eventbus', 'serialization', 'transport', 'testing', 'crosscutting', 'postgres', 'bearer', 'http')
ADAPTERS = {'postgres/pq.c', 'bearer/verify.c', 'http/curl.c'}
MODULE = {'MODULE.bazel', '.bazelrc', '.bazelversion', 'LICENSE'}


def manifest(names):
    # This source distribution includes the tests used by the library BUILD files,
    # not CI harnesses (e.g. postgres/live.sh requires the separate parity tools).
    needed = MODULE | ADAPTERS | {f'{lib}/{part}' for lib in LIBRARIES for part in ('BUILD.bazel', 'src/lib.rt')}
    if missing := needed - names:
        raise ValueError(f'Incomplete Rattle package: {sorted(missing)}')
    for path in names - needed:
        parts = path.split('/')
        if (len(parts) != 3 or parts[0] not in LIBRARIES or parts[1] != 'src'
                or not parts[2].endswith('.rt') or not parts[2][:-3].isidentifier()):
            raise ValueError(f'Unexpected Rattle package member: {path}')


def build():
    paths = sorted(MODULE | ADAPTERS)
    for library in LIBRARIES:
        paths.extend([library + '/BUILD.bazel', library + '/src'])
    data = subprocess.check_output(['git', '-c', 'core.autocrlf=false', 'archive', '--format=zip', 'HEAD', '--', *paths],
                                   cwd=ROOT, timeout=60)
    stream = io.BytesIO(data)
    report = analyze(stream)
    if report['diagnostics']:
        raise ValueError(report['diagnostics'][0]['formatted'])
    with ZipFile(stream) as archive:
        files = {f.filename for f in archive.infolist() if not f.is_dir()}
        manifest(files)
        for name in files:
            if archive.read(name) != (ROOT / name).read_bytes().replace(b'\r\n', b'\n'):
                raise ValueError(f'Package differs from working tree: {name}')
    return data, len(files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='new ZIP filename, outside the source tree or under .tools')
    args = parser.parse_args()
    data, count = build()
    with args.archive.open('xb') as output:
        output.write(data)
    print(f'QG617 runtime OK: {len(LIBRARIES)} source libraries, {count} files from HEAD, no analyzer paths')
