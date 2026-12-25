"""QG-403: one direct typed send per Journal operation, on the returned path.

Closed profile, not call-graph inference. Follow the sibling API modules from
registration to the two application calls. Trust the linked crates (notably
the synchronous FnOnce ports), injected callbacks and the compiler's types.
"""

import argparse
import json
import sys
from pathlib import Path

from .catalog import diagnostic
from .construction import arguments, method
from .crosscutting import generated
from .syntax import COMMENTS, Source, children, field, mutable, path, position, text, uses, walk


class _Violation(Exception):
    pass


def _require(ok, reason):
    if not ok:
        raise _Violation(reason)


def _form(node):
    """Token boundaries for short paths, patterns and projections; literals are atomic."""
    parts = []
    stack = [node] if node else []
    while stack:
        n = stack.pop()
        if n.type in COMMENTS:
            continue
        if not n.child_count or n.type.endswith('_literal'):
            parts.append(text(n))
        else:
            stack.extend(reversed(n.children))
    return ' '.join(parts)


def _call(node, name, arity):
    _require(node and node.type == 'call_expression' and _form(field(node, 'function')) == name
             and len(arguments(node)) == arity, f'expected direct {name.replace(" ", "")} with {arity} arguments')
    return arguments(node)


def _forward(node, name, *expected):
    args = _call(node, name, len(expected))
    _require(tuple(map(_form, args)) == expected, f'pass the original arguments to {name.replace(" ", "")}')


def _try(node):
    _require(node and node.type == 'try_expression', 'propagate the result with ?')
    return children(node)[0]


def _adapt(node, name):
    """Peel one fallible adapter, never a nested or discarded receiver."""
    call = _try(node)
    fn = field(call, 'function')
    _require(call.type == 'call_expression' and fn.type == 'field_expression'
             and text(field(fn, 'field')) == name and len(arguments(call)) == 1, f'expected .{name}(…)?')
    return field(fn, 'value'), arguments(call)[0]


def _mapped(node):
    receiver, mapper = _adapt(node, 'map_err')
    _require(mapper.type == 'closure_expression' and _form(field(mapper, 'parameters')) == '| _ |'
             and field(mapper, 'body').type == 'integer_literal', 'map errors directly to status codes')
    return receiver


def _struct(node, name):
    _require(node and node.type == 'struct_expression' and _form(field(node, 'name')) == name,
             f'expected a direct {name} construction')
    values = {}
    for member in children(field(node, 'body')):
        key = field(member, 'field')
        value = field(member, 'value')
        if member.type == 'shorthand_field_initializer':
            key = value = children(member)[0]
        _require(key and value and text(key) not in values, f'unexpected {name} initializer')
        values[text(key)] = _form(value)
    return values


def _match(node):
    if node.type == 'expression_statement' and node.children[-1].type != ';':
        node = children(node)[0]
    _require(node.type == 'match_expression', 'expected a returned match')
    arms = children(field(node, 'body'))
    values = {_form(field(a, 'pattern')): field(a, 'value') for a in arms}
    _require(len(values) == len(arms) and all(values.values()), 'ambiguous match arms')
    return field(node, 'value'), values


def _reject(node):
    if node.type == 'expression_statement':
        node = children(node)[0]
    return (node.type == 'return_expression' and children(node)
            and _call(children(node)[0], 'Err', 1)[0].type == 'integer_literal')


def _bindings(statements, names, guards=()):
    """A straight-line scope. Only conditional error exits may precede the send."""
    result = {}
    for stmt in statements:
        if stmt.type == 'expression_statement' and children(stmt)[0].type == 'if_expression':
            guard = children(stmt)[0]
            checks = children(field(guard, 'consequence'))
            _require(_form(field(guard, 'condition')) in guards and not field(guard, 'alternative')
                     and len(checks) == 1 and _reject(checks[0]), 'unexpected action guard')
            continue
        name, value = _form(field(stmt, 'pattern')), field(stmt, 'value')
        _require(stmt.type == 'let_declaration' and not mutable(stmt) and not field(stmt, 'type')
                 and not field(stmt, 'alternative') and value and name not in result,
                 'expected unique immutable action bindings')
        if name == '_' and value.type == 'string_literal':
            continue
        result[name] = value
    _require(result.keys() == set(names), 'missing or unexpected bindings; expected ' + ', '.join(names))
    return result


