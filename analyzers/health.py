"""QG-614: check a single hosted application's composition across its source files."""

import argparse
import json
import sys
from pathlib import Path

from .catalog import diagnostic
from .crosscutting import generated
from .resilience import FileTypes, HEALTH, ROUTES
from .structure import _linked
from .syntax import Source, bare, children, field, path, position, text
from .testing import _sources


def evidence(source):
    if generated(source):
        return
    types = FileTypes(source)
    for call in source.calls:
        fun = bare(field(call, 'function'))
        args = children(field(call, 'arguments'))
        if fun.type == 'scoped_identifier':
            owner = types.nominal(field(fun, 'path'))
            method = path(field(fun, 'name'))
            if owner == ROUTES and (method, len(args)) in {('new', 0), ('for_role', 1)}:
                yield 'app', fun
            if owner != HEALTH or len(args) != 4:
                continue
        elif fun.type == 'field_expression' and len(args) == 3:
            method = text(field(fun, 'field'))
            if types.receiver_type(field(fun, 'value')) != HEALTH:
                continue
        else:
            continue
        if method in ('add_dependency', 'map_health_checks'):
            yield method, field(fun, 'field') or field(fun, 'name')


def analyze(root: Path):
    if _linked(root.lstat()) or not root.is_dir():
        raise ValueError('Expected one local application package')
    result = {'project': root.name, 'app': [], 'add_dependency': [], 'map_health_checks': [], 'diagnostics': []}
    files = sorted(_sources(root))
    considered = 0
    for filename in files:
        source = Source(filename.read_bytes())
        if generated(source) or not children(source.tree.root_node):
            continue
        considered += 1
        for key, site in evidence(source):
            result[key].append({'path': filename.relative_to(root).as_posix(), **position(site)})
    if not considered:
        raise ValueError('No application source to analyze')
    missing = [k for k in ('add_dependency', 'map_health_checks') if not result[k]]
    if result['app'] and missing:
        result['diagnostics'].append(diagnostic('QG614', 'Missing HealthChecks calls for GET /hc: ' + ', '.join(missing),
                                                missing=missing, **result['app'][0]))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, metavar='PROJECT_DIR')
    parser.add_argument('--require-app', action='store_true', help='fail outside the hosted Routes profile')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root)
    except (ValueError, OSError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for d in report['diagnostics']:
            print(f'{d["path"]}:{d["line"]}:{d["column"]}: {d["severity"]} {d["id"]}: {d["formatted"]} ({d["help"]})')
    else:
        detail = 'registration and GET /hc handler found' if report['app'] else 'outside Routes profile'
        print(f'{report["project"]}: QG614 {detail}')
    if args.require_app and not report['app']:
        print('Missing typed Routes constructor (--require-app)', file=sys.stderr)
        return 2
    return 0  # QG614 is a warning, not an error.


if __name__ == '__main__':
    sys.exit(main())
