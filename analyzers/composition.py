"""QG-310/404/405/406: explicit synchronous Full ES wiring, not a DI container.

Pass the root of a single compiled crate and a fresh `bazel query
--output=streamed_jsonproto //package:all` dump. Only direct dependencies of
the selected target are checked; build the target separately with pinned repos.
QG-310 compares ordinary, case-sensitive schema literals on the command and
projection DSN path. It does not resolve schema constants, database aliases
or session-local names (pg_temp), or inspect the external query caller's DSN.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import dependencies, projections
from .catalog import diagnostic
from .syntax import Source, children, field, mutable, path, position, text, walk


POLICY = 'dtf_postgres::connect::ConnectPolicy'
OPEN = 'dtf_postgres::connect::OpenError::Store'
CT = 'dtf_seedworks::Cancellation'
PROJECT = '::dtf_eventbus::publish_projected'
NAME = r'[A-Za-z_][A-Za-z_0-9]{0,62}'
REQUIRED = {'//seedworks:dtf_seedworks', '//serialization:dtf_serialization',
            '//eventbus:dtf_eventbus', '//postgres:dtf_postgres'}


def graph(module, target, lines):
    label = dependencies._label(target)
    package = label.partition(':')[0]
    root = next((p for p in module.resolve(strict=True).parents if (p / 'MODULE.bazel').is_file()), None)
    if not package.startswith('//') or not root or module.is_symlink() or module.suffix != '.rt':
        raise ValueError('Expected a local crate root under MODULE.bazel')
    roots = {}
    crates = dependencies._rules(lines, {package: 'Composition'}, roots=roots)
    if label not in crates or module.resolve().relative_to(root).as_posix() != package[2:] + '/' + roots[label]:
        raise ValueError('The selected target does not own this root')
    return crates[label]


def _arguments(call):
    return children(field(call, 'arguments')) if call and call.type == 'call_expression' else []


def _receiver(call, method):
    fn = field(call, 'function')
    if fn and fn.type == 'field_expression' and text(field(fn, 'field')) == method:
        return field(fn, 'value')
    return None


def _tried(value):
    return children(value)[0] if value and value.type == 'try_expression' else None


def _tokens(node):
    # Inspect expressions, not text in comments or inside a macro argument.
    if not node:
        return ''
    if node.type in ('line_comment', 'block_comment'):
        return ''
    if not node.children or node.type == 'string_literal':
        return text(node)
    return ''.join(_tokens(c) for c in node.children)


def _parameters(mod, fn, types):
    params = children(field(fn, 'parameters'))
    names = [path(field(p, 'pattern')) for p in params]
    if (len(params) != len(types) or len(set(names)) != len(names) or not all(names)
            or text(children(fn)[0]) != 'pub' or field(fn, 'type_parameters')
            or any(c.type == 'function_modifiers' for c in children(fn))):
        return None
    for arg, expected in zip(params, types):
        ty = field(arg, 'type')
        if mutable(arg) or field(arg, 'pattern').type != 'identifier':
            return None
        if expected.startswith('&'):
            if ty.type != 'reference_type' or mutable(ty):
                return None
            ty, expected = field(ty, 'type'), expected[1:]
        if expected == 'str':
            if ty.type != 'primitive_type' or text(ty) != 'str':
                return None
        elif ty.type == 'generic_type':
            args = children(field(ty, 'type_arguments'))
            if len(args) != 1 or mod.resolve(field(ty, 'type')) + '<' + mod.resolve(args[0]) + '>' != expected:
                return None
        elif ty.type not in ('type_identifier', 'scoped_type_identifier') or mod.resolve(ty) != expected:
            return None
    return names


def _linear(fn, args, mutability):
    statements = children(field(fn, 'body'))
    names = []
    for item, mut in zip(statements, mutability):
        pattern = field(item, 'pattern')
        if (item.type != 'let_declaration' or not pattern or pattern.type != 'identifier'
                or mutable(item) != mut or field(item, 'alternative')):
            return None
        names.append(path(pattern))
    if len(statements) != len(mutability) + 1 or len(set(names + args)) != len(names + args):
        return None
    return names, [field(s, 'value') for s in statements[:-1]], statements[-1]


def _sql_name(arg):
    # postgres::identifier quotes these names; case is significant. No expressions or escapes.
    literal = text(arg)
    return literal[1:-1] if re.fullmatch(f'"{NAME}"', literal) else None


def _read_location(mod, view, query):
    params = _parameters(mod, view, ['&' + POLICY, '&str', '&' + CT])
    read = _parameters(mod, query, ['&' + POLICY, '&str', 'dtf_seedworks::Guid', '&' + CT])
    if not params or not read:
        return []
    parts = _linear(query, read, [True])
    body = children(field(view, 'body'))
    if not parts or len(body) != 1:
        return []
    policy, dsn, ct = params
    args = _arguments(body[0])
    if (path(_receiver(body[0], 'read_store')) != policy or len(args) != 6
            or args[0].type != 'identifier' or path(args[0]) != dsn
            or path(args[4]) not in mod.types or path(args[5]) != ct):
        return []
    (reader,), (value,), result = parts
    policy, dsn, key, ct = read
    if (_tokens(value) != f'open_view({policy},{dsn},{ct}).map_err(read_error)?'
            or _tokens(result) != f'{reader}.get({key},{ct})'):
        return []
    return args[1:4]


def _writer_schema(mod, args, parts):
    policy, dsn, _, ct = args
    (registry, codec, _, _), (init, factory, value, _), _ = parts
    call = _tried(value)
    actual = _arguments(call)
    inputs = _arguments(factory)
    register = _receiver(_tried(init), 'map_err')
    if (path(_receiver(call, 'event_store')) == policy and len(actual) == 4
            and [text(actual[0]), text(actual[2]), text(actual[3])] == [dsn, codec, ct]
            and mod.resolve(field(factory, 'function')) == 'dtf_serialization::Serializer::create_default'
            and len(inputs) == 2 and path(inputs[1]) == registry and bool(path(inputs[0]))
            and mod.resolve(field(register, 'function')) == mod.resolve(inputs[0]) + '::registry'
            and not _arguments(register)):
        return _sql_name(actual[1])
    return None


def _binding(mod, args, parts, context, handler):
    policy, dsn, event, _ = args
    (_, _, store, subscriber), (_, _, _, init), tail = parts
    publish = _receiver(tail, 'map_err')
    params = _arguments(tail)
    if (not publish or _tokens(field(publish, 'function')) != PROJECT or len(params) != 1
            or mod.resolve(params[0]) != OPEN):
        return 'QG405'
    actual = _arguments(publish)
    if len(actual) != 5 or any(a.type != 'reference_expression' or mutable(a) != mut or
            text(field(a, 'value')) != name for a, name, mut in zip(actual, (context, store, subscriber), (False, True, True))):
        return 'QG406'
    if [text(a) for a in actual[3:]] != ['wrong_context', event]:
        return 'QG406'
    if not init or init.type != 'struct_expression' or path(field(init, 'name')) != handler:
        return 'QG406'
    fields = children(field(init, 'body'))
    if sorted(_tokens(f) for f in fields) != sorted(['policy:*' + policy, 'dsn:' + dsn + '.to_string()']):
        return 'QG406'
    return None


def _apply(closure, event, token):
    block = field(closure, 'body')
    params = field(closure, 'parameters')
    if not block or block.type != 'block' or not params or len(children(params)) != 1:
        return False
    target = text(children(params)[0])
    body = children(block)
    if len(body) < 3 or body[0].type != 'let_declaration' or _tokens(body[-1]) != 'Ok(())':
        return False
    # Bind both ends of the scope; do not infer correctness of the delta or the version policy here.
    if _tokens(field(body[0], 'value')) != f'{target}.get({event}.id(),&{token}).map_err(backend)?':
        return False
    if body[-2].type != 'expression_statement':
        return False
    write = _receiver(_tried(children(body[-2])[0]), 'map_err')
    args = _arguments(write)
    if text(_receiver(write, 'upsert_if_newer')) != target or len(args) != 2 or _tokens(args[1]) != '&' + token:
        return False
    if args[0].type != 'struct_expression' or text(field(args[0], 'name')) != 'Row':
        return False
    fields = {_tokens(f) for f in children(field(args[0], 'body'))}
    return (fields == {'id:' + event + '.id()', 'version:' + event + '.command().version', 'data'}
            and all(n.type == 'let_declaration' or n.type == 'expression_statement'
                    and children(n)[0].type == 'if_expression' for n in body[:-2])
            and sum(n.type == 'field_identifier' and text(n) == 'upsert_if_newer' for n in walk(block)) == 1)


def _scope(mod, handler):
    # Select the actual trait method, never a look-alike inherent method.
    observers = mod.roles(handler, projections.OBSERVER)
    if len(observers) != 1:
        return False
    fn = children(field(observers[0], 'body'))[0]
    event = path(field(children(field(fn, 'parameters'))[1], 'pattern'))
    body = children(field(fn, 'body'))
    if len(body) != 2 or body[0].type != 'let_declaration' or mutable(body[0]):
        return False
    token = path(field(body[0], 'pattern'))
    args = _arguments(body[1])
    return (bool(token) and bool(event) and mod.resolve(field(field(body[0], 'value'), 'function')) == CT + '::new'
            and _tokens(field(body[1], 'function')) == '::dtf_eventbus::with_scope'
            and len(args) == 2 and args[1].type == 'closure_expression'
            and _tokens(args[0]) == '||open_view(&self.policy,&self.dsn,&' + token + ').map_err(read_error).map_err(backend)'
            and _apply(args[1], event, token))


def analyze(data, deps, *, command, query, context, handler, value, schema, view):
    location = view.split('.')
    required = (command, query, 'open_view', 'wrong_context', 'read_error', 'backend')
    if (len(set(required)) != len(required) or len(location) != 3 or not all(
            re.fullmatch(NAME, name) for name in (*required, schema, *location))):
        raise ValueError('Expected distinct entry names, a schema and schema.table.column')
    source = Source(data)
    root = source.tree.root_node
    mod = projections.Module(source, {'dtf_postgres', 'dtf_eventbus', 'dtf_seedworks', 'dtf_serialization'})
    roles = projections.analyze(data, context, value, 'dtf_postgres::Error', [handler])
    functions = [item for item in children(root) if item.type == 'function_item']
    if (sorted(path(field(item, 'name')) for item in functions) != sorted(required)
            or any(n.type in ('macro_invocation', 'async_block') or n.type == 'function_item'
                   and n.parent != root and n.parent.type != 'declaration_list' for n in walk(root))):
        raise ValueError('Expected one flat synchronous program and its declared entry points')
    entry, lookup, factory = (source.functions[name] for name in required[:3])
    issues = {}

    def reject(code, message, item):
        issues.setdefault(code, diagnostic(code, message, **position(field(item, 'name'))))

    # Deliberately positive allow-list: a renamed or apparently harmless second
    # transport is still an undeclared edge. Never infer the graph from imports.
    direct = [dep for dep in deps if dep not in dependencies.RUNTIME]
    canonical = [next((dep[len(p):] for p in dependencies.PLATFORM if dep.startswith(p + '//')), dep) for dep in direct]
    if '//postgres:dtf_postgres' not in canonical:
        reject('QG404', 'Missing PostgreSQL library dependency', entry)
    if ('//eventbus:dtf_eventbus' not in canonical or set(canonical) - REQUIRED or len(canonical) != len(set(canonical))
            or any(re.search('masstransit|rabbitmq', text(n).replace('_', ''), re.I) for n in walk(root)
                   if n.type in ('identifier', 'type_identifier', 'field_identifier'))):
        reject('QG405', 'Expected the platform bus and no other transport or undeclared dependency', entry)
    if not {'//seedworks:dtf_seedworks', '//serialization:dtf_serialization'} <= set(canonical):
        reject('QG404', 'Expected direct SeedWorks and serialization dependencies', entry)
    read_args = _read_location(mod, factory, lookup)
    read_at = [_sql_name(arg) for arg in read_args]
    if read_at != location:
        reject('QG404', 'Query must use the declared read store, key and cancellation', lookup)
    args = _parameters(mod, entry, ['&' + POLICY, '&str', '&dtf_seedworks::DomainEvent<' + value + '>', '&' + CT])
    parts = _linear(entry, args, [False, False, True, True]) if args else None
    write_schema = _writer_schema(mod, args, parts) if parts else None
    if write_schema != schema:
        reject('QG404', 'Expected a direct Full ES factory with the supplied policy, DSN, codec and cancellation', entry)
    binding_error = _binding(mod, args, parts, context, handler) if parts else None
    if binding_error:
        reject(binding_error, 'Return publish_projected with the selected context, original event, writer and handler', entry)
    # No hidden second call or alias outside the selected tail expression.
    calls = [n for n in walk(root) if n.type == 'identifier' and path(n) == 'publish_projected']
    if len(calls) != 1 or not parts:
        reject('QG405', 'Expected exactly one direct publish_projected in the command entry', entry)
    if roles or not _scope(mod, handler):
        reject('QG406', 'Bind both observer roles and open the same view in a new delivery scope', mod.types[handler])
    elif not binding_error and read_at and all(read_at) and write_schema == read_at[0]:
        # The handler forwards the command DSN to open_view. Compare the actual
        # factory literals, not the independent manifest checked by QG404.
        issues['QG310'] = diagnostic('QG310', f'Command and read stores share PostgreSQL schema "{write_schema}" '
                                    'on the same DSN; use separate schemas', **position(read_args[0]))
    return [issues[key] for key in sorted(issues)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('module', type=Path)
    parser.add_argument('dump', type=Path)
    flags = ('command', 'query', 'context', 'handler', 'value', 'schema', 'view')
    for flag in ('target', *flags):
        parser.add_argument('--' + flag, required=True, action='append')
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--deny-warnings', action='store_true')
    args = parser.parse_args(argv)
    try:
        if any(len(getattr(args, key)) != 1 for key in ('target', *flags)):
            raise ValueError('Specify each manifest field exactly once')
        target = args.target[0]
        with args.dump.open(encoding='utf-8') as stream:
            deps = graph(args.module, target, stream)
        hits = analyze(args.module.read_bytes(), deps, **{key: getattr(args, key)[0] for key in flags})
    except (OSError, ValueError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({'target': target, 'dependencies': sorted(deps), 'diagnostics': hits}, ensure_ascii=False))
    elif not hits:
        print(f'Composition OK: {target} {args.command[0]}/{args.query[0]}, {args.context[0]} -> {args.view[0]}')
    else:
        for item in hits:
            print(f"{args.module}:{item['line']}:{item['column']}: {item['severity']} {item['id']}: "
                  f"{item['formatted']} ({item['help']})")
    return int(any(item['severity'] == 'error' or args.deny_warnings for item in hits))


if __name__ == '__main__':
    sys.exit(main())
