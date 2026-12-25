"""QG-617: inspect explicit non-analyzer ZIP packages without extracting their contents."""

import argparse
import json
import stat
import sys
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .catalog import diagnostic


def analyze(path):
    diagnostics, names = [], set()
    files = 0
    with ZipFile(path) as archive:
        for info in archive.infolist():
            name = info.orig_filename.replace('\\', '/')
            parts = name.removesuffix('/').split('/')
            if (not name.isprintable() or ':' in name or any(not p or p.endswith((' ', '.')) for p in parts)
                    or stat.S_ISLNK(info.external_attr >> 16) or name.removesuffix('/').casefold() in names):
                raise ValueError(f'Unsafe or ambiguous package member: {name!r}')
            names.add(name.removesuffix('/').casefold())
            files += int(not name.endswith('/'))
            if any(part.casefold() == 'analyzers' for part in parts):
                diagnostics.append(diagnostic('QG617', f'Embedded analyzer path: {name}', path=name))
    if not files:
        raise ValueError('Package contains no files')
    return {'path': str(path), 'files': files, 'diagnostics': diagnostics}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', type=Path, nargs='+', metavar='PACKAGE')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        reports = [analyze(path) for path in args.paths]
    except (BadZipFile, OSError, ValueError) as exc:
        print(f'Cannot inspect package: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for report in reports:
            print(f'{report["path"]}: QG617: {report["files"]} files; {len(report["diagnostics"])} analyzer paths')
            for item in report['diagnostics']:
                print(f'{item["severity"]} {item["id"]}: {item["formatted"]}')
    return int(any(r['diagnostics'] for r in reports))


if __name__ == '__main__':
    sys.exit(main())
