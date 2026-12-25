"""QG-702 for one X.Domain.Tests and its sibling X.Domain. Add --log for executed coverage."""

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from . import construction, domain, domain_types, naming, transitions
from .catalog import diagnostic
from .crosscutting import generated
from .structure import _linked
from .syntax import Source, bare, children, external_item, field, local, mutable, parents, path, position, qualified, text, walk
from .testing import _sources


GATES = {prefix + 'AggregateCoverage::' + method: method
         for prefix in ('', 'coverage::') for method in ('verify', 'verify_invariants')}


def _project(root):
    if _linked(root.lstat()) or not root.is_dir():
        raise ValueError(f'Expected a local project directory: {root}')
    files = sorted(_sources(root))
    if not files:
        raise ValueError(f'Expected .rt sources in {root}')
    for file in files:
        try:
            source = Source(file.read_bytes())
        except ValueError as exc:
            raise ValueError(f'{file}: {exc}') from exc
        yield file, source


def _name(full):
    return full.rsplit('::', 1)[-1]


def _reasons(source, predicate, *, typed=False):
    # Match the exact literal in a blocking branch of this specific predicate,
    # not a message of an unrelated failure (or any warning in the same function).
    target = 'dtf_seedworks::SpecificationFailure::Exception' if typed else 'dtf_seedworks::Check::Block'
    calls = construction.returned(predicate) if typed else walk(field(predicate, 'body'))
    for call in calls:
        if call.type != 'call_expression' or source.resolve(field(call, 'function')) != target:
            continue
        if next(n for n in parents(call) if n.type in ('function_item', 'closure_expression')) != predicate:
            continue
        args = construction.arguments(call)
        if len(args) == 1:
            method, receiver = construction.method(args[0])
            if method in ('to_string', 'to_owned', 'into') and receiver.type == 'string_literal':
                yield text(receiver)


def _predicate(file, source, info, rule):
    spec = info.specifications.get(rule)
    if spec:
        methods = [(src, f) for src, f, port in spec.methods if port == domain_types.SPECIFICATION
                   and path(field(f, 'name')) == 'failure']
        if len(methods) != 1:
            raise ValueError(f'{file}: need one explicit failure method for {rule}')
        label = re.sub(r'(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])', '_', _name(rule)).lower()
        return spec.file, label, _reasons(*methods[0], typed=True)
    if not _name(rule).isidentifier() or rule not in source.functions:
        raise ValueError(f'{file}: use a named predicate function: {rule}')
    return file, _name(rule), _reasons(source, source.functions[rule])


def _inventory(root):
    operations, declared, attached = {}, set(), set()
    sources = dict(_project(root))
    types = domain_types.scan(sources)
    for file, source in sources.items():
        declared.update((file, spec.name) for spec in types[file].declared if spec.roles)
        report = domain.inspect_source(source, domain_project=True, types=types[file])
        if report['gaps'] or report['diagnostics']:
            raise ValueError(f'{file}: fix domain diagnostics and gaps before measuring coverage')
        entries = defaultdict(list)
        for row in report['operations']:
            entries[row['operation']].append(row)
        for fn in walk(source.tree.root_node):
            if fn.type != 'function_item' or any(n.type == 'function_item' for n in parents(fn)):
                continue
            name, result = qualified(fn), field(fn, 'return_type')
            if source.resolve(result) == 'dtf_seedworks::Check' and len(children(field(fn, 'parameters'))) == 2:
                declared.add((file, name))
            if not types[file].returns_result(source, fn):
                continue
            impl = next((p for p in parents(fn) if p.type == 'impl_item'), None)
            if not (fn in types[file].business or any(text(c) == 'pub' for c in children(fn) if c.type == 'visibility_modifier')
                    or (impl and source.resolve(field(impl, 'trait')).endswith('Aggregate'))):
                continue
            op = _name(name)
            if op in operations or not entries[name]:
                raise ValueError(f'{file}: ambiguous operation or no direct commit for {op}')
            rules = {rule for entry in entries[name] for rule in entry['command'] + entry['state']}
            reasons, labels = {}, {}
            for rule in sorted(rules):
                origin, label, literals = _predicate(file, source, types[file], rule)
                if label in reasons:
                    raise ValueError(f'{file}: {op} has ambiguous predicate names: {label}')
                reasons[label] = sorted(set(literals))
                labels[rule] = label
                attached.add((origin, rule))
            # Keep each commit separate. Joining mutually exclusive branches would
            # make a transition appear guarded by rules it never encounters.
            stages = [{stage: [labels[rule] for rule in entry[stage]] for stage in ('command', 'state')}
                      for entry in entries[name]]
            operations[op] = {'function': name, 'invariants': sorted(reasons), 'reasons': reasons,
                              'stages': stages,
                              'path': file.relative_to(root).as_posix(), **position(field(fn, 'name'))}
    if not operations:
        raise ValueError(f'{root}: no public AggregateResult operations')
    unused = sorted(('unregistered specification: ' if name.startswith('crate::') else 'unregistered Check: ')
                    + f'{p.relative_to(root).as_posix()}:{name}' for p, name in declared - attached)
    return operations, unused


def _direct_result(source, arg, body, domain_crate):
    # Keep one immutable binding. A wrapper, shadowed variable or helper isn't evidence.
    expr = bare(arg)
    if expr.type == 'identifier':
        decl = local(expr)
        if not decl or decl.type != 'let_declaration' or mutable(decl) or decl.parent != body:
            return None
        expr = bare(field(decl, 'value'))
    if expr is None or expr.type != 'call_expression':
        return None
    fn = bare(field(expr, 'function'))
    return external_item(source, fn, domain_crate)