def _prelude(stmts):
    auth = '( subject , grant )'
    lets = _bindings(stmts, ('target', auth, 'operation', 'id', 'text', 'fields', 'ct'),
                     ('subject . trim ( ) . is_empty ( )', 'grant != operation', 'id == [ 0 ; 16 ]'))
    target, errors = _adapt(lets['target'], 'map_err')
    _forward(target, 'self . routes . resolve', 'method', 'path')
    _require(errors.type == 'closure_expression'
             and _form(field(errors, 'parameters')) == '| error |', 'resolve the original HTTP request')
    error, statuses = _match(field(errors, 'body'))
    reasons = ('InvalidPath', 'NotFound', 'MethodNotAllowed', 'Ambiguous')
    _require(_form(error) == 'error' and all(v.type == 'integer_literal' for v in statuses.values())
             and set(statuses) == {'MatchError :: ' + name for name in reasons},
             'expected direct route error mapping')
    _require(_form(lets['operation']) == 'target . route . operation_id'
             and _form(lets['id']) == 'target . parameter ( "id" ) . and_then ( guid :: parse ) . ok_or ( 400u16 ) ?'
             and _form(lets[auth]) == 'authorization . and_then ( self . authenticate ) . ok_or ( 401u16 ) ?'
             and _form(lets['ct']) == 'Cancellation :: new ( )', 'use the resolved operation, id, actor and token')
    parsed, arms = _match(lets['fields'])
    _forward(_mapped(lets['text']), 'std :: str :: from_utf8', 'body')
    _forward(parsed, 'json :: parse', 'text')
    obj = 'Ok ( Json :: Object ( fields ) )'
    _require(list(arms) == [obj, '_'] and _form(arms[obj]) == 'fields' and _reject(arms['_']),
             'use the original JSON fields')


def _number(value, key):
    width = 'i64' if key == 'expected' else 'i32'
    _require(_form(_mapped(value)) == f'number ( & fields , "{key}" ) ? . parse :: < {width} > ( )',
             f'expected the original {key} field')


def _write(body):
    _require(len(body) == 1, 'return the Write.post match directly')
    post, arms = _match(body[0])
    _forward(post, 'Write . post', 'self . queue', 'self . store', 'self . listener', 'input', 'command', '& ct')
    success = 'Ok ( receipt )'
    _require(success in arms, 'return the successful write receipt')
    recorded, = _call(arms.pop(success), 'Ok', 1)
    _require(_struct(recorded, 'Recorded') == {'version': 'receipt . result . candidate ( ) . key ( ) . version'},
             'return the recorded version from the receipt')
    for pattern, result in arms.items():
        _require(pattern in ('Ok ( receipt ) if receipt . result . outcome ( ) == Outcome :: Exception',
                             'Err ( DeliveryError :: Load ( StoreError :: Conflict ) )',
                             'Err ( DeliveryError :: Durable ( error ) ) if ( self . conflict ) ( & error )',
                             'Err ( _ )')
                 and _call(result, 'Err', 1)[0].type == 'integer_literal', 'unsupported write result mapping')


