"""QG-305/306: one versioned row per event stream in a compiled, explicitly selected projector.

Check free functions taking (&mut store, &event, &cancellation), or the body of
an EventObserver::on_next scoped via with_scope. This is a positive syntax
profile, not reachability, a macro expander or a proof of merge semantics.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import projections
from .catalog import diagnostic
from .composition import CT, _arguments, _receiver, _tokens, _tried
from .crosscutting import generated
from .syntax import Source, children, constraints, external_item, field, mutable, path, position, text, walk


READ = 'dtf_postgres::read::ReadStore'
VERSIONED_STORES = {READ, 'dtf_postgres::columns::ColumnStore'}
PORTS = {'dtf_seedworks::ReadRepository', 'dtf_seedworks::ReadModelStore'}
GUARD, PORT = 'QG305', 'QG306'
ERRORS = {GUARD: 'Expected the current version, stale and predecessor checks, then atomic upsert of command.version',
          PORT: 'Expected a direct projection through both read ports on the same store, event key and cancellation'}
WRITES = {'upsert', 'upsert_if_newer', 'delete', 'mark_deleted', 'query', 'execute', 'project_delta', 'save'}


def _let(item):
    pattern = field(item, 'pattern')
    if item.type == 'let_declaration' and pattern and pattern.type == 'identifier' and not mutable(item):
        return text(pattern)
    return ''


def _conditional(fn):
    previous = fn.prev_named_sibling
    while previous and previous.type in ('line_comment', 'block_comment'):
        previous = previous.prev_named_sibling
    return previous is not None and previous.type == 'attribute_item'


def _clean(node):
    # Data mapping is a separate concern. No second visible writer or hidden control transfer.
    for n in walk(node):
        if n.type in ('function_item', 'macro_invocation', 'async_block', 'unsafe_block', 'use_declaration',
                      'assignment_expression', 'compound_assignment_expr', 'attribute_item', 'yield_expression'):
            return False
        if n.type == 'call_expression':
            fn = field(n, 'function')
            if fn.type == 'generic_function':
                fn = field(fn, 'function')
            name = text(field(fn, 'field')) if fn.type == 'field_expression' else path(fn).split('::')[-1]
            if name.removeprefix('r#') in WRITES:
                return False
    return True


def _ports(source, fn, ty):
    if source.resolve(ty) in VERSIONED_STORES:
        return True
    if ty.type != 'type_identifier':
        return False
    bound = list(constraints(fn, path(ty)))
    return (len(bound) == 2 and {source.resolve(b) for b in bound} == PORTS
            and len({_tokens(field(b, 'type_arguments')) for b in bound}) == 1)


def _signature(source, fn):
    params = children(field(fn, 'parameters'))
    if len(params) != 3 or any(p.type != 'parameter' or field(p, 'pattern').type != 'identifier'
                               or mutable(p) or field(p, 'type').type != 'reference_type' for p in params):
        return None
    names = [text(field(p, 'pattern')) for p in params]
    refs = [field(p, 'type') for p in params]
    store, event, ct = [field(r, 'type') for r in refs]
    if (len(set(names)) != 3 or [mutable(r) for r in refs] != [True, False, False]
            or not _ports(source, fn, store) or source.resolve(event) != projections.EVENT
            or source.resolve(ct) != CT):
        return None
    return names


def _delegate(source, call, names):
    fn = field(call, 'function')
    args = _arguments(call)
    if (not fn or external_item(source, fn, 'dtf_seedworks') != 'project_delta' or len(args) != 4
            or [text(a) for a in args[:3]] != names or args[3].type != 'identifier'):
        return False
    merge = source.functions.get(path(args[3]))
    return bool(merge and merge.parent == source.tree.root_node and not _conditional(merge) and text(args[3]) not in names
                and len(children(field(merge, 'parameters'))) == 2 and _clean(field(merge, 'body')))


def _row(source, node):
    if (node.type != 'struct_expression' or source.resolve(field(node, 'name')) != 'dtf_seedworks::Row'):
        return {}
    parts = children(field(node, 'body'))
    fields = {text(field(p, 'field')): field(p, 'value') for p in parts if p.type == 'field_initializer'}
    if len(parts) != 3 or any(p.type not in ('field_initializer', 'shorthand_field_initializer') for p in parts):
        return {}
    return fields


def _returns(node, ctor):
    body = children(field(node, 'consequence'))
    if len(body) != 1 or body[0].type != 'expression_statement':
        return False
    ret = children(body[0])[0]
    return (ret.type == 'return_expression' and len(children(ret)) == 1
            and text(field(children(ret)[0], 'function')) == ctor)


def _manual(source, body, names, scoped=False):
    """Only a linear get, two guards, optional data binding and a tail write."""
    store, event, ct = names
    both = {GUARD, PORT}
    if len(body) < 3 or not (old := _let(body[0])) or not (version := _let(body[1])):
        return both
    if len({old, version, store, event, ct.lstrip('&')}) != 5:
        return both
    get = _tried(field(body[0], 'value'))
    write = body[-1]
    middle = body[2:-1]
    if scoped:
        if (_tokens(write) != 'Ok(())' or not middle or middle[-1].type != 'expression_statement'):
            return both
        wrapped = _tried(children(middle.pop())[0])
        if not all(len(_arguments(call)) == 1 and path(_arguments(call)[0]) for call in (get, wrapped)):
            return both
        write = _receiver(wrapped, 'map_err')
        get = _receiver(get, 'map_err')
    errors = set()
    if (text(_receiver(get, 'get')) != store or [_tokens(a) for a in _arguments(get)] != [event + '.id()', ct]):
        errors.add(PORT)
    args = _arguments(write)
    if len(args) != 2 or text(_receiver(write, 'upsert_if_newer')) != store:
        return both
    row = _row(source, args[0])
    if _tokens(args[1]) != ct or _tokens(row.get('id')) != event + '.id()':
        errors.add(PORT)
    if _tokens(row.get('version')) != event + '.command().version':
        errors.add(GUARD)
    if middle and middle[-1].type == 'let_declaration':
        binding = middle.pop()
        data = _let(binding)
        if (not data or data in (old, version, store, event, ct.lstrip('&')) or not _clean(binding)
                or not any(_tokens(p) in (data, 'data:' + data) for p in children(field(args[0], 'body')))):
            errors.add(PORT)
    if not _clean(args[0]) or not all(_clean(n) for n in middle):
        errors.add(PORT)
    # The identifier in the map closure must be the one whose version is read.
    current = _tokens(field(body[1], 'value'))
    pattern = re.escape(old) + r'\.as_ref\(\)\.map\(\|([a-zA-Z_]\w*)\|\1\.version\)\.unwrap_or\(0\)'
    if not re.fullmatch(pattern, current):
        errors.add(GUARD)
    if len(middle) != 2 or any(n.type != 'expression_statement' or children(n)[0].type != 'if_expression' for n in middle):
        errors.add(GUARD)
        if any(n.type != 'expression_statement' or children(n)[0].type != 'if_expression' for n in middle):
            errors.add(PORT)
        return errors
    stale, gap = [children(n)[0] for n in middle]
    incoming, predecessor = event + '.command().version', event + '.version()'
    if (field(stale, 'alternative') or field(gap, 'alternative')
            or not _returns(stale, 'Ok') or not _returns(gap, 'Err')
            or _tokens(field(stale, 'condition')) not in (version + '>=' + incoming, incoming + '<=' + version)
            or _tokens(field(stale, 'consequence')) != ('{returnOk(());}' if scoped else '{returnOk(false);}')
            or _tokens(field(gap, 'condition')) not in (version + '!=' + predecessor, predecessor + '!=' + version)
            or not re.fullmatch(r'\{returnErr\((?:\w+::)+Conflict\);\}', _tokens(field(gap, 'consequence')))):
        errors.add(GUARD)
    return errors


def _observer(source, name):
    mod = projections.Module(source, {'dtf_seedworks', 'dtf_eventbus', 'dtf_postgres'})
    impls = mod.roles(name, projections.OBSERVER)
    if len(impls) != 1:
        raise ValueError('Expected one EventObserver implementation: ' + name)
    methods = children(field(impls[0], 'body'))
    if len(methods) != 1 or path(field(methods[0], 'name')) != 'on_next':
        raise ValueError('Missing on_next: ' + name)
    fn = methods[0]
    bad = fn, {GUARD, PORT}
    params = children(field(fn, 'parameters'))
    body = children(field(fn, 'body'))
    if (len(params) != 2 or mod.resolve(field(params[1], 'type')) != projections.EVENT or len(body) != 2
            or not (ct := _let(body[0])) or mod.resolve(field(field(body[0], 'value'), 'function')) != CT + '::new'
            or _tokens(field(body[1], 'function')) != '::dtf_eventbus::with_scope'):
        return bad
    event = text(field(params[1], 'pattern'))
    args = _arguments(body[1])
    if len(args) != 2 or not all(a.type == 'closure_expression' for a in args):
        return bad
    opened = field(args[0], 'body')
    while (inner := _receiver(opened, 'map_err')) is not None:
        opened = inner
    factory = source.functions.get(path(field(opened, 'function')))
    payload = field(field(factory, 'return_type'), 'type_arguments')
    params = children(field(args[1], 'parameters'))
    if (not payload or len(children(payload)) != 2 or mod.resolve(children(payload)[0]) not in VERSIONED_STORES
            or not _clean(args[0]) or len(params) != 1 or params[0].type != 'identifier'
            or field(args[1], 'body').type != 'block'):
        return bad
    return fn, _manual(source, children(field(args[1], 'body')), [text(params[0]), event, '&' + ct], scoped=True)


def analyze(data, entries=(), handlers=()):
    source = Source(data)
    root = source.tree.root_node
    names = [*entries, *handlers]
    if (not names or not all(re.fullmatch(r'[A-Za-z_]\w*', n) for n in names) or len(names) != len(set(names))
            or generated(source) or source.globs or {'dtf_seedworks', 'dtf_postgres'} & source.types
            or any(t in source.imports.get(root, {}) for t in ('dtf_seedworks', 'dtf_postgres', 'Ok', 'Err'))
            or {'Ok', 'Err'} & source.functions.keys() or any(n.type == 'extern_crate_declaration' for n in children(root))):
        raise ValueError('Use distinct projector names and explicit imports in hand-written source')
    hits = []
    for name in names:
        if name in handlers:
            fn, errors = _observer(source, name)
        else:
            matches = [f for f in children(root) if f.type == 'function_item' and path(field(f, 'name')) == name]
            if len(matches) != 1 or _conditional(matches[0]):
                raise ValueError('Missing or ambiguous projection: ' + name)
            fn = matches[0]
            args = _signature(source, fn)
            body = children(field(fn, 'body'))
            if not args:
                errors = {GUARD, PORT}
            elif len(body) == 1 and _delegate(source, body[0], args):
                errors = set()
            else:
                errors = _manual(source, body, args)
        hits.extend(diagnostic(g, ERRORS[g], projector=name, **position(field(fn, 'name'))) for g in sorted(errors))
    return hits


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('module', type=Path)
    parser.add_argument('--entry', action='append', default=[])
    parser.add_argument('--handler', action='append', default=[])
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.module.suffix != '.rt' or args.module.is_symlink() or not args.module.is_file():
            raise ValueError('Expected a local .rt module')
        hits = analyze(args.module.read_bytes(), args.entry, args.handler)
    except (OSError, ValueError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    names = args.entry + args.handler
    if args.json:
        print(json.dumps({'projectors': names, 'diagnostics': hits}, ensure_ascii=False))
    else:
        for hit in hits:
            print(f"{args.module}:{hit['line']}:{hit['column']}: error {hit['id']}: {hit['projector']}: {hit['formatted']}")
        print(f'QG305/306: {len(names)} projectors, {len(hits)} errors')
    return int(bool(hits))


if __name__ == '__main__':
    raise SystemExit(main())
