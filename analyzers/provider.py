"""Check a dedicated DomainServices provider source against an independent command list.

This is an opt-in, closed syntax profile, not a search for a type called Provider.
It requires the same injected ports, request and loaded model on the path that
returns the Completion. The actual load/notify/admit behavior is tested in Rattle.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from .catalog import diagnostic
from .construction import arguments, method
from .crosscutting import generated
from .syntax import Source, bare, binding, children, constraints, external_item, field, mutable, path, position, text, uses, walk


NAME = r'[A-Za-z_][A-Za-z_0-9]*'
ENTRY = re.compile(rf'({NAME})=({NAME}):({NAME}):(expected|latest)')
BUS, SEED = 'dtf_eventbus', 'dtf_seedworks'


def _external(source, node, crate):
    return external_item(source, node, crate) if node else ''


def _ref(node, mut=False):
    if node and node.type == 'reference_type' and mutable(node) == mut:
        return field(node, 'type')
    return None


def _trait(fn, typ):
    if not typ:
        return None
    if typ.type in ('dynamic_type', 'abstract_type'):
        return field(typ, 'trait')
    name = path(typ)
    params = field(fn, 'type_parameters')
    if name and params and any(path(field(p, 'name')) == name for p in children(params)):
        bounds = [b for b in constraints(fn, name) if b.type != 'lifetime']
        if len(bounds) == 1:
            return bounds[0]
    return None


def _listener(source, fn, typ):
    bound = _trait(fn, _ref(typ, True))
    if not bound or bound.type != 'function_type':
        return False
    trait = field(bound, 'trait')
    if not trait or source.resolve(trait) not in ('FnMut', 'std::ops::FnMut', 'core::ops::FnMut'):
        return False
    inputs = children(field(bound, 'parameters'))
    return len(inputs) == 1 and _external(source, _ref(inputs[0]), SEED) == 'AggregateResult'


def _returns_completion(source, fn):
    typ = field(fn, 'return_type')
    args = field(typ, 'type_arguments')
    if (not args or len(children(args)) != 2 or 'Result' in source.types or
            source.resolve(typ) not in ('Result', 'std::result::Result', 'core::result::Result')):
        return False
    ok, err = children(args)
    return (_external(source, ok, BUS) == 'Completion' and _external(source, err, BUS) == 'DeliveryError'
            and not any(text(c) == 'async' for m in children(fn) if m.type == 'function_modifiers' for c in m.children))


def _member(expr, param, name=None):
    return (expr.type == 'field_expression' and binding(field(expr, 'value')) == param
            and (name is None or text(field(expr, 'field')) == name))


def _version(source, expr, request, mode):
    if mode == 'latest':
        return _external(source, expr, SEED) == 'Version::Latest'
    if expr.type != 'call_expression':
        return False
    args = arguments(expr)
    return (_external(source, field(expr, 'function'), SEED) == 'Version::Expected'
            and len(args) == 1 and _member(args[0], request, 'expected'))


def _delegates(source, expr, domain, operation, dto, command):
    if expr.type != 'closure_expression':
        return False
    params = children(field(expr, 'parameters'))
    call = field(expr, 'body')
    if len(params) != 1 or params[0].type != 'identifier' or call.type != 'call_expression':
        return False
    args = arguments(call)
    return (_external(source, field(call, 'function'), domain) == operation and len(args) >= 2
            and binding(args[0]) == params[0] and binding(args[1]) == command
            and all(_member(arg, dto) for arg in args[2:]))


def _check(source, fn, domain, contracts, entry):
    dto, operation, mode = entry
    params = children(field(fn, 'parameters'))
    if len(params) != 6 or not all(path(field(p, 'pattern')) for p in params):
        yield '109', 'expected six explicit parameters: queue, repository, listener, request, metadata, cancellation'
        return
    queue, repo, listener, request, command, ct = params
    q, r, callback, data, meta, cancel = (field(p, 'type') for p in params)
    ports = (_external(source, _ref(q), BUS) == 'CommandQueue'
             and _external(source, _trait(fn, _ref(r, True)), SEED) == 'ModelRepository'
             and _external(source, data, contracts) == dto and _external(source, meta, SEED) == 'Command'
             and _external(source, _ref(cancel), SEED) == 'Cancellation')
    if not ports:
        yield '109', 'expected injected library queue and repository, contract DTO, Command and Cancellation'
    if not _returns_completion(source, fn):
        yield '101', 'provider must return Result<Completion, DeliveryError> synchronously'
        return
    body = children(field(fn, 'body'))
    if len(body) not in (1, 2) or body[-1].type != 'call_expression':
        yield '101', 'expected a direct tail call, optionally after binding the provider'
        return
    call = body[-1]
    target, owner = method(call)
    args = arguments(call)
    if _external(source, bare(field(call, 'function')), BUS) == 'AggregateProvider::execute' and args:
        target, owner, args = 'execute', args[0], args[1:]
    if target != 'execute' or len(args) != 4:
        yield '101', 'expected the result of AggregateProvider::execute, not raw queue admission'
        return
    if len(body) == 2:
        decl = body[0]
        if (decl.type != 'let_declaration' or mutable(decl) or not path(field(decl, 'pattern'))
                or binding(owner) != decl or field(decl, 'type')):
            yield '101', 'the provider returned from new must be the one executed'
            return
        owner = field(decl, 'value')
    if (not owner or owner.type != 'call_expression' or len(arguments(owner)) != 3
            or _external(source, bare(field(owner, 'function')), BUS) != 'AggregateProvider::new'):
        yield '105', 'register the library provider and its observer on the executed path'
        return
    q_arg, r_arg, callback_arg = arguments(owner)
    if ports and (binding(q_arg) != queue or binding(r_arg) != repo):
        yield '109', 'pass the injected queue and model repository unchanged'
    if not _listener(source, fn, callback) or binding(callback_arg) != listener:
        yield '105', 'register the injected FnMut(&AggregateResult) on this provider'
    if not (_member(args[0], request, 'id') and _version(source, args[1], request, mode) and binding(args[2]) == ct):
        yield '102', 'load the request id and declared version with the original cancellation token'
    if not _delegates(source, args[3], domain, operation, request, command):
        yield '101', 'delegate directly to the configured operation with the loaded model and original metadata'


def analyze(file, domain_crate, contracts_crate, entries):
    if (not all(re.fullmatch(NAME, s) for s in (domain_crate, contracts_crate))
            or len({domain_crate, contracts_crate, BUS, SEED, 'self', 'super', 'crate', 'std', 'core'}) != 9):
        raise ValueError('Expected distinct external domain and contracts crates')
    commands = {}
    for entry in entries:
        match = ENTRY.fullmatch(entry)
        if not match or match[1] in commands:
            raise ValueError('Expected distinct --entry submit=Record:record:expected (or :latest)')
        commands[match[1]] = match.groups()[1:]
    if not commands or file.suffix != '.rt' or file.is_symlink() or not file.is_file():
        raise ValueError('Expected one dedicated .rt provider module and at least one entry')
    source = Source(file.read_bytes())
    root = source.tree.root_node
    if generated(source) or not children(root):
        raise ValueError('Missing handwritten provider source')
    roots = {domain_crate, contracts_crate, BUS, SEED, 'std', 'core'}
    imports = set()
    for item in children(root):
        if item.type != 'use_declaration':
            continue
        if any(c.type == 'visibility_modifier' for c in children(item)):
            raise ValueError('Provider entries cannot be re-exports')
        for alias, full in uses(field(item, 'argument')):
            if (alias == '*' or alias in imports or alias in roots or
                    (alias in ('Result', 'FnMut') and full not in ('std::result::Result', 'core::result::Result',
                                                                  'std::ops::FnMut', 'core::ops::FnMut'))):
                raise ValueError('Expected explicit imports without shadowing: ' + alias)
            imports.add(alias)
    found = {}
    declared = set()
    for item in children(root):
        if item.type == 'use_declaration' or (item.type == 'inner_attribute_item' and text(item) == '#![dialect(Rust)]'):
            continue
        if item.type != 'function_item' or any(n.type in ('attribute_item', 'inner_attribute_item', 'macro_invocation',
                                                           'use_declaration') for n in walk(item)):
            raise ValueError('Use a dedicated module with only imports and explicit, unconditional functions')
        name = path(field(item, 'name'))
        if name in declared:
            raise ValueError('Ambiguous provider entry: ' + name)
        declared.add(name)
        generics = field(item, 'type_parameters')
        if generics and any(path(field(p, 'name')) in imports | roots | {'Result', 'FnMut'} for p in children(generics)):
            raise ValueError('Generic parameter shadows a provider dependency: ' + name)
        if any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(item)):
            found[name] = item
        elif name not in commands:
            raise ValueError('Move helpers outside the dedicated provider module: ' + name)
    issues, checked = [], []
    for name in sorted(commands.keys() | found.keys()):
        fn = found.get(name)
        if not fn or name not in commands:
            problems = [('101', 'missing public entry' if not fn else 'unlisted public entry')]
        else:
            problems = list(_check(source, fn, domain_crate, contracts_crate, commands[name]))
            if not problems:
                dto, op, mode = commands[name]
                checked.append({'entry': name, 'request': dto, 'operation': op, 'version': mode})
        for gate, message in problems:
            issues.append(diagnostic('QG' + gate, f'{name}: {message}', rule='provider', entry=name,
                                     **position(field(fn, 'name') or root)))
    return {'path': file.as_posix(), 'providers': checked, 'diagnostics': issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--domain-crate', required=True)
    parser.add_argument('--contracts-crate', required=True)
    parser.add_argument('--entry', action='append', required=True, metavar='submit=Record:record:expected')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.file, args.domain_crate, args.contracts_crate, args.entry)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for issue in report['diagnostics']:
            print(f"{args.file}:{issue['line']}:{issue['column']}: error {issue['id']}: {issue['formatted']} ({issue['help']})")
    else:
        print(f"{args.file}: QG101/102/105/109 provider syntax passed ({len(report['providers'])} entries)")
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