def _read(body):
    _require(len(body) == 3 and body[0].type == 'let_declaration' and mutable(body[0])
             and _form(field(body[0], 'pattern')) == 'reader' and not field(body[0], 'alternative')
             and not field(body[0], 'type') and _form(_mapped(field(body[0], 'value'))) == 'self . view . lock ( )',
             'read directly through the locked view')
    row = _bindings(body[1:2], ('row',))['row']
    result, missing = _adapt(row, 'ok_or')
    reader, key, search, ct = _call(_mapped(result), 'Read . post', 4)
    _require(missing.type == 'integer_literal' and _form(reader) == '& mut * reader' and _form(key) == 'input . id'
             and _struct(search, 'Search') == {'minimum': 'input . minimum'} and _form(ct) == '& ct',
             'pass input.id and input.minimum to Read.post')
    found, = _call(body[2], 'Ok :: < Found , u16 >', 1)
    model, = _call(found, 'Found :: from', 1)
    _require(_form(_call(model, 'RecordReadModel :: from', 1)[0]) == 'row', 'return the selected row')


def _response(tail, fields):
    macro, = _call(tail, 'Ok', 1)
    _require(macro.type == 'macro_invocation' and _form(field(macro, 'macro')) == 'format', 'return the handler reply')
    # Macro arguments are token trees, not Rust call expressions. Admit only field projections.
    tokens = [c for c in children(macro)[-1].children if c.type not in COMMENTS]
    expected = [part for key in fields for part in (',', 'reply', '.', key)]
    _require(len(tokens) > 2 and tokens[1].type == 'string_literal'
             and [text(t) for t in tokens[2:-1]] == expected, 'format only the original reply fields')


def _action(block, command):
    _require(block.type == 'block' and len(children(block)) >= 2, 'missing action body')
    *prefix, send, tail = children(block)
    call = _try(_bindings([send], ('reply',))['reply'])
    role = 'command' if command else 'query'
    request, handler = _call(call, ':: dtf_seedworks :: handle_' + role, 2)
    _require(handler.type == 'closure_expression' and _form(field(handler, 'parameters')) == '| input |'
             and field(handler, 'body').type == 'block' and not field(handler, 'return_type')
             and not any(c.type == 'async' for c in handler.children), 'expected a synchronous |input| handler')
    body = children(field(handler, 'body'))
    if command:
        stamp = '( correlation_token , version )'
        lets = _bindings(prefix, ('expected', 'amount', stamp, 'command', 'input'),
                         ('fields . len ( ) != 2', 'expected < 0'))
        for key in ('expected', 'amount'):
            _number(lets[key], key)
        _require(_form(lets[stamp]) == '( self . stamp ) ( )' and _struct(lets['command'], 'Command') == {
            'name': 'operation . to_string ( )', 'subject': 'subject . to_string ( )',
            'correlation_token': 'correlation_token', 'version': 'version'}, 'use the original command metadata')
        _require(_form(request) == 'input' and _struct(lets['input'], 'Record') == {
            k: k for k in ('id', 'expected', 'amount')}, 'send the original Record')
        _write(body)
        _response(tail, ('version',))
    else:
        lets = _bindings(prefix, ('minimum',), ('fields . len ( ) != 1',))
        _number(lets['minimum'], 'minimum')
        _require(_struct(request, 'Find') == {'id': 'id', 'minimum': 'minimum'}, 'send the original Find')
        _read(body)
        _response(tail, ('amount', 'version'))


def _public(item):
    return any(c.type == 'visibility_modifier' and _form(c) == 'pub' for c in children(item))


