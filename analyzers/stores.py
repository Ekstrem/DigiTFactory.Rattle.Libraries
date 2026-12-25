"""QG-301/302: check selected PostgreSQL factories in one compiled, flat .rt module.

Select free functions that actually open a store, not their callers. A successful
entry returns the store or the result of a direct port operation on that store.
Run the compiler and check BUILD ownership separately: this is local syntax,
not resolution of external traits, dependency identity or runtime DI.
"""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys

from .catalog import diagnostic
from .dto import NAME
from .projections import Module
from .syntax import Source, binding, children, field, mutable, path, position, text, walk


POLICY = 'dtf_postgres::connect::ConnectPolicy'
PUBLISH = 'dtf_eventbus::publish_projected'
FULL = 'dtf_postgres::event::FullEventStore::new'
COLUMN = 'dtf_postgres::columns::ColumnStore::new'
POLICY_METHODS = {'event_store': ('event', 4), 'read_store': ('read', 6), 'column_store': ('read', 5)}
CONSTRUCTORS = {
    FULL: ('event', 2),
    'dtf_postgres::event::FullEventStore::with_rehydrator': ('event', 3),
    'dtf_postgres::strategy::SnapshotStore::new': ('event', 3),
    'dtf_postgres::strategy::StateStore::new': ('event', 3),
    'dtf_postgres::once::OnceStore::new': ('event', 2),
    'dtf_postgres::read::ReadStore::new': ('read', 5),
    'dtf_postgres::read::RetainedStore::new': ('read', 5),
    COLUMN: ('read', 4),
}
# (trait, explicit arguments after &mut self)
OPERATIONS = {
    'event': {'save': ('EventWriter', 1)},
    'read': {'get': ('ReadRepository', 2), 'page': ('ReadRepository', 2), 'count': ('ReadRepository', 1),
             'select': ('QueryableReadRepository', 2), 'count_matching': ('QueryableReadRepository', 2),
             'upsert': ('ReadModelStore', 2), 'upsert_if_newer': ('ReadModelStore', 2),
             'delete': ('ReadModelStore', 2)},
}
BRANCHES = {'if_expression', 'match_expression', 'loop_expression', 'while_expression', 'for_expression',
            'async_block', 'unsafe_block', 'try_block', 'assignment_expression', 'compound_assignment_expr',
            'macro_invocation', 'function_item', 'return_expression', 'yield_expression', 'await_expression'}


def _call(module, expr):
    """Return the resolved callee or method name, its receiver and explicit arguments."""
    fn = field(expr, 'function')
    if not fn or expr.type != 'call_expression':
        return '', None, []
    args = children(field(expr, 'arguments'))
    if fn.type == 'generic_function':
        fn = field(fn, 'function')
    if fn.type == 'field_expression':
        return text(field(fn, 'field')), field(fn, 'value'), args
    return ('' if binding(fn) else module.resolve(fn)), None, args


def _borrowed(arg):
    if arg.type == 'reference_expression' and mutable(arg):
        return field(arg, 'value')
    return None


def _writer_or_reader(module, expr, role):
    name, receiver, args = _call(module, expr)
    if role == 'event' and name == PUBLISH and len(args) == 5:
        return _borrowed(args[1])
    for method, (port, size) in OPERATIONS[role].items():
        full = 'dtf_seedworks::' + port
        if name == method and len(args) == size and full in module.names.values():
            return receiver
        if name == full + '::' + method and len(args) == size + 1:
            return _borrowed(args[0])
    return None