def _checks(source, fn, operations, domain_crate):
    # Restrict evidence to top-level, unconditionally unwrapped calls in the test.
    # This is deliberately stronger than searching all syntax trees for two spellings.
    body = field(fn, 'body')
    test = path(field(fn, 'name'))
    if 'dtf_testing' in source.types:
        return
    attributed = False
    for stmt in children(body):
        if stmt.type == 'attribute_item':
            attributed = True
            continue
        if any(n.type == 'return_expression' for n in walk(stmt)):
            return
        if attributed or stmt.type != 'expression_statement':
            attributed = False
            continue
        expr = children(stmt)[0]
        method, call = construction.method(expr)
        if method not in ('unwrap', 'expect') or call is None or call.type != 'call_expression':
            continue
        target = bare(field(call, 'function'))
        gate = GATES.get(external_item(source, target, 'dtf_testing'))
        args = construction.arguments(call)
        if not gate or not args:
            continue
        function = _direct_result(source, args[0], body, domain_crate)
        if not function:
            continue
        op = _name(function)
        if op not in operations or operations[op]['function'] != function:
            continue
        if gate == 'verify' and len(args) == 1 and test.startswith(op + '_when_') and len(test) > len(op) + 6:
            yield (op, ''), position(target)
        if gate == 'verify_invariants' and len(args) == 2 and args[1].type == 'string_literal' and text(args[1])[1:-1].strip():
            names = [name for name in operations[op]['invariants'] if test.startswith(f'{op}_rejects_{name}_when_')
                     and test != f'{op}_rejects_{name}_when_']
            owners = [name for name, messages in operations[op]['reasons'].items() if text(args[1]) in messages]
            if len(names) == 1 and owners == names:
                yield (op, names[0]), position(target)


def _executed(log, test_crate, tests):
    passed = Counter()
    for line in log.splitlines():
        row = line.split()
        if len(row) >= 2 and row[1].startswith(test_crate + '::'):
            if len(row) != 2 or row[0] != 'ok' or not row[1].startswith(test_crate + '::tests::'):
                raise ValueError(f'Unexpected test result: {line}')
            passed[row[1].removeprefix(test_crate + '::tests::')] += 1
    if not passed or passed != Counter(tests):
        raise ValueError(f'Expected each declared {test_crate}::tests test once; '
                         f'missing={sorted(Counter(tests) - passed)}, extra={sorted(passed - Counter(tests))}')


def analyze(root, domain_crate, test_crate=None, log=None, *, check_transitions=False):
    if not re.fullmatch(r'\w+(?:\.\w+)*\.Domain\.Tests', root.name):
        raise ValueError('Expected the X.Domain.Tests directory')
    if not domain_crate.isidentifier() or (log is None) != (test_crate is None) or (
            test_crate is not None and not test_crate.isidentifier()):
        raise ValueError('Expected a domain crate name and either both --test-crate and --log or neither')
    operations, unused = _inventory(root.with_name(root.name.removesuffix('.Tests')))
    evidence = defaultdict(list)
    tests, traces = set(), {}
    for file, source in _project(root):
        for fn in naming.test_functions(source):
            name = path(field(fn, 'name'))
            if name in tests:
                raise ValueError(f'Ambiguous test name: {name}')
            tests.add(name)
            if not generated(source) and naming.bare_test(fn):
                if check_transitions:
                    traces[name] = (file.relative_to(root).as_posix(), source, fn)
                for key, at in _checks(source, fn, operations, domain_crate):
                    evidence[key].append({'test': name, 'path': file.relative_to(root).as_posix(), **at})
    if log is not None:
        _executed(log, test_crate, tests)
    missing, witnesses = [], []
    for op, row in sorted(operations.items()):
        for rule in ['', *row['invariants']]:
            items = evidence.get((op, rule), [])
            if items:
                witnesses.append({'operation': op, 'invariant': rule or None, 'checks': items})
            else:
                missing.append(f'{op}:verify_invariants({rule})' if rule else f'{op}:verify')
    if not any(row['invariants'] for row in operations.values()):
        missing.append('verify_invariants: no registered predicates; review explicit skips')
    missing.extend(unused)
    issues = [diagnostic('QG702', root.name + ': missing coverage: ' + ', '.join(missing),
                         project=root.name, missing=missing)] if missing else []
    report = {'project': root.name, 'operations': operations, 'tests': sorted(tests), 'executed': log is not None,
              'witnesses': witnesses, 'diagnostics': issues}
    if check_transitions:
        report['transitions'], findings = transitions.inspect(root, domain_crate, operations, traces)
        issues.extend(findings)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, metavar='X.Domain.Tests')
    parser.add_argument('--domain-crate', required=True)
    parser.add_argument('--test-crate')
    parser.add_argument('--log', type=Path, help='fresh --test_output=all output after successful bazel test')
    parser.add_argument('--transitions', action='store_true', help='also require transitions.json and lifecycle tests')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        log = args.log.read_text(encoding='utf-8') if args.log else None
        report = analyze(args.root, args.domain_crate, args.test_crate, log, check_transitions=args.transitions)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for item in report['diagnostics']:
            print(f'{item["severity"]} {item["id"]}: {item["formatted"]} ({item["help"]})')
    else:
        kind = 'executed' if report['executed'] else 'syntax only'
        print(f'{report["project"]}: QG702 {kind}: {len(report["operations"])} operations, '
              f'{len(report["witnesses"]) - len(report["operations"])} invariant checks, {len(report["tests"])} tests')
        if args.transitions:
            matrix = report['transitions']
            print(f'{report["project"]}: QG019/QG605 {kind}: {len(matrix["states"])} states, '
                  f'{len(matrix["pairs"])} pairs, {len(matrix["traces"])} lifecycle tests')
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
