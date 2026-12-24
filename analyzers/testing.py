"""QG-706/707: check syntax in one test project, not execution or behavioral coverage."""

import argparse
import json
import re
import stat
import sys
from collections import defaultdict
from pathlib import Path

from .crosscutting import HELP, NAMED, generated
from .structure import _linked, project_name
from .syntax import Source, bare, binding, field, join, parents, path, text, walk


FACTORIES = {'dtf_testing::WebApplicationFactory', 'dtf_testing::web::WebApplicationFactory'}
PROJECTIONS = {'dtf_testing::ProjectionCheck::Rebuild': 'rebuild',
               'dtf_testing::ProjectionCheck::Redelivery': 'redelivery'}


def _owners(paths):
    for filename in paths:
        normalized = '/' + str(filename).replace('\\', '/').lstrip('/')
        for context in re.findall(r'/BC-([^/]+)/src/\1\.IntegrationTests(?=/)', normalized):
            name = context + '.IntegrationTests'
            # .NET LetterOrDigit plus the ASCII service prefixes with '_' accepted by QG-618.
            if (all(ord(c) <= 0xffff and (c.isalpha() or c.isdecimal()) for c in context)
                    or project_name(Path(name)) == (context, 'IntegrationTests')):
                yield name


def is_service_local_integration_tests(project, paths):
    """Ordinal project and BC path match on at least one source, as in TestAssemblyScope."""
    return project in _owners(paths)


def _evidence(source):
    if generated(source):
        return
    # Source.types flattens block-local declarations. Keep their lexical scope here.
    local = defaultdict(set)
    nodes = list(walk(source.tree.root_node))
    for node in nodes:
        if node.type in NAMED or node.type in ('mod_item', 'type_item'):
            local[node.parent].add(path(field(node, 'name')))
        elif node.type == 'type_parameter':
            local[node.parent.parent].add(path(field(node, 'name')))

    def expand(scope, name):
        # A use may itself start with an alias: use dtf_testing as t; use t::ProjectionCheck.
        imports = source.imports.get(scope, {})
        seen = set()
        while True:
            first, _, tail = name.partition('::')
            if first in local.get(scope, ()):
                return ''
            if first not in imports or first in seen:
                return name
            seen.add(first)
            name = join(imports[first], tail)

    def resolve(node):
        name = path(node)
        if not name or text(node).startswith('<'):  # e.g. <Other as Trait>::WebApplicationFactory
            return ''
        if text(node).startswith('::'):
            return name
        for scope in parents(node):
            name = expand(scope, name)
            if not name:
                return ''
            for glob in source.globs.get(scope, ()):
                candidate = join(expand(scope, glob), name)
                if candidate in FACTORIES or candidate in PROJECTIONS:
                    name = candidate
                    break
            if scope.parent is not None and scope.parent.type == 'mod_item':
                break
        return name

    for node in nodes:
        if node.type not in ('type_identifier', 'scoped_type_identifier', 'generic_type', 'generic_type_with_turbofish'):
            continue
        # A declaration name or the last segment of a foreign path isn't a type use.
        parent = node.parent
        if parent.type in ('scoped_type_identifier', 'generic_type', 'generic_type_with_turbofish'):
            continue
        if field(parent, 'name') == node and parent.type != 'struct_expression':
            continue
        if resolve(node) in FACTORIES:
            yield 'api'
            break

    for call in source.calls:
        fn = bare(field(call, 'function'))
        if fn.type == 'scoped_identifier' and path(field(fn, 'name')) == 'new':
            if resolve(field(fn, 'path')) in FACTORIES:
                yield 'api'
        elif fn.type == 'field_expression' and text(field(fn, 'field')) in ('verify', 'verify_by'):
            receiver = bare(field(fn, 'value'))
            check = PROJECTIONS.get(resolve(receiver))
            if check and binding(receiver) is None:
                yield check


def _sources(root):
    # A nested Bazel package cannot supply the outer project's test suite.
    pending = [root]
    while pending:
        directory = pending.pop()
        entries = list(directory.iterdir())
        if directory != root and any(p.name in ('BUILD', 'BUILD.bazel') for p in entries):
            raise ValueError(f'Scan one test package at a time; nested BUILD in {directory}')
        for item in entries:
            info = item.lstat()
            if _linked(info):
                raise ValueError(f'Expected local project sources, found link: {item}')
            if stat.S_ISDIR(info.st_mode):
                pending.append(item)
            elif stat.S_ISREG(info.st_mode) and item.suffix == '.rt':
                yield item


def analyze(root: Path, project=None) -> dict:
    """Inspect exactly one test project. Invalid input and incomplete scans raise."""
    if _linked(Path(root).lstat()):
        raise ValueError(f'Expected a local test project, found link: {root}')
    root = Path(root).resolve(strict=True)
    files = sorted(_sources(root))
    if not files:
        raise ValueError('Expected .rt sources in the test project')
    owners = set(_owners(files))
    if project is None:
        project = root.name
    elif not re.fullmatch(r'\w+(?:\.\w+)*', project):
        raise ValueError('Expected a project name such as Journal.IntegrationTests')
    if owners and (owners != {project} or project != root.name):
        raise ValueError(f'Project {project} at {root} conflicts with canonical project: {", ".join(sorted(owners))}')
    diagnostics = []
    report = {'project': project, 'owner': project in owners, 'api': False, 'rebuild': False,
              'redelivery': False, 'diagnostics': diagnostics}
    if not report['owner']:
        return report

    nonempty = False
    for filename in files:
        data = filename.read_bytes()
        if not data.strip():
            continue
        nonempty = True
        try:
            for key in _evidence(Source(data)):
                report[key] = True
        except ValueError as exc:
            raise ValueError(f'{filename}: {exc}') from exc
    if not nonempty:
        raise ValueError('Empty .rt sources in the test project')

    def missing(gate, message):
        diagnostics.append({'id': 'QG' + gate, 'severity': 'error', 'message': f'{project}: {message}',
                            'help': HELP + gate})

    if not report['api']:
        missing('706', 'Add a self-hosted API suite using dtf_testing::WebApplicationFactory')
    if not (report['rebuild'] and report['redelivery']):
        missing('707', 'Call verify or verify_by on both ProjectionCheck::Rebuild and ProjectionCheck::Redelivery')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, metavar='PROJECT_DIR')
    parser.add_argument('--project', metavar='NAME', help='logical project name; defaults to directory name')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--require-owner', action='store_true', help='reject projects outside service-local scope')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root, args.project)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    project = report['project']
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif not report['owner']:
        print(f'{project}: outside service-local scope (owner=false)')
    elif not report['diagnostics']:
        print(f'{project}: QG706/QG707 syntax checks passed')
    else:
        for item in report['diagnostics']:
            print(f'error {item["id"]}: {item["message"]} ({item["help"]})')
    if args.require_owner and not report['owner']:
        print(f'{project}: expected BC-X/src/X.IntegrationTests (--require-owner)', file=sys.stderr)
        return 2
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
