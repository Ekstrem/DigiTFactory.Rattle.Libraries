"""Check direct product dependencies (QG-001/107/502) in a Bazel 9 streamed_jsonproto dump.

From the Bazel module root, using a fresh dump from a successful query:
    bazel query --output=streamed_jsonproto '//parity/identity/BC-Journal/src/...' > query.jsonl
    python -m analyzers.dependencies parity/identity/BC-Journal query.jsonl --json

Domain (QG001) and InternalContracts (QG502) allow only Rattle core/std and
SeedWorks. DomainServices (QG107) also allows EventBus and product targets
of this service's Domain and InternalContracts.

Keep the default attributes and flattened selects (union of all possible deps).
One package per QG-618 project, under MODULE.bazel. The checker never loads
BUILD files. It checks the package inventory, Rattle crate pairs and direct
local references, not dump provenance, configured or transitive edges.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import structure
from .catalog import diagnostic


RATTLE = ('@rattle', '@@rattle+')
PLATFORM = ('', '@digitfactory', '@@digitfactory+')
RUNTIME = {repo + '//library/' + lib + ':' + lib for repo in RATTLE for lib in ('core', 'std')}
MINIMAL = RUNTIME | {repo + '//seedworks:dtf_seedworks' for repo in PLATFORM}
SERVICES = MINIMAL | {repo + '//eventbus:dtf_eventbus' for repo in PLATFORM}
HARNESSES = {repo + '//bazel/harness:' + source for repo in RATTLE for source in ('plain.rt', 'with_io.rt')}
GATES = {'Domain': 'QG001', 'DomainServices': 'QG107', 'InternalContracts': 'QG502'}


def _packages(root):
    if structure._linked(root.lstat()):
        raise ValueError('Expected a local service directory, not a link')
    root = root.resolve(strict=True)
    inventory = structure.analyze(root)
    if inventory['diagnostics']:
        raise ValueError('Incomplete service structure: ' + inventory['diagnostics'][0]['message'])
    module = next((p for p in (root, *root.parents) if (p / 'MODULE.bazel').is_file()), None)
    if module is None:
        raise ValueError('Cannot identify Bazel package paths: no parent MODULE.bazel')
    prefix = '//' + (root / 'src').relative_to(module).as_posix() + '/'
    return {prefix + project: project.split('.', 1)[1] for project in inventory['projects']}


def _label(value):
    # Query prints full labels, including :name even when it equals the package basename.
    match = isinstance(value, str) and re.fullmatch(r'(?:@@?[\w.+~-]*)?//([^:\s\\]*):([^:\s\\]+)', value)
    if not match or not value.isprintable() or any(
            part in ('', '.', '..') for path in match.groups() if path for part in path.split('/')):
        raise ValueError(f'Expected an absolute Bazel label, got {value!r}')
    return value.lstrip('@') if value.startswith(('@//', '@@//')) else value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate key or attribute: {key!r}')
        result[key] = value
    return result


def _invalid_constant(token):
    raise ValueError(f'Invalid JSON constant: {token}')


def _attribute(attrs, name, kind):
    attr = attrs.get(name, {})
    if attr.get('type') != kind or 'selectorList' in attr:
        raise ValueError(f'Expected a flattened {kind} attribute: {name}')
    # An unexpected value field must not turn a dependency into an empty list
    # or a generated shim into an absent optional label.
    if kind in ('LABEL', 'LABEL_LIST'):
        field = 'stringValue' if kind == 'LABEL' else 'stringListValue'
        if set(attr) - {'name', 'type', field, 'explicitlySpecified', 'nodep', 'sourceAspectName'}:
            raise ValueError(f'Invalid {name}.{field}')
    return attr


def _deps(attrs):
    deps = _attribute(attrs, 'deps', 'LABEL_LIST')
    # Protobuf omits the repeated field for an empty list, not the attribute itself.
    labels = deps.get('stringListValue', [])
    if not isinstance(labels, list):
        raise ValueError('Invalid deps.stringListValue')
    return {_label(label) for label in labels}


def _rules(lines, packages, *, roots=None):
    seen, products, tests, sources = set(), {}, set(), {}
    companions, hosted = {}, {}
    harnesses = {}
    for number, line in enumerate(lines, 1):
        try:
            row = json.loads(line, object_pairs_hook=_unique, parse_constant=_invalid_constant)
            if not isinstance(row, dict) or row.get('type') != 'RULE' or not isinstance(row.get('rule'), dict):
                raise ValueError('Expected one RULE per line from //service/src/...')
            rule = row['rule']
            label = _label(rule.get('name'))
            package = label.partition(':')[0]
            if package not in packages or label in seen:
                raise ValueError(f'Unexpected package or duplicate target: {label}')
            seen.add(label)
            kind = rule.get('ruleClass')
            if not isinstance(kind, str) or not kind:
                raise ValueError(f'Missing ruleClass: {label}')
            # rattle_library is a macro, not the name of its emitted rule. The
            # filegroup, _dev and other helpers aren't additional product crates.
            if kind not in ('_library', '_binary', '_hosted_binary', '_conditional_binary'):
                continue
            attributes = rule.get('attribute')
            if not isinstance(attributes, list) or not all(
                    isinstance(a, dict) and isinstance(a.get('name'), str) for a in attributes):
                raise ValueError(f'Invalid attributes: {label}')
            attrs = _unique((a['name'], a) for a in attributes)
            if kind in ('_hosted_binary', '_conditional_binary'):
                # With foreign code rules.bzl emits NAME -> NAME.crate -> NAME.tests.
                crate = _label(_attribute(attrs, 'crate', 'LABEL').get('stringValue'))
                if crate != label + '.crate':
                    raise ValueError(f'Invalid hosted Rattle crate: {label}')
                hosted[crate] = label
                continue
            deps = _deps(attrs)
            keeps = _attribute(attrs, 'keeps_tests', 'BOOLEAN').get('booleanValue')
            source = sources[label] = _label(_attribute(attrs, 'root', 'LABEL').get('stringValue'))
            if keeps is True and kind == '_library':
                tests.add(label)
                continue
            # Every product (including testonly=True fixtures) has a distinct
            # NAME.tests with additional test_deps. Neither its name nor a tag
            # alone is sufficient reason to suppress a product diagnostic.
            companion = _label(_attribute(attrs, 'with_tests', 'LABEL').get('stringValue'))
            if keeps is not False or (companion != label + '.tests' and not (
                    kind == '_library' and label.endswith('.crate') and companion == label[:-6] + '.tests')):
                raise ValueError(f'Invalid Rattle crate pair: {label}')
            companions[label] = companion
            # A crate with foreign code also depends on a generated Rust shim.
            shims = _attribute(attrs, 'shims', 'LABEL') if 'shims' in attrs else {}
            if 'stringValue' in shims or shims.get('explicitlySpecified'):
                deps.add(_label(shims.get('stringValue')))
            products[label] = deps
            if kind == '_binary' and source in HARNESSES:
                # The macro's harness depends only on core/std and NAME.tests.
                # A harness root alone cannot exempt another product's edges.
                tested = deps - RUNTIME
                if not label.endswith('_harness') or len(tested) != 1:
                    raise ValueError(f'Invalid Rattle test harness: {label}')
                harnesses[label] = tested.pop()
                continue
            if source.partition(':')[0] != package:
                raise ValueError(f'Expected a package-local root for {label}')
            if roots is not None:
                roots[label] = source.partition(':')[2]
        except (ValueError, RecursionError) as exc:
            raise ValueError(f'Query line {number}: {exc}') from exc

    if hosted.keys() - products.keys() or len(set(companions.values())) != len(products):
        raise ValueError('Missing hosted crate or shared test companion')
    unmatched = tests ^ set(companions.values())
    if unmatched:
        raise ValueError(f'Incomplete Rattle crate pair: {min(unmatched)}')
    for label in products:
        if companions[label] != hosted.get(label, label) + '.tests':
            raise ValueError(f'Missing or inconsistent hosted Rattle pair: {label}')
        if sources[label] != sources[companions[label]]:
            raise ValueError(f'Mismatched Rattle crate roots: {label}')
    for label, tested in harnesses.items():
        if not tested.endswith('.tests') or (tested.partition(':')[0] in packages and tested not in tests):
            raise ValueError(f'Invalid Rattle test harness: {label} -> {tested}')
    crates = {label: deps for label, deps in products.items() if label not in harnesses}
    missing = packages.keys() - {label.partition(':')[0] for label in crates}
    if missing:
        raise ValueError('Missing Rattle crates for: ' + ', '.join(sorted(missing)))
    for label, deps in crates.items():
        for dep in deps - seen:
            if dep.partition(':')[0] in packages:
                raise ValueError(f'Missing local target {dep} referenced by {label}')
    return crates


def analyze(root: Path, lines) -> dict:
    """Check a complete service dump. Input errors take precedence over QG violations."""
    packages = _packages(root)
    crates = _rules(lines, packages)
    local = {label for label in crates if packages[label.partition(':')[0]] in ('Domain', 'InternalContracts')}
    allowed = {'Domain': MINIMAL, 'DomainServices': SERVICES | local, 'InternalContracts': MINIMAL}
    targets, diagnostics = {}, []
    for label, deps in sorted(crates.items()):
        package = label.partition(':')[0]
        layer = packages[package]
        if layer not in GATES:
            continue
        targets[label] = sorted(deps)
        for dep in sorted(deps - allowed[layer]):
            reason = ('only local Domain/InternalContracts, Rattle core/std, SeedWorks and EventBus are allowed'
                      if layer == 'DomainServices' else 'only Rattle core/std and SeedWorks are allowed')
            diagnostics.append(diagnostic(GATES[layer], f'{layer} cannot depend on {dep}: {reason}',
                                          path='src/' + package.rsplit('/', 1)[1], target=label, dependency=dep))
    return {'root': root.as_posix(), 'projects': sorted(p.rsplit('/', 1)[1] for p in packages),
            'targets': targets, 'diagnostics': diagnostics}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('root', type=Path, metavar='ROOT')
    parser.add_argument('query', type=Path, metavar='QUERY.jsonl')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        with args.query.open(encoding='utf-8') as lines:
            report = analyze(args.root, lines)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {args.query}: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for item in report['diagnostics']:
            print(f'{item["target"]}: {item["severity"]} {item["id"]}: {item["formatted"]}')
    else:
        print(f'{args.root}: {"/".join(GATES.values())} passed ({len(report["targets"])} product targets)')
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
