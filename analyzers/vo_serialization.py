"""QG-311: find raw SeedWorks value data reaching dtf_serialization::json::stringify.

This is a local syntax check, not a Rust type checker. It follows named function
inputs, common payload builders and a few assignments in source order. Unknown
conversions preserve provenance, so review DTO transforms and helper wrappers.
It does not expand macros, inspect other files' bodies, follow arbitrary aliases
of mutable state, prove control flow or validate the registry or wire format.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import NamedTuple

from . import domain_types
from .catalog import diagnostic
from .resilience import FileTypes
from .service_tree import sources
from .syntax import SCOPES, bare, children, field, join, parents, path, position, text


SEED = 'dtf_seedworks::'
WIRE = 'dtf_serialization::'
VALUES, MODEL, EVENT, RESULT, VO = (SEED + n for n in ('Values', 'Model', 'DomainEvent', 'AggregateResult', 'ValueObject'))
KEYED = SEED + 'KeyedEvent'
SERIALIZER, SCALAR, JSON = (WIRE + n for n in ('Serializer', 'Scalar', 'json'))
SINK = JSON + '::stringify'
GLOBS = {name.rpartition('::')[2]: name.rpartition('::')[0]
         for name in (VALUES, MODEL, EVENT, RESULT, VO, SERIALIZER, SCALAR, JSON, SINK)}


class _Value(NamedTuple):
    kind: str = ''
    raw: str = ''


def _raw(items):
    return next((v.raw for v in items if v.raw), '')


class _Types(FileTypes):
    def __init__(self, source, nodes):
        self.traits = domain_types.Traits.local(nodes)
        self.values = self.traits.matching(VO)
        self.ports = self.values | {KEYED}
        super().__init__(source)

    def bound(self, items, seen):
        return VO if any(self.nominal(item, seen) in self.values for item in items) else ''

    def nominal(self, node, seen=(), *, owned=False):
        resolved = super().nominal(node, seen, owned=owned)
        if node and node.type in ('type_identifier', 'generic_type', 'scoped_type_identifier',
                                  'identifier', 'scoped_identifier'):
            if name := self.traits.file_marker(node, resolved, self.ports):
                return name
        if not resolved:
            return ''
        # Also recognize a module alias used in a second import and relevant
        # wildcard exports. Do not equate arbitrary local json modules with ours.
        if path(node) == resolved or not resolved.startswith((SEED, WIRE)):
            for scope in parents(node):
                if scope.type == 'mod_item':
                    break
                if scope.type not in SCOPES:
                    continue
                imports = self.source.imports.get(scope, {})
                head, _, tail = resolved.partition('::')
                if head in imports:
                    resolved = join(imports[head], tail)
                    break
                if head in self.source.types or head in self.source.functions:
                    break
                if GLOBS.get(head) in self.source.globs.get(scope, ()):
                    resolved = join(GLOBS[head], resolved)
                    break
        if resolved.startswith((SEED, WIRE)) and (resolved.partition('::')[0] in self.source.types
                                                or path(node).startswith(('crate::', 'self::', 'super::'))):
            return ''
        return resolved


class _Flow:
    def __init__(self, source, nodes):
        self.active = set(nodes)
        self.types = _Types(source, nodes)
        self.values = self.types.values | {SCALAR}
        self.members = {(owner, text(field(m, 'name'))): field(m, 'type')
                        for owner, item in self.types.structs.items() if field(item, 'body')
                        for m in children(field(item, 'body')) if m.type == 'field_declaration'}
        self.sinks = []

    def typed(self, kind):
        if kind == VALUES:
            return _Value(kind, 'Values')
        if kind in self.values:
            return _Value(kind, 'ValueObject')
        return _Value(kind)

    def binding(self, name):
        return next((scope for scope in reversed(self.scopes) if name in scope), None)

    def declared(self, node):
        while node and node.type == 'reference_type':
            node = field(node, 'type')
        kind = self.types.nominal(node)
        args = field(node, 'type_arguments')
        if args and children(args) and kind in ('Option', 'Vec', 'Result', 'std::option::Option', 'std::vec::Vec',
                                                'std::result::Result'):
            return self.declared(children(args)[0])
        return self.typed(kind)

    def bind(self, pattern, value):
        if not pattern:
            return
        if pattern.type in ('identifier', 'self', 'shorthand_field_identifier'):
            self.scopes[-1][text(pattern).removeprefix('r#')] = value
        elif pattern.type == 'parameter':
            declared = self.declared(field(pattern, 'type'))
            self.bind(field(pattern, 'pattern'), _Value(declared.kind, declared.raw or value.raw))
        elif pattern.type.endswith('_pattern'):
            # bind() borrows through Option. Preserve the view when extracting
            # Some(view), but don't infer types of unrelated tuple members.
            some = pattern.type == 'tuple_struct_pattern' and path(field(pattern, 'type')) in ('Some', 'Option::Some')
            view = value.kind == KEYED and (pattern.type == 'match_pattern' or some)
            for part in children(pattern):
                if part not in (field(pattern, 'type'), field(pattern, 'condition')):
                    self.bind(part, value if view else _Value(raw=value.raw))

    def block(self, body, pattern=None, value=_Value()):
        self.scopes.append({})
        self.bind(pattern, value)
        result = self.visit(body)
        self.scopes.pop()
        return result

    def closure(self, node, value):
        self.scopes.append({})
        for arg in children(field(node, 'parameters')):
            self.bind(arg, value)
        result = self.visit(field(node, 'body'))
        self.scopes.pop()
        return result

    def call(self, node):
        fn = bare(field(node, 'function'))
        receiver = bare(field(fn, 'value')) if fn.type == 'field_expression' else None
        if receiver:
            obj = self.visit(receiver)
            owner, method = obj.kind, text(field(fn, 'field')).removeprefix('r#')
            target = join(owner, method)
        else:
            obj = _Value()
            target = self.visit(fn).kind
            owner, _, method = target.rpartition('::')
            if fn.type == 'scoped_identifier':
                owner = self.types.nominal(field(fn, 'path')) or owner
        slot = _Value(raw=obj.raw) if method in ('map', 'filter', 'filter_map', 'for_each', 'flat_map') else _Value()
        args = [self.closure(a, slot) if a.type == 'closure_expression' else self.visit(a)
                for a in children(field(node, 'arguments'))]
        if target == SINK and args:
            self.sinks.append((node, args[0].raw))
        if owner == SERIALIZER:
            if method == 'serialize':
                return _Value()  # A transport may wrap the serialized string in another JSON document.
            if method in ('new', 'create_default'):
                return _Value(SERIALIZER)
            if method in ('deserialize', 'deserialize_with_legacy'):
                return self.typed(VALUES)
        if (owner in (EVENT, RESULT) and method == 'changes') or (owner == MODEL and method == 'values'):
            return _Value(VALUES, owner.split('::')[-1] + '::' + method)
        if (owner == MODEL and method in ('empty', 'new', 'from_key', 'candidate', 'with')
                or owner == RESULT and method in ('before', 'candidate')):
            return _Value(MODEL)
        if owner == KEYED and method == 'bind' and not receiver and len(args) == 2:
            return _Value(KEYED)  # A borrowed view; only event() exposes the DomainEvent.
        if owner in (RESULT, KEYED) and method == 'event':
            return _Value(EVENT)
        if owner == VALUES and method in ('len', 'is_empty', 'contains_key', 'keys'):
            return _Value()
        if receiver and method in ('as_ref', 'borrow', 'clone', 'expect', 'unwrap', 'to_owned'):
            return obj
        if receiver and method in ('insert', 'push', 'extend', 'append') and _raw(args):
            scope = self.binding(path(receiver))
            if scope is not None:
                scope[path(receiver)] = _Value(owner, _raw(args))
        known = self.types.source.functions.get(target)
        declared = self.declared(field(known, 'return_type'))
        if owner == SCALAR and method in ('Text', 'Int', 'Bool'):
            return self.typed(SCALAR)
        if method in ('new', 'default') and owner in self.values | {VALUES}:
            return self.typed(owner)
        return _Value(declared.kind, declared.raw or obj.raw or _raw(args))

    def visit(self, node):
        if node is None or node not in self.active:
            return _Value()
        kind = node.type
        if kind in ('function_item', 'macro_invocation', 'use_declaration', 'type_item', 'attribute_item'):
            return _Value()
        if kind in ('reference_expression', 'parenthesized_expression', 'generic_function'):
            return self.visit(bare(node))
        if kind in ('identifier', 'self', 'scoped_identifier'):
            scope = self.binding(path(node))
            return scope[path(node)] if scope is not None else _Value(self.types.nominal(node))
        if kind == 'let_declaration':
            data = self.visit(field(node, 'value'))
            declared = self.declared(field(node, 'type'))
            self.bind(field(node, 'pattern'), _Value(declared.kind or data.kind, declared.raw or data.raw))
            return _Value()
        if kind == 'assignment_expression':
            data = self.visit(field(node, 'right'))
            name = path(field(node, 'left'))
            scope = self.binding(name)
            if scope is not None:
                # Preserve potential earlier writes in other branches; a fresh let shadows them.
                scope[name] = _Value(data.kind or scope[name].kind, data.raw or scope[name].raw)
            return _Value()
        if kind == 'block':
            self.scopes.append({})
            result = _Value()
            for part in children(node):
                result = self.visit(part)
            self.scopes.pop()
            return result
        if kind == 'for_expression':
            self.block(field(node, 'body'), field(node, 'pattern'), self.visit(field(node, 'value')))
            return _Value()
        if kind == 'closure_expression':
            return self.closure(node, _Value())
        if kind == 'match_expression':
            value = self.visit(field(node, 'value'))
            results = [self.block(field(arm, 'value'), field(arm, 'pattern'), value)
                       for arm in children(field(node, 'body')) if arm.type == 'match_arm']
            return _Value(raw=_raw(results))
        if kind == 'if_expression':
            condition = field(node, 'condition')
            data = self.visit(field(condition, 'value') if condition.type == 'let_condition' else condition)
            yes = self.block(field(node, 'consequence'), field(condition, 'pattern'), data)
            no = self.visit(field(node, 'alternative'))
            return _Value(raw=yes.raw or no.raw)
        if kind == 'field_expression':
            obj = self.visit(field(node, 'value'))
            member = self.members.get((obj.kind, text(field(node, 'field'))))
            declared = self.declared(member)
            return _Value(declared.kind, declared.raw or obj.raw)
        if kind == 'call_expression':
            return self.call(node)
        parts = [self.visit(part) for part in children(node)]
        if kind in ('try_expression', 'unary_expression') and parts:
            return parts[0]
        if kind == 'struct_expression':
            struct = self.typed(self.types.nominal(field(node, 'name')))
            return _Value(struct.kind, struct.raw or _raw(parts))
        return _Value(raw=_raw(parts))

    def inspect(self, fn):
        self.scopes = [{}]
        for param in children(field(fn, 'parameters')):
            if param.type == 'self_parameter':
                owner = next((p for p in parents(fn) if p.type == 'impl_item'), None)
                self.scopes[0]['self'] = self.typed(self.types.nominal(field(owner, 'type')))
            else:
                self.bind(param, _Value())
        self.visit(field(fn, 'body'))


def analyze(root):
    root = Path(root)
    report = dict(root=root.as_posix(), files=[], excluded={}, sinks=0, diagnostics=[])
    for relative, source, nodes in sources(root, report):
        flow = _Flow(source, nodes)
        for item in nodes:
            if item.type == 'function_item':
                flow.inspect(item)
        report['sinks'] += len(flow.sinks)
        for node, origin in sorted(flow.sinks, key=lambda pair: pair[0].start_byte):
            if origin:
                fn = next(p for p in parents(node) if p.type == 'function_item')
                message = f'Raw {origin} data reaches json::stringify; use dtf_serialization::Serializer::serialize'
                report['diagnostics'].append(diagnostic('QG311', message, rule='raw-vo-json', origin=origin,
                    function=path(field(fn, 'name')), path=relative, **position(node)))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('root', type=Path, metavar='DIR')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root)
    except (OSError, ValueError, RecursionError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    issues = report['diagnostics']
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for item in issues:
            print(f"{item['path']}:{item['line']}:{item['column']}: error QG311: {item['formatted']}")
        print(f"QG311: {len(report['files'])} files, {report['sinks']} JSON calls, {len(issues)} errors, "
              f"{len(report['excluded'])} files excluded")
    return int(bool(issues))


if __name__ == '__main__':
    sys.exit(main())
