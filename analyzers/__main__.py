"""Run from the library root: python -m analyzers --require-operations path/to/domain/src"""

import argparse
import json
import sys
from pathlib import Path

from . import crosscutting, domain
from .syntax import Source


def inspect_file(path, suite):
    source = Source(path.read_bytes())
    result = (domain.inspect_source(source) if suite != 'crosscutting' else
              {'operations': [], 'diagnostics': [], 'gaps': []})
    if suite != 'domain':
        if crosscutting.generated(source):
            result['excluded'] = ['crosscutting: generated header']
        else:
            result['diagnostics'].extend(crosscutting.diagnostics(source, path.name))
            result['diagnostics'].sort(key=lambda d: (d['line'], d['column'], d['id']))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    parser.add_argument('--json', action='store_true', help='emit the full matrix and diagnostics as JSON')
    parser.add_argument('--suite', choices=('all', 'domain', 'crosscutting'), default='all',
                        help='analyzer family; default: all')
    parser.add_argument('--require-operations', action='store_true', help='fail if no SeedWorks calls were found')
    args = parser.parse_args(argv)
    if args.suite == 'crosscutting' and args.require_operations:
        parser.error('--require-operations requires domain analysis')
    files = set()
    report = {}
    for path in args.paths:
        found = list(path.rglob('*.rt')) if path.is_dir() else [path]
        if not found or any(not p.is_file() or p.suffix != '.rt' for p in found):
            parser.error(f'Expected .rt sources at {path}')
        files.update(found)
    for path in sorted(files):
        try:
            report[path.as_posix()] = inspect_file(path, args.suite)
        except (ValueError, OSError) as exc:
            print(f'{path}: {exc}', file=sys.stderr)
            return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for path, result in report.items():
            for exclusion in result.get('excluded', []):
                print(f'{path}: excluded {exclusion}')
            for row in result['operations']:
                print(f'{path}:{row["line"]}: {domain.matrix(row)}')
            for item in result['diagnostics']:
                print(f'{path}:{item["line"]}:{item["column"]}: {item["severity"]} {item["id"]}: '
                      f'{item["rule"]}: {item["message"]} ({item["help"]})')
            for gap in result['gaps']:
                print(f'{path}:{gap["line"]}:{gap["column"]}: incomplete: {gap["reason"]}', file=sys.stderr)
    if args.require_operations and not any(r['operations'] for r in report.values()):
        print('No recognized dtf_seedworks::commit calls', file=sys.stderr)
        return 2
    if any(r['gaps'] for r in report.values()):
        return 2
    return int(any(d['severity'] == 'error' for r in report.values() for d in r['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