def _origin(module, expr, occurrences, *, parameter=False, consumed=False):
    """Walk only value-preserving edges. Never follow a local used on a second path."""
    edges = []
    while expr:
        if expr.type in ('parenthesized_expression', 'try_expression'):
            if expr.type == 'try_expression':
                edges.append('?')
            expr = children(expr)[0]
        elif expr.type == 'identifier':
            local = binding(expr)
            if not local or local.type != 'let_declaration':
                break
            # One definition and one use: also rejects swap/replace through &mut.
            if occurrences[path(expr)] != 2 or (parameter and field(local, 'type')):
                return None
            expr = field(local, 'value')
        else:
            name, receiver, args = _call(module, expr)
            if name == 'map_err' and receiver and len(args) == 1:
                edges.append(name)
                expr = receiver
            elif name == 'Ok' and not receiver and len(args) == 1:
                edges.append(name)
                expr = args[0]
            else:
                break
    if parameter:
        return None if edges else expr
    # FullEventStore::new is infallible. The other constructors, policy methods
    # and direct port operations return Result. Its methods are not store methods.
    result = _call(module, expr)[0] != FULL
    for edge in reversed(edges):
        if (edge == 'Ok') == result:
            return None
        result = edge != '?'
    return None if consumed and result else expr


def _parameter(module, expr, occurrences, expected):
    origin = _origin(module, expr, occurrences, parameter=True)
    arg = binding(origin) if origin and origin.type == 'identifier' else None
    ty = field(arg, 'type')
    if not ty or arg.type != 'parameter' or ty.type != 'reference_type' or mutable(ty):
        return False
    inner = field(ty, 'type')
    if expected == 'str':
        return inner.type == 'primitive_type' and text(inner) == 'str'
    return inner.type in ('type_identifier', 'scoped_type_identifier') and module.resolve(inner) == expected


def _factory(module, expr, role, occurrences):
    name, receiver, args = _call(module, expr)
    # These are concrete library constructors. The compiler checks the Client,
    # EventLog and codec argument types; no particular connection policy is implied.
    if name in CONSTRUCTORS and CONSTRUCTORS[name] == (role, len(args)):
        return name
    method = name.rpartition('::')[2]
    if name == POLICY + '::' + method and args:
        receiver, *args = args
    elif name != method or not receiver:
        return None
    if (POLICY_METHODS.get(method) == (role, len(args))
            and _parameter(module, receiver, occurrences, POLICY)
            and _parameter(module, args[0], occurrences, 'str')
            and _parameter(module, args[-1], occurrences, 'dtf_seedworks::Cancellation')):
        return POLICY + '::' + method
    return None


def _column_generic(module, fn, factory, expr, uses):
    """The only supported generic opener takes a single C: ColumnCodec by value."""
    params = children(field(fn, 'type_parameters'))
    if (factory not in (COLUMN, POLICY + '::column_store') or len(params) != 1 or params[0].type != 'type_parameter'
            or any(item.type == 'where_clause' for item in children(fn))):
        return False
    name = path(field(params[0], 'name'))
    bounds = field(params[0], 'bounds')
    # A generic named after a library alias can redirect an apparent UFCS call.
    if (name in module.names or name in module.types or name in ('dtf_postgres', 'dtf_seedworks', 'dtf_eventbus', 'Ok')
            or not bounds or [module.resolve(b) for b in children(bounds)] != ['dtf_postgres::columns::ColumnCodec']):
        return False
    args = _call(module, expr)[2]
    codec = _origin(module, args[-1 if factory == COLUMN else -2], uses, parameter=True)
    arg = binding(codec) if codec and codec.type == 'identifier' else None
    ty = field(arg, 'type')
    return bool(ty and arg.type == 'parameter' and ty.type == 'type_identifier' and path(ty) == name)


