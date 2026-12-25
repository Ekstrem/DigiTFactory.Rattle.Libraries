"""QG-608: count local infrastructure trait declarations in one service source tree.

This is a naming heuristic, not a check of type equivalence. Scan one bounded
context at a time. No BUILD evaluation, module loading, macro or cfg expansion.
Only declarations count, never imports, type aliases, trait bounds or impls.
"""

import argparse
import json
import sys
from pathlib import Path

from .catalog import diagnostic
from .infrastructure import CRUD_ROLES, PORTS
from .service_tree import identifier, sources
from .syntax import field, parents, path, position


# Do not conflate reading command history with querying a view. An event
# append and a projection update are separate ports from both of those.
ROLES = {
    'provider': ('AggregateProvider', 'AggregateProviderWithCompletion'),
    'repository': ('Repository', 'AggregateRepository', 'AnemicModelRepository', 'ModelRepository',
                   'CommandRepository', 'WriteRepository', 'EventStoreRepository'),
    'read-repository': ('ReadRepository', 'QueryableReadRepository', 'ReadModelRepository', 'QueryRepository'),
    'event-writer': ('EventWriter', 'EventStoreWriter'),
    'read-model-store': ('ReadModelStore', 'ProjectionStore'),
    'event-bus': ('EventBusProducer', 'EventBus'),
}


def _names(context):
    identifier(context)
    # Exact spellings only. E.g. CountsProvider is in scope, ClockProvider and
    # CountsProviderOptions are not. Preserve an initial I of the context itself.
    names = {prefix + name: role for role, forms in ROLES.items() for name in forms for prefix in ('', 'I')}
    # Exact SeedWorks names are platform copies, never the first site of a
    # historical repository role. Keep IQueryRepository etc. as legacy controls.
    names.update(CRUD_ROLES)
    for role, forms in ROLES.items():
        if role == 'provider':
            forms = (*forms, 'Provider', 'ProviderWithCompletion')
        for form in forms:
            for prefix in ('', 'I'):
                # The unqualified name wins if context is itself 'Read', etc.
                names.setdefault(prefix + context + form, role)
    return names


def _inspect(relative, nodes, roles, ports):
    for node in nodes:
        if node.type != 'trait_item' or any(p.type == 'block' for p in parents(node)):
            continue
        at = field(node, 'name')
        name = path(at)
        if name in roles:
            ports.append(dict(path=relative, name=name, role=roles[name], **position(at)))


def _warnings(ports):
    first = {}
    for item in ports:
        name, role = item['name'], item['role']
        if name in PORTS:
            # A local declaration of the exact SeedWorks trait name is already
            # redundant. Do not make it the baseline for unrelated later sites.
            target = 'dtf_seedworks::' + name
            yield diagnostic('QG608', f'Use {target} instead of redeclaring the platform port',
                             rule='platform-port', platform=target, **item)
        elif role in first:
            site = first[role]
            location = f"{site['path']}:{site['line']}:{site['column']}"
            yield diagnostic('QG608', f"{name} repeats the {role} role of {site['name']} at {location}",
                             rule='duplicate-port', first=site, **item)
        else:
            first[role] = item


def analyze(root: Path, context: str) -> dict:
    roles = _names(context)
    root = Path(root)
    report = dict(root=root.as_posix(), context=context, files=[], excluded={}, ports=[])
    for relative, _, nodes in sources(root, report):
        _inspect(relative, nodes, roles, report['ports'])
    report['diagnostics'] = list(_warnings(report['ports']))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('root', type=Path, metavar='DIR')
    parser.add_argument('--context', required=True, metavar='NAME')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--deny-warnings', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root, args.context)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    issues = report['diagnostics']
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in issues:
            print(f"{item['path']}:{item['line']}:{item['column']}: warning QG608: {item['rule']}: {item['formatted']}")
        print(f"QG608 {args.context}: {len(report['files'])} files, {len(report['ports'])} ports, "
              f"{len(issues)} warnings, {len(report['excluded'])} files excluded")
    return int(args.deny_warnings and bool(issues))


if __name__ == '__main__':
    sys.exit(main())
