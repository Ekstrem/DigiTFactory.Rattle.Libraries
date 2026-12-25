"""Run from the library root: python -m analyzers --require-operations path/to/domain/src"""

import argparse
import json
import sys
from pathlib import Path

from . import (adapters, completion, crosscutting, domain, domain_types, identity, infrastructure,
               naming, notifiers, publication, resilience)
from .syntax import Source


ADDITIONAL = ('crosscutting', 'identity', 'services', 'naming', 'resilience')


def inspect_file(path, suite, project=None):
    source = Source(path.read_bytes())
    info = domain_types.scan({path: source})[path] if suite in ('domain', 'all') else None
    notice = notifiers.single(source) if suite in ('domain', 'services', 'all') else None
    return _inspect(path, source, suite, project, info, notice)


def _inspect(path, source, suite, project, info, notice):
    domain_project = (suite == 'domain' or (project or '').endswith('.Domain') or
                      any(p.name.endswith('.Domain') and p.parent.name == 'src' for p in path.resolve().parents))
    result = (domain.inspect_source(source, domain_project, info, notice) if suite in ('domain', 'all') else
              {'operations': [], 'diagnostics': [], 'gaps': []})
    if suite != 'domain':
        if crosscutting.generated(source):
            groups = ADDITIONAL if suite == 'all' else [suite]
            result['excluded'] = [f'{group}: generated header' for group in groups]
        else:
            if suite in ('crosscutting', 'all'):
                result['diagnostics'].extend(crosscutting.diagnostics(source, path.name))
            if suite in ('identity', 'all'):
                identity.inspect(source, path.resolve(), project, result)
            if suite in ('services', 'resilience', 'all'):
                types = resilience.FileTypes(source)
            if suite in ('services', 'all'):
                result['diagnostics'].extend(notice.diagnostics)
                result['diagnostics'].extend(adapters.diagnostics(source, path.resolve()))
                result['diagnostics'].extend(publication.diagnostics(source))
                result['diagnostics'].extend(completion.diagnostics(source, path.resolve(), types))
                result['diagnostics'].extend(infrastructure.diagnostics(source, path.resolve()))
            if suite in ('naming', 'all'):
                result['diagnostics'].extend(naming.diagnostics(source))
            if suite in ('resilience', 'all'):
                result['diagnostics'].extend(resilience.diagnostics(source, types))
            result['diagnostics'].sort(key=lambda d: (d['line'], d['column'], d['id']))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('paths', nargs='+', type=Path)
    parser.add_argument('--json', action='store_true', help='emit the full matrix and diagnostics as JSON')
    parser.add_argument('--suite', choices=('all', 'domain', *ADDITIONAL), default='all',
                        help='analyzer family; default: all')
    parser.add_argument('--require-operations', action='store_true', help='fail if no SeedWorks calls were found')
    parser.add_argument('--project', help='logical project, e.g. Journal.Domain; defaults to src/Context.Layer')
    parser.add_argument('--require-context', action='store_true', help='one domain: require a marker and description')
    parser.add_argument('--require-controller', action='store_true', help='require at least one API controller')
    args = parser.parse_args(argv)
    if args.suite not in ('domain', 'all') and args.require_operations:
        parser.error('--require-operations requires domain analysis')
    if args.project is not None and (not args.project or not all(p.isidentifier() for p in args.project.split('.'))):
        parser.error('Expected a project name such as Journal.Domain')
    if args.suite not in ('identity', 'all') and (args.require_context or args.require_controller or args.project):
        parser.error('Project and marker checks require identity analysis')
    files = set()
    report = {}
    for path in args.paths:
        found = list(path.rglob('*.rt')) if path.is_dir() else [path]
        if not found or any(not p.is_file() or p.suffix != '.rt' for p in found):
            parser.error(f'Expected .rt sources at {path}')
        files.update(found)
    sources = {}
    for path in sorted(files):
        try:
            sources[path] = Source(path.read_bytes())
        except (ValueError, OSError) as exc:
            print(f'{path}: {exc}', file=sys.stderr)
            return 2
    try:
        info = domain_types.scan(sources) if args.suite in ('domain', 'all') else {}
        notices = notifiers.scan(sources) if args.suite in ('domain', 'services', 'all') else {}
        for path, source in sources.items():
            report[path.as_posix()] = _inspect(path, source, args.suite, args.project, info.get(path), notices.get(path))
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.require_context:
        identity.require_context(report)
        invalid_context = any(d['id'] in ('QG002', 'QG003', 'QG619') for r in report.values() for d in r['diagnostics'])
        if args.suite == 'all' and not invalid_context and not any(r['gaps'] for r in report.values()):
            domain.unregistered(info, report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for path, result in report.items():
            for exclusion in result.get('excluded', []):
                print(f'{path}: excluded {exclusion}')
            for row in result['operations']:
                print(f'{path}:{row["line"]}: {domain.matrix(row)}')
            for group in ('contexts', 'descriptions', 'controllers'):
                for row in result.get(group, ()):
                    print(f'{path}:{row["line"]}:{row["column"]}: {group}: {row["name"]}')
            for item in result['diagnostics']:
                print(f'{path}:{item["line"]}:{item["column"]}: {item["severity"]} {item["id"]}: '
                      f'{item["rule"]}: {item["formatted"]} ({item["help"]})')
            for gap in result['gaps']:
                print(f'{path}:{gap["line"]}:{gap["column"]}: incomplete: {gap["reason"]}', file=sys.stderr)
    if args.require_operations and not any(r['operations'] for r in report.values()):
        print('No recognized SeedWorks commit calls (flat or staged)', file=sys.stderr)
        return 2
    if args.require_controller and not any(r.get('controllers') for r in report.values()):
        print('No recognized ApiController implementations', file=sys.stderr)
        return 2
    if any(r['gaps'] for r in report.values()):
        return 2
    return int(any(d['severity'] == 'error' for r in report.values() for d in r['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