def _module(source, name, functions, imports):
    root = source.tree.root_node
    nodes = list(walk(root))
    declarations = [item for item in children(root) if item.type == 'use_declaration']
    aliases = [alias for item in declarations for alias, _ in uses(field(item, 'argument'))]
    actual = source.imports.get(root, {})
    reserved = {'Ok', 'Err', 'Some', 'format', 'std', 'dtf_seedworks', 'journal_application'}
    reserved.update(target.partition('::')[0] for target in imports.values())
    _require(len(aliases) == len(set(aliases)) and not set(aliases) & (reserved | {'*'})
             and imports.items() <= actual.items() and not source.globs, f'{name}: unexpected API imports')
    allowed = {'use_declaration', 'inner_attribute_item', 'struct_item', 'impl_item', 'type_item', 'function_item'}
    if name == 'lib':
        allowed.add('mod_item')
        # uses() normalizes away leading ::; a sibling export is not an external crate.
        exports = {alias for item in declarations if _public(item)
                   for alias, _ in uses(field(item, 'argument'))}
        _require('Api' in exports and not any(n.type == 'scoped_identifier' and not field(n, 'path')
                                              for item in declarations for n in walk(item)),
                 'export the local Program as Api and use local controllers')
    _require(not generated(source) and all(n.type in allowed for n in children(root)), f'{name}: unexpected API items')
    protected = reserved | imports.keys()
    for n in nodes:
        if (n.type in ('attribute_item', 'macro_definition', 'function_modifiers', 'unsafe_block',
                       'assignment_expression', 'compound_assignment_expr', 'async_block',
                       'loop_expression', 'while_expression', 'for_expression')
                or n.type == 'inner_attribute_item' and text(n) != '#![dialect(Rust)]'
                or n.type == 'macro_invocation' and (name != 'Program' or path(field(n, 'macro')) != 'format')
                or n.type in ('type_parameter', 'const_parameter') and path(field(n, 'name')) in protected
                or (n.type.endswith('_item') or n.type == 'use_declaration') and n.parent != root
                and not (n.type == 'function_item' and n.parent.parent.type == 'impl_item')):
            raise _Violation(f'{name}: unsupported {n.type}')
    methods = [n for n in nodes if n.type == 'function_item']
    _require(len(methods) == len(functions) and source.functions.keys() == set(functions)
             and all(not field(n.parent.parent, 'trait') for n in methods), f'{name}: missing or ambiguous methods')
    return {key: children(field(fn, 'body')) for key, fn in source.functions.items()}


def _entry(source, bodies):
    _require(_public(source.functions['Program::new']) and _public(source.functions['Program::handle']),
             'expected public Program::new and Program::handle')
    new = bodies['Program::new']
    _require(len(new) == 3 and _form(new[0]) == 'let mut health = HealthChecks :: new ( ) ;'
             and new[1].type == 'expression_statement', 'expected a direct Program construction')
    expect = children(new[1])[0]
    name, dependency = method(expect)
    _require(name == 'expect' and len(arguments(expect)) == 1 and arguments(expect)[0].type == 'string_literal',
             'expected direct health registration')
    _forward(dependency, 'health . add_dependency', '"journal"', '& [ "ready" ]', 'ready')
    instance, = _call(new[-1], 'Ok', 1)
    ports = ('queue', 'store', 'view', 'listener', 'authenticate', 'stamp', 'conflict')
    params = children(field(source.functions['Program::new'], 'parameters'))
    _require(tuple(path(field(p, 'pattern')) for p in params) == (*ports, 'ready')
             and _struct(instance, 'Self') == dict({p: p for p in ports}, health='health', routes='routes ( ) ?'),
             'construct Program with the registered routes and injected ports')
    handle = bodies['Program::handle']
    _require(len(handle) == 2 and handle[0].type == 'expression_statement', 'expected health check then dispatch')
    guard = children(handle[0])[0]
    condition = field(guard, 'condition')
    _require(guard.type == 'if_expression' and condition.type == 'let_condition' and not field(guard, 'alternative')
             and _form(field(condition, 'pattern')) == 'Some ( response )'
             and _form(field(guard, 'consequence')) == '{ return response ; }', 'only health checks may bypass dispatch')
    _forward(field(condition, 'value'), 'self . health . map_health_checks',
             'method', 'path', '& Cancellation :: new ( )')
    dispatch, responses = _match(handle[-1])
    _forward(dispatch, 'self . dispatch', 'method', 'path', 'authorization', 'body')
    _require(set(responses) == {'Ok ( data )', 'Err ( status )'}
             and _struct(responses['Ok ( data )'], 'Response') == dict(body='data . into_bytes ( )', status='200')
             and _struct(responses['Err ( status )'], 'Response') == dict(body='Vec :: new ( )', status='status'),
             'return the result of dispatch from handle')


