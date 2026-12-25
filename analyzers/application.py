"""Check a dedicated Application module against independently assigned handler roles.

Each normal command consumes a concrete DomainServices port. A returned admission
is not a receipt. Query reads and domain construction have separate diagnostics.
This syntax profile does not infer a service's canvas, DI graph or storage effects.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import handler_logic, query_ports
from .catalog import diagnostic
from .construction import arguments, method
from .crosscutting import generated
from .syntax import Source, bare, children, field, local, mutable, path, position, text, uses, walk


NAME = r'[A-Za-z_][A-Za-z_0-9]*'
COMMAND = re.compile(rf'({NAME})=({NAME}):({NAME}):({NAME})')
EXCEPTION = re.compile(rf'({NAME})=({NAME})')
BUS, SEED = 'dtf_eventbus', 'dtf_seedworks'
RESERVED = {BUS, SEED, 'std', 'core', 'self', 'super', 'crate', 'Result'}


def _roles(commands, queries, exceptions):
    roles = {}
    for role, entries, pattern in (('command', commands, COMMAND), ('query', queries, re.compile(f'({NAME})')),
                                   ('no-aggregate', exceptions, EXCEPTION)):
        for raw in entries:
            match = pattern.fullmatch(raw)
            if not match or match[1] in roles or match[1] == '_':
                raise ValueError(f'Expected unique, explicit {role} binding: {raw}')
            roles[match[1]] = (role, *match.groups()[1:])
    if not roles:
        raise ValueError('Declare at least one handler')
    return roles


def _module(file, services, contracts):
    roots = RESERVED | {services, contracts}
    if (len(roots) != len(RESERVED) + 2 or not all(re.fullmatch(NAME, s) for s in (services, contracts))
            or file.suffix != '.rt' or file.is_symlink() or not file.is_file()):
        raise ValueError('Expected a dedicated .rt module and two distinct external crate names')
    source = Source(file.read_bytes())
    if generated(source) or any(p.endswith(('.Domain.Tests', '.IntegrationTests')) for p in file.parts):
        raise ValueError('Expected handwritten production handlers')
    imports, functions = set(), {}
    for item in children(source.tree.root_node):
        if item.type == 'inner_attribute_item' and text(item) == '#![dialect(Rust)]':
            continue
        if item.type == 'use_declaration':
            if any(c.type == 'visibility_modifier' for c in children(item)):
                raise ValueError('Re-exports cannot witness Application handlers')
            for alias, full in uses(field(item, 'argument')):
                if (alias in imports or alias == '*' or alias in roots and not (
                        alias == 'Result' and full in ('std::result::Result', 'core::result::Result'))):
                    raise ValueError('Expected explicit imports without shadowing: ' + alias)
                imports.add(alias)
            continue
        if item.type != 'function_item' or any(n != item and n.type in (
                'function_item', 'use_declaration', 'mod_item', 'attribute_item', 'inner_attribute_item',
                'macro_invocation', 'macro_definition', 'type_item', 'struct_item', 'enum_item', 'trait_item', 'impl_item')
                for n in walk(item)):
            raise ValueError('Use only explicit imports and unconditional top-level functions')
        name = path(field(item, 'name'))
        if name in functions:
            raise ValueError('Ambiguous handler: ' + name)
        functions[name] = item
    if not functions:
        raise ValueError('Empty Application module')
    for name, fn in functions.items():
        params = field(fn, 'type_parameters')
        if params and any(path(field(p, 'name')) in imports | roots for p in children(params)):
            raise ValueError('Generic parameter shadows a port: ' + name)
    return source, functions


def _direct(types, node, expected):
    return node is not None and node.type in ('type_identifier', 'generic_type', 'scoped_type_identifier') and (
        types.resolve(node) == expected)


def _reply(types, fn):
    reply = field(fn, 'return_type')
    args = field(reply, 'type_arguments')
    if not args or len(children(args)) != 2 or types.resolve(reply) not in (
            'Result', 'std::result::Result', 'core::result::Result'):
        return False
    ok, err = children(args)
    return _direct(types, ok, BUS + '::Receipt') and _direct(types, err, BUS + '::DeliveryError')


def _forwarded(types, fn, params, owner, operation):
    # Accept direct chaining or a single immutable binding for the admission.
    statements = children(field(fn, 'body'))
    if len(statements) not in (1, 2):
        return False
    tail = statements[-1]
    asynchronous = any(text(c) == 'async' for m in children(fn) if m.type == 'function_modifiers' for c in m.children)
    if asynchronous:
        if tail.type != 'await_expression':
            return False
        tail = children(tail)[0]
    terminal = 'receive' if asynchronous else 'wait'
    name, admission = method(tail)
    if name != terminal or arguments(tail):
        return False
    if len(statements) == 2:
        decl = statements[0]
        if (decl.type != 'let_declaration' or not path(field(decl, 'pattern')) or mutable(decl)
                or field(decl, 'type') or local(admission) != decl):
            return False
        admission = field(decl, 'value')
    if not admission or admission.type != 'try_expression':
        return False
    call = children(admission)[0]
    if call.type != 'call_expression':
        return False
    name, receiver = method(call)
    args = arguments(call)
    if receiver is not None:
        if name != operation:
            return False
        args = [receiver, *args]
    elif types.resolve(bare(field(call, 'function'))) != owner + '::' + operation:
        return False
    return [local(arg) for arg in args] == params


def _command(types, fn, contracts, services, spec):
    _, dto, port, operation = spec
    params = children(field(fn, 'parameters'))
    owner = services + '::' + port
    if not params or not _direct(types, field(params[0], 'type'), owner):
        yield '210', 'inject ' + owner + ' as the first, by-value argument'
        return
    if len(params) != 4 or any(not path(field(p, 'pattern')) or mutable(p) for p in params):
        yield '202', 'expected just the provider, request, command metadata and cancellation'
        return
    _, request, metadata, ct = (field(p, 'type') for p in params)
    if not (_direct(types, request, contracts + '::' + dto) and _direct(types, metadata, SEED + '::Command')
            and ct.type == 'reference_type' and not mutable(ct)
            and _direct(types, field(ct, 'type'), SEED + '::Cancellation') and _reply(types, fn)):
        yield '202', 'expected the contract request, Command, &Cancellation and Result<Receipt, DeliveryError>'
    elif not _forwarded(types, fn, params, owner, operation):
        yield '202', f'forward unchanged inputs to {owner}::{operation}, then return wait() or receive().await'


def _scope(types, fn, services, providers, role):
    names = set().union(*(types.names(field(p, 'type'), nested=True) for p in children(field(fn, 'parameters'))))
    if any(n == BUS + '::AggregateProvider' or n in providers or
           (n.startswith(services + '::') and n.endswith('Provider')) for n in names):
        yield '211', 'inject aggregate providers only into a declared aggregate command'
    if role[0] == 'no-aggregate':
        if (names & query_ports.FORBIDDEN or any(n.startswith(services + '::') for n in names) or
                any(n.type == 'call_expression' or (n.type in ('identifier', 'scoped_identifier', 'type_identifier') and
                    types.resolve(n).split('::')[0] in (services, BUS)) for n in walk(field(fn, 'body')))):
            yield '210', 'no-aggregate exception requires a local action without provider, queue or other calls'
        else:
            yield '210W', 'review explicitly declared command without an aggregate: ' + role[1]


def analyze(file, services, contracts, commands=(), queries=(), exceptions=()):
    roles = _roles(commands, queries, exceptions)
    source, functions = _module(file, services, contracts)
    types = query_ports.PortTypes(source, {services, contracts})
    providers = {services + '::' + spec[2] for spec in roles.values() if spec[0] == 'command'}
    issues, checked = [], []
    for name in sorted(roles.keys() | functions.keys()):
        spec = roles.get(name, ('undeclared',))
        role = spec[0]
        fn = functions.get(name)
        start = len(issues)
        public = fn and any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(fn))
        if role == 'undeclared' or not public:
            code = '204' if role == 'query' else '202'
            reason = 'undeclared helper or handler' if role == 'undeclared' else 'missing public handler'
            issues.append(diagnostic('QG' + code, f'{name}: {reason}', rule='inventory', entry=name,
                                     **position(field(fn, 'name') or source.tree.root_node)))
        if not fn:
            continue
        checks = (_command(types, fn, contracts, services, spec) if role == 'command' else
                  _scope(types, fn, services, providers, spec))
        for rule, reason in checks:
            issues.append(diagnostic('QG' + rule, f'{name}: {reason}', rule='handler-ports', entry=name,
                                     **position(field(fn, 'name'))))
        for check in (query_ports.diagnostics(source, fn, role == 'query'), handler_logic.diagnostics(source, fn)):
            issues.extend(dict(item, entry=name) for item in check)
        if not any(d['severity'] == 'error' for d in issues[start:]):
            checked.append({'entry': name, 'role': role, 'binding': list(spec[1:])})
    return {'path': file.as_posix(), 'handlers': checked, 'diagnostics': issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--services-crate', required=True)
    parser.add_argument('--contracts-crate', required=True)
    parser.add_argument('--command', action='append', default=[], metavar='record=Record:JournalProvider:record')
    parser.add_argument('--query', action='append', default=[], metavar='query')
    parser.add_argument('--no-aggregate', action='append', default=[], metavar='refresh=cache_only')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.file, args.services_crate, args.contracts_crate, args.command, args.query, args.no_aggregate)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for d in report['diagnostics']:
            print(f"{args.file}:{d['line']}:{d['column']}: {d['severity']} {d['id']}: {d['formatted']} ({d['help']})")
    else:
        print(f"{args.file}: Application handler syntax passed ({len(report['handlers'])} entries)")
    return int(any(d['severity'] == 'error' for d in report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
