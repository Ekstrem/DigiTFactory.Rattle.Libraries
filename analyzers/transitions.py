"""Check an explicit state table and typed traces, not business semantics inferred from names."""

import json

from .catalog import diagnostic
from .construction import arguments, method
from .structure import _linked
from .syntax import binding, children, external_item, field, mutable, path, position, text, walk


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError('Duplicate key in transitions.json')
    return obj


def _identifier(name):
    return isinstance(name, str) and name.isidentifier()


def _names(items):
    return isinstance(items, list) and all(map(_identifier, items)) and len(items) == len(set(items))


def _read(root):
    file = root / 'transitions.json'
    if _linked(file.lstat()) or not file.is_file():
        raise ValueError('Expected a local transitions.json')
    try:
        table = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError('Excessive nesting in transitions.json') from exc
    if not isinstance(table, dict) or set(table) != {'initial', 'states', 'classifier', 'operations', 'tests'}:
        raise ValueError('Expected initial, states, classifier, operations and tests in transitions.json')
    if not (_names(table['states']) and _identifier(table['initial']) and _identifier(table['classifier'])
            and _names(table['tests']) and isinstance(table['operations'], dict)):
        raise ValueError('Expected identifiers and distinct names for states and tests')
    for op, row in table['operations'].items():
        if not (_identifier(op) and isinstance(row, dict) and set(row) == {'command', 'state', 'transitions'}
                and _names(row['command']) and _names(row['state']) and isinstance(row['transitions'], dict)):
            raise ValueError('Each operation needs two ordered guard lists and a transitions object')
        for state, edge in row['transitions'].items():
            if not (_identifier(state) and isinstance(edge, dict)):
                raise ValueError('Expected a state and a transition object')
            if set(edge) == {'to'} and _identifier(edge['to']):
                continue
            if not (set(edge) == {'reject', 'reason'} and _identifier(edge['reject'])
                    and isinstance(edge['reason'], str) and edge['reason'].strip() and edge['reason'].isprintable()
                    and '"' not in edge['reason'] and '\\' not in edge['reason']):
                raise ValueError('Expected to, or reject with a plain literal reason')
    return table


def _mismatches(table, operations):
    states = set(table['states'])
    if len(states) < 2 or table['initial'] not in states:
        yield 'expected at least two states including initial'
    for op in sorted(operations.keys() ^ table['operations'].keys()):
        yield f'{op}: operation missing from domain or table'
    for op, row in table['operations'].items():
        if op not in operations:
            continue
        guards = {k: row[k] for k in ('command', 'state')}
        if not any(guards.values()) or operations[op]['stages'] != [guards]:
            yield f'{op}: expected one guarded commit matching both ordered stages'
        for state in sorted(states ^ row['transitions'].keys()):
            yield f'{state}/{op}: missing or unknown source state'
        for state, edge in row['transitions'].items():
            if 'to' in edge:
                if edge['to'] not in states:
                    yield f'{state}/{op}: unknown destination'
            else:
                owners = [name for name, reasons in operations[op]['reasons'].items()
                          if '"' + edge['reason'] + '"' in reasons]
                if owners != [edge['reject']]:
                    yield f'{state}/{op}: rejection must identify one registered blocking rule'
        if not any('to' in edge for edge in row['transitions'].values()):
            yield f'{op}: no allowed transition'


class _Mismatch(Exception):
    """The input parsed, but a designated test did not witness the expected path."""


def _require(valid, message):
    if not valid:
        raise _Mismatch(message)


def _unwrap(expr):
    name, call = method(expr)
    _require(name == 'unwrap' and not arguments(expr) and call.type == 'call_expression', 'expected direct unwrap()')
    return call


def _literal(node, value):
    return node.type == 'string_literal' and text(node) == '"' + value + '"'


def _trace(table, operations, crate, source, fn):
    body = field(fn, 'body')
    stmts = children(body)
    _require(len(stmts) >= 3 and len(stmts) % 2, 'expected trace initialization and pairs of statements')
    _require(not any(n.type in ('return_expression', 'try_expression', 'macro_invocation', 'attribute_item',
                                'block', 'closure_expression') for stmt in stmts for n in walk(stmt)),
             'unsupported control flow or macro in lifecycle')
    first = stmts[0]
    trace = path(field(first, 'pattern'))
    _require(first.type == 'let_declaration' and mutable(first) and trace, 'expected a mutable trace binding')
    init = _unwrap(field(first, 'value'))
    args = arguments(init)
    state = table['initial']
    _require(external_item(source, field(init, 'function'), 'dtf_testing') == 'TransitionTrace::new' and len(args) == 3
             and external_item(source, args[1], crate) == table['classifier'] and _literal(args[2], state),
             'expected TransitionTrace::new with the domain classifier and initial state')
    names = {trace}
    steps = []
    for decl, check in zip(stmts[1::2], stmts[2::2]):
        result = path(field(decl, 'pattern'))
        call = field(decl, 'value')
        _require(decl.type == 'let_declaration' and not mutable(decl) and result and result not in names
                 and call is not None and call.type == 'call_expression', 'expected a fresh immutable operation result')
        names.add(result)
        target = external_item(source, field(call, 'function'), crate)
        op = target.rsplit('::', 1)[-1]
        inputs = arguments(call)
        _require(op in operations and target == operations[op]['function'] and inputs,
                 'expected direct call of a declared domain operation')
        getter, owner = method(inputs[0])
        _require(getter == 'current' and binding(owner) == first and not arguments(inputs[0]),
                 f'{state}/{op}: operation must consume the current model')
        _require(check.type == 'expression_statement', f'{state}/{op}: expected a direct trace check')
        verification = _unwrap(children(check)[0])
        action, owner = method(verification)
        args = arguments(verification)
        edge = table['operations'][op]['transitions'][state]
        accepted = 'to' in edge
        expected = 'accept' if accepted else 'reject'
        _require(action == expected and binding(owner) == first and len(args) == 3
                 and args[0].type == 'reference_expression' and binding(field(args[0], 'value')) == decl
                 and _literal(args[1], state) and _literal(args[2], edge['to' if accepted else 'reason']),
                 f'{state}/{op}: expected {expected} for this result, source and outcome')
        steps.append({'from': state, 'operation': op, **edge, **position(check)})
        state = edge.get('to', state)  # a refusal is never an advance
    return steps


def inspect(root, crate, operations, tests):
    table = _read(root)
    matrix = {'initial': table['initial'], 'states': table['states'], 'classifier': table['classifier'],
              'pairs': [], 'traces': {}}
    problems = list(_mismatches(table, operations))
    if problems:
        return matrix, [diagnostic('QG019', '; '.join(problems), project=root.name, missing=problems)]
    covered = set()
    for name in table['tests']:
        if name not in tests:
            problems.append(f'{name}: missing lifecycle test')
            continue
        file, source, fn = tests[name]
        try:
            steps = _trace(table, operations, crate, source, fn)
        except _Mismatch as exc:
            problems.append(f'{name}: {exc}')
            continue  # never credit a prefix of a failed trace
        matrix['traces'][name] = {'path': file, 'steps': steps}
        covered.update((s['from'], s['operation']) for s in steps)
    for state in table['states']:
        for op in sorted(operations):
            if (state, op) not in covered:
                problems.append(f'{state}/{op}: no lifecycle witness')
            else:
                matrix['pairs'].append({'from': state, 'operation': op, **table['operations'][op]['transitions'][state]})
    issues = [diagnostic('QG605', '; '.join(problems), project=root.name, missing=problems)] if problems else []
    return matrix, issues
