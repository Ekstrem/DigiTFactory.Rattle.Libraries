"""Match hand-written InternalContracts against a separate command/query/MV inventory.

Run on the actual compiled root. A flat module graph and explicit imports make the
contract identities checkable without a type checker or macro expansion. The extra
mapping check deliberately accepts only a direct From<Model> field projection.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from .catalog import diagnostic
from .crosscutting import generated
from .syntax import Source, children, field, join, path, position, text, uses, walk


NAME = r'[A-Za-z][A-Za-z0-9_]*'
SCALARS = {'bool', 'i8', 'i16', 'i32', 'i64', 'u8', 'u16', 'u32', 'u64', 'f32', 'f64', 'String', 'Guid'}
RESERVED = (SCALARS - {'Guid'}) | {'dtf_seedworks', 'Option', 'Self', 'From', 'std', 'core', 'crate', 'super', 'self'}
ACTORS = {'actor', 'actorid', 'owner', 'ownerid', 'clientid', 'subject', 'subjectid', 'subjectname', 'sub', 'userid'}


def _public(node):
    return any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(node))


def _manifest(commands, queries, columns, events):
    requests, views = {}, {}
    for role, declarations, pattern in (('CommandRequest', commands, rf'({NAME})=({NAME})'),
                                         ('QueryRequest', queries, rf'({NAME})=({NAME}):({NAME})')):
        for value in declarations:
            m = re.fullmatch(pattern, value)
            if not m or m[1] in requests:
                raise ValueError('Expected unique request binding: ' + value)
            requests[m[1]] = (role, m[2], m[3] if role == 'QueryRequest' else None)
    for value in columns:
        name, _, raw = value.partition('=')
        if not re.fullmatch(NAME, name) or name in views:
            raise ValueError('Expected unique read model: ' + name)
        views[name] = {}
        for spec in raw.split(','):
            key, _, typ = spec.partition(':')
            scalar = typ.removesuffix('?')
            if not re.fullmatch(NAME, key) or key in views[name] or scalar not in SCALARS:
                raise ValueError('Expected unique column name:scalar or name:scalar?: ' + spec)
            views[name][key] = typ
    if {model for _, _, model in requests.values() if model} != set(views):
        raise ValueError('Supply one independent column list for each selected read model')
    if (len(set(events)) != len(events) or any(not re.fullmatch(NAME, e) for e in events)
            or commands and not events or not requests):
        raise ValueError('Declare requests and the distinct event payloads of commands')
    groups = [set(requests), {r for _, r, _ in requests.values()}, set(views), set(events)]
    if sum(map(len, groups)) != len(set.union(*groups)):
        raise ValueError('A request, response, read model and event must be distinct contracts')
    return requests, views


class Module:
    def __init__(self, file, prefix):
        if file.is_symlink() or not file.is_file() or file.suffix != '.rt':
            raise ValueError(f'Expected a local .rt module: {file}')
        self.file, self.prefix = file, prefix
        source = Source(file.read_bytes())
        self.items = children(source.tree.root_node)
        self.names = {}
        if generated(source):
            raise ValueError('Generated contracts cannot witness a binding')
        for node in walk(source.tree.root_node):
            if node.type in ('attribute_item', 'inner_attribute_item'):
                if text(node) != '#![dialect(Rust)]' and not re.fullmatch(
                        r'#\[derive\(\s*(?:Clone|Copy|Debug|PartialEq|Eq)(?:,\s*(?:Clone|Copy|Debug|PartialEq|Eq))*\s*\)\]', text(node)):
                    raise ValueError('Cannot resolve attributes or conditional DTOs: ' + text(node))
            if node.type in ('macro_invocation', 'macro_definition', 'extern_crate_declaration', 'use_wildcard'):
                raise ValueError('Use explicit, unconditional contract types')
        for node in self.items:
            if node.type == 'use_declaration':
                if any(c.type == 'visibility_modifier' for c in children(node)):
                    raise ValueError('Re-exports cannot witness a contract')
                for alias, full in uses(field(node, 'argument')):
                    if alias in RESERVED or alias in self.names or alias == '*':
                        raise ValueError('Shadowed or ambiguous import ' + alias)
                    self.names[alias] = full
            elif node.type not in ('struct_item', 'impl_item', 'mod_item', 'attribute_item', 'inner_attribute_item'):
                raise ValueError('Unsupported contract declaration: ' + node.type)

    def resolve(self, node):
        raw = path(node)
        if not raw:
            return ''
        if not text(node).startswith('::'):
            seen = set()
            while (head := raw.partition('::')[0]) in self.names:
                if head in seen:
                    raise ValueError('Cyclic contract import: ' + head)
                seen.add(head)
                raw = join(self.names[head], raw.partition('::')[2])
        if raw.startswith('crate::') or raw.startswith('super::') and self.prefix:
            tail = raw.partition('::')[2]
            return raw if tail.partition('::')[0] in RESERVED else tail
        if raw.startswith(('dtf_seedworks::', 'std::', 'core::')) or raw in RESERVED:
            return raw
        return join(self.prefix, raw.removeprefix('self::'))

    def scalar(self, node, optional=True):
        if node.type == 'primitive_type' and text(node) in SCALARS:
            return text(node)
        resolved = self.resolve(node)
        if node.type in ('type_identifier', 'scoped_type_identifier'):
            if resolved == 'dtf_seedworks::Guid':
                return 'Guid'
            if resolved in ('String', 'std::string::String'):
                return 'String'
        if optional and node.type == 'generic_type' and resolved in ('Option', 'std::option::Option', 'core::option::Option'):
            args = children(field(node, 'type_arguments'))
            if len(args) == 1 and (value := self.scalar(args[0], False)):
                return value + '?'
        return None


def _index(root):
    main = Module(root, '')
    mods = [main]
    for node in main.items:
        if node.type == 'mod_item':
            name = path(field(node, 'name'))
            if not (_public(node) and re.fullmatch(NAME, name)) or field(node, 'body') or name in RESERVED:
                raise ValueError('Declare public sibling modules by name')
            mods.append(Module(root.parent / (name + '.rt'), name))
    if {m.file for m in mods} != set(root.parent.rglob('*.rt')):
        raise ValueError('Disconnected or nested sources in the contract package')
    types, traits = {}, {}
    for mod in mods:
        for node in mod.items:
            if node.type == 'mod_item' and mod.prefix:
                raise ValueError('Use a flat contract package')
            if node.type != 'struct_item':
                continue
            name = path(field(node, 'name'))
            if name in RESERVED or name in types or name in mod.names or field(node, 'type_parameters'):
                raise ValueError('Expected unique, concrete contract types: ' + name)
            types[name] = mod, node
            traits[name] = {}
    for mod in mods:
        for node in mod.items:
            if node.type != 'impl_item' or not field(node, 'trait'):
                continue
            owner = path(field(node, 'type'))
            trait = mod.resolve(field(node, 'trait'))
            if owner not in types or types[owner][0] != mod or field(node, 'type_parameters') or trait in traits[owner]:
                raise ValueError('Co-locate concrete, unique implementations: ' + owner)
            traits[owner][trait] = node
    return types, traits


def _fields(entry):
    mod, node = entry
    body = field(node, 'body')
    if not _public(node) or not body or body.type != 'field_declaration_list':
        return None
    result = {}
    for item in children(body):
        key = text(field(item, 'name')).removeprefix('r#')
        if item.type != 'field_declaration' or not _public(item) or key in result:
            return None
        result[key] = mod.scalar(field(item, 'type'))
    return result


def _maps(entry, impl, source, expected):
    """Account for every assignment, even when two columns have the same type."""
    if not impl:
        return False
    mod, _ = entry
    args = field(field(impl, 'trait'), 'type_arguments')
    methods = children(field(impl, 'body'))
    if (not args or len(children(args)) != 1 or mod.resolve(children(args)[0]) != source
            or len(methods) != 1 or methods[0].type != 'function_item' or path(field(methods[0], 'name')) != 'from'):
        return False
    fn = methods[0]
    params, body = children(field(fn, 'parameters')), children(field(fn, 'body'))
    if len(params) != 1 or len(body) != 1 or body[0].type != 'struct_expression':
        return False
    param = path(field(params[0], 'pattern'))
    if not param or path(field(body[0], 'name')) != 'Self':
        return False
    assignments = children(field(body[0], 'body'))
    if {text(field(item, 'field')) for item in assignments} != set(expected) or len(assignments) != len(expected):
        return False
    for item in assignments:
        value = field(item, 'value')
        if (item.type != 'field_initializer' or not value or value.type != 'field_expression'
                or path(field(value, 'value')) != param or text(field(value, 'field')) != text(field(item, 'field'))):
            return False
    return True


def analyze(root, commands=(), queries=(), columns=(), events=()):
    if root.parent.is_symlink() or not re.fullmatch(NAME + r'\.InternalContracts', root.parent.name):
        raise ValueError('Run against the product root in Context.InternalContracts')
    requests, views = _manifest(commands, queries, columns, events)
    types, traits = _index(root)
    missing = (set(requests) | {r for _, r, _ in requests.values()}) - types.keys()
    if missing:
        raise ValueError('Missing declarations: ' + ', '.join(sorted(missing)))
    issues = []

    def full(name):
        return join(types[name][0].prefix, name) if name in types else ''

    def issue(code, name, message, at=None):
        mod, node = types.get(name, (None, None))
        issues.append(diagnostic('QG' + code, message, contract=name, path=mod.file.name if mod else root.name,
                                 **(position(at or field(node, 'name')) if node else {'line': 1, 'column': 1})))

    for name in sorted(types.keys() | views.keys() | set(events)):
        impls = traits.get(name, {})
        roles = {role for role in ('CommandRequest', 'QueryRequest') if 'dtf_seedworks::' + role in impls}
        request = impls.get('dtf_seedworks::Request')
        if name not in requests and (roles or request or name.endswith(('Command', 'Query'))):
            raise ValueError('Undeclared request: ' + name)
        if name in requests:
            mod, node = types[name]
            role, reply, view = requests[name]
            results = [field(n, 'type') for n in children(field(request, 'body'))
                       if n.type == 'type_item' and path(field(n, 'name')) == 'Response'] if request else []
            if (not _public(node) or roles != {role} or len(results) != 1 or mod.resolve(results[0]) != full(reply)
                    or results[0].type not in ('type_identifier', 'scoped_type_identifier') or not _public(types[reply][1])):
                issue('201', name, f'Expected {role} and Request<Response = {reply}> from SeedWorks')
            fields = _fields(types[name])
            if fields is None or None in fields.values() or 'dtf_seedworks::ValueObject' in impls:
                issue('206', name, 'Use named public scalar request fields, not value objects or nested payloads')
            if field(node, 'body'):
                for item in children(field(node, 'body')):
                    key = field(item, 'name')
                    if text(key).removeprefix('r#').replace('_', '').casefold() in ACTORS:
                        issue('209', name, 'Actor identity must come from authentication, not a request field', key)
            if view:
                model = _fields(types[view]) if view in types else None
                if (views[view] != model or _fields(types[reply]) != model
                        or not _maps(types[reply], traits[reply].get('From'), full(view), views[view])):
                    issue('205', reply, f'Expected direct field mapping from {view}: {views[view]}')
        if name in views or name in events:
            fields = _fields(types[name]) if name in types else None
            if not fields or name in views and 'dtf_seedworks::ReadModel' not in impls:
                issue('501', name, 'Declare the public event payload or marked read model in InternalContracts')
        elif 'dtf_seedworks::ReadModel' in impls or name.endswith(('Event', 'ReadModel')):
            raise ValueError('Unlisted event or read model: ' + name)
    return {'requests': requests, 'columns': views, 'events': list(events), 'diagnostics': issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    for flag in ('command', 'query', 'columns', 'event'):
        parser.add_argument('--' + flag, action='append', default=[])
    parser.add_argument('--json', action='store_true')
    parser.add_argument('--deny-warnings', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root, args.command, args.query, args.columns, args.event)
    except (ValueError, OSError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for d in report['diagnostics']:
            print(f"{d['path']}:{d['line']}:{d['column']}: {d['severity']} {d['id']}: {d['formatted']} ({d['help']})")
        if not report['diagnostics']:
            print(f"DTO contracts OK: {len(args.command)} commands, {len(args.query)} queries, "
                  f"{len(args.columns)} selections, {len(args.event)} event payloads")
    return int(any(d['severity'] == 'error' or args.deny_warnings for d in report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