def _program(source):
    functions = ('Program::dispatch', 'Program::handle', 'Program::new', 'number')
    imports = {key: 'super::' + key for key in ('Read', 'Write', 'Search', 'routes')}
    imports.update({key: f'journal_contracts::{key}::{key}' for key in ('Find', 'Found', 'Recorded', 'RecordReadModel')})
    imports.update(Record='journal_contracts::Record', Command='dtf_seedworks::Command',
                   Cancellation='dtf_seedworks::Cancellation', guid='dtf_serialization::guid',
                   json='dtf_serialization::json', Json='dtf_serialization::json::Json',
                   Routes='dtf_crosscutting::routing::Routes', Response='dtf_crosscutting::http::Response',
                   HealthChecks='dtf_crosscutting::health::HealthChecks')
    bodies = _module(source, 'Program', functions, imports)
    _require(source.types == {'Program', 'Authenticate'}, 'expected a single Program type and Authenticate port')
    for key in functions[:2]:
        params = children(field(source.functions[key], 'parameters'))
        _require([_form(p) for p in params] == ['& mut self', 'method : & str', 'path : & str',
                                                 'authorization : Option < & str >', 'body : & [ u8 ]'],
                 f'{key}: expected the original request parameters')
    # Also count references outside the proven call sites: function values, UFCS,
    # use aliases, additional sends before dispatch, and macro token trees.
    refs = [text(n).removeprefix('r#') for n in walk(source.tree.root_node)
            if n.type in ('identifier', 'field_identifier')]
    for key, count in (('handle_command', 1), ('handle_query', 1), ('post', 2), ('dispatch', 2), ('format', 2)):
        _require(refs.count(key) == count, f'unexpected number of {key} references')
    _entry(source, bodies)
    number = bodies['number']
    params = children(field(source.functions['number'], 'parameters'))
    _require(len(number) == 1 and [path(field(p, 'pattern')) for p in params] == ['fields', 'key'],
             'expected direct number extraction')
    lookup, data = _match(number[0])
    _require(_form(lookup) == 'fields . get ( & key . to_string ( ) )'
             and list(data) == ['Some ( Json :: Number ( n ) )', '_']
             and _form(next(iter(data.values()))) == 'Ok ( n . as_str ( ) )'
             and _call(data['_'], 'Err', 1)[0].type == 'integer_literal', 'read the requested JSON number')
    body = bodies['Program::dispatch']
    _require(body, 'missing dispatch body')
    _prelude(body[:-1])
    operation, arms = _match(body[-1])
    _require(_form(operation) == 'operation' and set(arms) == {'"Record"', '"Find"', '_'} and list(arms)[-1] == '_'
             and _call(arms['_'], 'Err', 1)[0].type == 'integer_literal', 'expected unguarded Record and Find actions')
    _action(arms['"Record"'], True)
    _action(arms['"Find"'], False)


def _sibling(file, name):
    other = file.with_name(name + '.rt')
    _require(other.is_file() and not other.is_symlink(), f'missing regular sibling {other.name}')
    return Source(other.read_bytes())