def _entry(module, fn, role):
    body = field(fn, 'body')
    statements = children(body)
    if not statements or any(n.type == 'function_modifiers' for n in children(fn)):
        return None
    params = children(field(fn, 'parameters'))
    if any(n.type != 'let_declaration' or not field(n, 'value') or field(n, 'alternative') for n in statements[:-1]):
        return None
    variables = [field(n, 'pattern') for n in (*params, *statements[:-1])]
    if (any(not n or n.type != 'identifier' for n in variables)
            or len({path(n) for n in variables}) != len(variables)):
        return None
    tail = statements[-1]
    if tail.type == 'expression_statement':
        tail = children(tail)[0]
        if tail.type != 'return_expression':
            return None
    last_return = tail if tail.type == 'return_expression' else None
    if last_return:
        if not children(tail):
            return None
        tail = children(tail)[0]
    # Only a single unconditional opening counts. A call in a branch, macro or
    # unused closure cannot stand in for the one that supplies the returned value.
    uses = Counter()
    openings = []
    for node in walk(body):
        if node.type in BRANCHES and node != last_return:
            return None
        if node.type == 'closure_expression':
            call = node.parent.parent
            if node.parent.type != 'arguments' or _call(module, call)[0] != 'map_err':
                return None
        if node.type == 'identifier':
            uses[path(node)] += 1
        if node.type == 'call_expression':
            name = _call(module, node)[0]
            if name in CONSTRUCTORS or name.rpartition('::')[2] in POLICY_METHODS:
                openings.append(node)
    if len(openings) != 1:
        return None
    expr = _origin(module, tail, uses)
    operation = _call(module, expr)[0].rpartition('::')[2]
    target = _writer_or_reader(module, expr, role)
    if target:
        expr = _origin(module, target, uses, consumed=True)
    if expr != openings[0]:
        return None
    factory = _factory(module, expr, role, uses)
    if factory == 'dtf_postgres::read::RetainedStore::new' and operation in ('upsert', 'delete'):
        return None  # The retained view deliberately does not implement these operations.
    if field(fn, 'type_parameters') and not _column_generic(module, fn, factory, expr, uses):
        return None
    return factory


def analyze(data, events, reads):
    if (not events or not reads or isinstance(events, str) or isinstance(reads, str)
            or not all(re.fullmatch(NAME, name) for name in (*events, *reads))
            or len(set(events) | set(reads)) != len(events) + len(reads)):
        raise ValueError('Specify at least one event and one read entry, all distinct')
    source = Source(data)
    # Use the same flat, explicit import profile as the composition analyzer.
    mod = Module(source, {'dtf_postgres', 'dtf_eventbus', 'dtf_seedworks', 'Ok'})
    root = source.tree.root_node
    functions = {}
    for item in children(root):
        if item.type == 'function_item':
            name = path(field(item, 'name'))
            if name in functions or name == 'Ok':
                raise ValueError('Ambiguous function: ' + name)
            functions[name] = item
    missing = (set(events) | set(reads)) - functions.keys()
    if missing:
        raise ValueError('Missing free functions: ' + ', '.join(sorted(missing)))
    diagnostics, bindings = [], {}
    # Preserve the two original Roslyn name checks separately. A local impl
    # of a platform port, irrespective of entry selection, belongs to QG-106.
    for name, item in mod.types.items():
        if name == 'CommandDbContext' or name.endswith('ReadRepository'):
            code = 'QG301' if name == 'CommandDbContext' else 'QG302'
            diagnostics.append(diagnostic(code, 'Reserved storage type: ' + name, rule='declaration',
                                          declaration=name, **position(field(item, 'name'))))
    for role, code, entries in [('event', 'QG301', events), ('read', 'QG302', reads)]:
        for name in entries:
            fn = functions[name]
            opened = _entry(mod, fn, role)
            if opened:
                bindings[name] = opened
            else:
                diagnostics.append(diagnostic(code, f'{name}: return one dtf_postgres {role} store or use it directly',
                                              rule='binding', function=name, **position(field(fn, 'name'))))
    return {'event': list(events), 'read': list(reads), 'bindings': bindings, 'diagnostics': diagnostics}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('module', type=Path)
    parser.add_argument('--event', action='append', required=True)
    parser.add_argument('--read', action='append', required=True)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.module.is_symlink() or args.module.suffix != '.rt' or not args.module.is_file():
            raise ValueError('Expected a local .rt file')
        report = analyze(args.module.read_bytes(), args.event, args.read)
    except (ValueError, OSError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    hits = report['diagnostics']
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif hits:
        for hit in hits:
            print(f"{args.module}:{hit['line']}:{hit['column']}: error {hit['id']}: {hit['formatted']} ({hit['help']})")
    else:
        print(f'Store bindings OK: {len(args.event)} event, {len(args.read)} read')
    return int(bool(hits))


if __name__ == '__main__':
    sys.exit(main())
