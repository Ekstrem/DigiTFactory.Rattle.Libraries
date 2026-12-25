"""QG-209: check an API method's authentication binding and Command.subject.

Closed profile: a direct immutable pair, immediate blank-subject rejection and
one command returned via Ok or passed to .post inside handle_command. The
injected function and authorization parameter are trust boundaries, not JWT,
DI or interprocedural data-flow proofs.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from .catalog import diagnostic
from .construction import arguments, method
from .crosscutting import generated
from .syntax import (COMMENTS, Source, children, external_item, field, local, mutable, parents, path,
                     pattern_binding, position, qualified, text, uses, walk)


AUTH = 'let (subject, grant) = authorization.and_then(self.authenticate).ok_or(401u16)?;'
REJECT = 'if subject.trim().is_empty() { return Err(401); }'
PORT = "type Authenticate = fn(&str) -> Option<(&'static str, &'static str)>;"
RESERVED = {'dtf_seedworks', 'Option', 'Result', 'Err', 'Ok', 'Authenticate', 'str', 'u16', 'format'}
MODULE_ITEMS = {'inner_attribute_item', 'use_declaration', 'type_item', 'struct_item', 'impl_item', 'function_item'}


def _tokens(node):
    if not node.child_count:
        yield text(node)
    for child in node.children:
        if child.type not in COMMENTS:
            yield from _tokens(child)


def _exact(node, template):
    # Split only our fixed templates. Compare actual Rust leaves, including punctuation.
    return list(_tokens(node)) == re.findall(r'\w+|->|\S', template)


def _port(source, fn):
    root = source.tree.root_node
    impl = fn.parent.parent
    if (impl.type != 'impl_item' or impl.parent != root or field(impl, 'trait') or
            fn.parent != field(impl, 'body') or field(fn, 'type_parameters')):
        return False
    owner = path(field(impl, 'type'))
    imports = [alias for item in children(root) if item.type == 'use_declaration'
               for alias, _ in uses(field(item, 'argument'))]
    if (len(imports) != len(set(imports)) or set(imports) & (RESERVED | {'*'}) or
            (source.types | source.functions.keys()) & (RESERVED - {'Authenticate'}) or
            any(n.type == 'type_parameter' and path(field(n, 'name')) in RESERVED for n in walk(root))):
        return False
    aliases = [n for n in children(root) if n.type == 'type_item']
    structs = [n for n in children(root) if n.type == 'struct_item' and path(field(n, 'name')) == owner]
    if len(aliases) != 1 or not _exact(aliases[0], PORT) or len(structs) != 1 or not field(structs[0], 'body'):
        return False
    fields = [n for n in children(field(structs[0], 'body')) if text(field(n, 'name')) == 'authenticate']
    return len(fields) == 1 and _exact(fields[0], 'authenticate: Authenticate')


def _consumed(source, body, decl):
    names = [n for n in walk(body) if n.type == 'identifier' and path(n) == 'command']
    if len(names) != 2 or names[1].parent.type != 'arguments' or local(names[1]) != decl:
        return False
    call = names[1].parent.parent
    if call == children(decl.parent)[-1] and _exact(call, 'Ok(command)'):
        return True
    # The controller is an import, not a particular spelling of the Write alias.
    name, controller = method(call)
    if (name != 'post' or path(controller) not in source.imports.get(source.tree.root_node, {}) or pattern_binding(controller)
            or len(arguments(call)) != 6 or arguments(call)[-2] != names[1]):
        return False
    handler = next((p for p in parents(call) if p.type == 'closure_expression'), None)
    if (not handler or handler.parent.type != 'arguments' or call.parent.type != 'match_expression'
            or field(call.parent, 'value') != call or children(field(handler, 'body')) != [call.parent.parent]):
        return False
    route = handler.parent.parent
    if route.type != 'call_expression' or route.parent.type != 'try_expression':
        return False
    result = route.parent.parent
    return (result.type == 'let_declaration' and result.parent == decl.parent
            and external_item(source, field(route, 'function'), 'dtf_seedworks') == 'handle_command'
            and len(arguments(route)) == 2 and arguments(route)[1] == handler)


def _command(source, body, auth):
    commands = [n for n in walk(body) if n.type == 'struct_expression'
                and external_item(source, field(n, 'name'), 'dtf_seedworks') == 'Command']
    if len(commands) != 1:
        return 'expected one explicit dtf_seedworks::Command'
    command, = commands
    decl = command.parent
    if (decl.type != 'let_declaration' or path(field(decl, 'pattern')) != 'command' or mutable(decl)
            or field(decl, 'type') or decl.start_byte < auth.end_byte):
        return 'bind an immutable command after authentication'
    if decl.parent != body:
        arm = decl.parent.parent
        tail = children(body)[-1]
        if (arm.type != 'match_arm' or field(arm, 'value') != decl.parent or tail.type != 'expression_statement'
                or arm.parent != field(children(tail)[0], 'body')
                or [p.type for p in children(field(arm, 'pattern'))] != ['string_literal']):
            return 'construct command directly in the method or an unguarded literal arm of its final match'
    fields = children(field(command, 'body'))
    if (len(fields) != 4 or text(field(fields[0], 'field')) != 'name' or
            not _exact(fields[1], 'subject: subject.to_string()') or
            not _exact(fields[2], 'correlation_token') or not _exact(fields[3], 'version')):
        return 'use name, subject: subject.to_string(), correlation_token, version'
    _, subject = method(field(fields[1], 'value'))
    if pattern_binding(subject, auth):
        return 'do not shadow the authenticated subject'
    if not _consumed(source, body, decl):
        return 'return Ok(command) or pass the original command once to .post inside handle_command'


def _check(source, fn):
    if not _port(source, fn):
        return 'expected an inherent method with an unshadowed authenticate: Authenticate port'
    params = children(field(fn, 'parameters'))
    header = [p for p in params if path(field(p, 'pattern')) == 'authorization']
    if (not params or params[0].type != 'self_parameter' or len(header) != 1
            or not _exact(header[0], 'authorization: Option<&str>')):
        return 'expected an immutable authorization: Option<&str> parameter'
    body = field(fn, 'body')
    statements = children(body)
    bindings = [i for i, n in enumerate(statements) if n.type == 'let_declaration' and _exact(n, AUTH)]
    if len(bindings) != 1:
        return 'expected ' + AUTH
    index, = bindings
    auth = statements[index]
    token = next(n for n in walk(auth) if path(n) == 'authorization')
    if local(token) != header[0] or any(n.type == 'self' and not _exact(n.parent.parent, 'self.routes.resolve')
                                        for stmt in statements[:index] for n in walk(stmt)):
        return 'use the original authorization parameter and injected authenticator'
    if index + 1 == len(statements) or not _exact(statements[index + 1], REJECT):
        return 'immediately reject a blank subject: ' + REJECT
    for n in walk(body):
        if (n.type.endswith('_item') or n.type in ('use_declaration', 'unsafe_block', 'assignment_expression',
                                                   'compound_assignment_expr') or
                n.type == 'macro_invocation' and path(field(n, 'macro')) != 'format'):
            return 'unsupported actor syntax: ' + n.type
        if n.type == 'return_expression':
            guarded = n.parent.type == 'match_arm' or n.parent.parent.parent.type == 'if_expression'
            if not guarded or not children(n) or path(field(children(n)[0], 'function')) != 'Err':
                return 'only conditional error returns are supported'
    return _command(source, body, auth)


def analyze(file, entry):
    if (file.suffix != '.rt' or file.is_symlink() or not file.is_file()
            or not re.fullmatch(r'[A-Za-z_]\w*::[A-Za-z_]\w*', entry)):
        raise ValueError('Expected a regular .rt file and --entry Type::method')
    source = Source(file.read_bytes())
    root = source.tree.root_node
    methods = [n for n in walk(root) if n.type == 'function_item' and qualified(n) == entry]
    fn = methods[0] if len(methods) == 1 else None
    if not fn:
        reason = 'missing or ambiguous API entry'
    elif (generated(source) or any(n.type not in MODULE_ITEMS for n in children(root))
          or any(n.type in ('attribute_item', 'macro_definition', 'mod_item') or
                 n.type == 'inner_attribute_item' and text(n) != '#![dialect(Rust)]' for n in walk(root))):
        reason = 'expected an unconditional, handwritten API module'
    else:
        reason = _check(source, fn)
    issues = [diagnostic('QG209', f'{entry}: {reason}', entry=entry, rule='actor-source',
                         **position(field(fn, 'name') or root))] if reason else []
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
        print(f'{args.file}: authenticated Command.subject syntax passed ({entry})')
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