def _controller(file, name, operation):
    source = _sibling(file, name)
    route, post = name + '::route', name + '::post'
    command = operation == 'Record'
    imports = (dict(Record='journal_contracts::Record', JournalProvider='journal_services::JournalProvider')
               if command else dict(Search='super::Search'))
    bodies = _module(source, name, (route, post), dict(imports, Route='dtf_crosscutting::routing::Route'))
    markers = [source.resolve(field(n, 'trait')) for n in children(source.tree.root_node)
               if n.type == 'impl_item' and path(field(n, 'type')) == name and field(n, 'trait')]
    _require(source.types == {name} and markers == ['dtf_crosscutting::routing::ApiController']
             and len(bodies[route]) == 1 and _struct(bodies[route][0], 'Route').get('operation_id') == f'"{operation}"',
             f'{name}: route must identify {operation}')
    for node in walk(bodies[route][0]):
        _require(node.type not in ('block', 'return_expression', 'closure_expression')
                 and (node.type != 'call_expression' or _form(field(node, 'function')) == 'Operation :: Command'),
                 f'{name}: unexpected logic in the route declaration')
    params = children(field(source.functions[post], 'parameters'))
    inputs = ('queue', 'store', 'listener', 'input', 'metadata', 'ct') if command else ('view', 'id', 'body', 'ct')
    _require(params and _form(params[0]) == '& self' and tuple(path(field(p, 'pattern')) for p in params[1:]) == inputs,
             f'{name}: expected the original post parameters')
    body = bodies[post]
    if command:
        _require(len(body) == 2, 'expected a provider and one application command')
        provider = _bindings(body[:1], ('provider',))['provider']
        _forward(provider, 'JournalProvider :: new', 'queue', 'store', 'listener')
        _forward(body[1], 'journal_application :: record', 'provider', 'input', 'metadata', 'ct')
    else:
        _require(len(body) == 1, 'expected one application query')
        _forward(body[0], 'journal_application :: query', 'view', 'id', 'body . minimum', 'ct')


def _links(file):
    lib = _sibling(file, 'lib')
    aliases = dict(Api='Program', Write='CommandController', Read='QueryController', Search='Filter')
    exports = {alias: name + '::' + name for alias, name in aliases.items()}
    routes = _module(lib, 'lib', ('routes',), dict(exports, Routes='dtf_crosscutting::routing::Routes'))['routes']
    modules = [n for n in children(lib.tree.root_node) if n.type == 'mod_item']
    _require(len(modules) == 4 and {_form(n) for n in modules} == {f'mod {name} ;' for name in aliases.values()}
             and len(routes) == 4 and _form(routes[0]) == 'let mut routes = Routes :: new ( ) ;'
             and {_form(r) for r in routes[1:-1]} == {f'routes . register ( & {key} , {key} :: route ( ) ) ? ;'
                                                     for key in ('Write', 'Read')}
             and _form(routes[-1]) == 'Ok ( routes )', 'register both exported controllers in lib.rt')
    _controller(file, 'CommandController', 'Record')
    _controller(file, 'QueryController', 'Find')


def analyze(file, entry):
    parts = entry.split('::')
    if (file.suffix != '.rt' or file.is_symlink() or not file.is_file() or len(parts) != 2
            or not all(p.isidentifier() and p[0].isascii() for p in parts)):
        raise ValueError('Expected a regular .rt file and --entry Type::method')
    source = Source(file.read_bytes())
    issues = []
    try:
        _require(file.name == 'Program.rt' and entry == 'Program::dispatch', 'expected Journal Program::dispatch')
        _program(source)
        _links(file)
    except _Violation as exc:
        at = field(source.functions.get(entry), 'name') or source.tree.root_node
        issues.append(diagnostic('QG403', f'{entry}: {exc}', entry=entry, rule='action-send', **position(at)))
    return {'path': file.as_posix(), 'entry': entry, 'diagnostics': issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('file', type=Path)
    parser.add_argument('--entry', required=True, action='append')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    if len(args.entry) != 1:
        parser.error('expected one --entry Type::method')
    entry, = args.entry
    try:
        report = analyze(args.file, entry)
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for d in report['diagnostics']:
            print(f"{args.file}:{d['line']}:{d['column']}: {d['severity']} {d['id']}: {d['formatted']} ({d['help']})")
    else:
        print(f'{args.file}: one typed send per action passed ({entry})')
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
