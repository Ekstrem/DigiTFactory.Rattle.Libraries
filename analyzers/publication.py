"""QG-112: trace a forced AggregateResult::event() to a known producer in one file."""

from .construction import STAGED, TERMINALS, direct_root, root_kind
from .syntax import constraints, local
from .syntax import (SCOPES, Source, bare, binding, children, field, follow, mutable,
                     parents, path, position, qualified, text)


HELP = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/02-domainservices.md#qg-112')
RESULT = 'dtf_seedworks::AggregateResult'
PRODUCER = 'dtf_seedworks::EventBusProducer'
MEMORY = 'dtf_eventbus::InMemoryBus'
BUSES = {PRODUCER, MEMORY}
TYPES = {RESULT, PRODUCER, MEMORY}
GLOBS = {name.split('::')[1]: name for name in TYPES}
TYPE_ITEMS = {'type_item', 'struct_item', 'trait_item', 'enum_item', 'union_item', 'mod_item'}
PUBLISH = {'publish', 'publish_durable'}
FORCE = {'unwrap', 'expect', 'unwrap_unchecked', 'unwrap_or', 'unwrap_or_else', 'unwrap_or_default',
         'get_or_insert', 'get_or_insert_with', 'get_or_insert_default'}
ADAPTERS = {'as_ref', 'as_mut', 'as_deref', 'as_deref_mut', 'cloned', 'copied', 'ok_or', 'ok_or_else',
            'filter', 'inspect', 'take', 'or', 'or_else'}


def _nominal(source, node, seen=()):
    """Use only the outer type or a direct bound, not a nested type argument."""
    if node is None or node in seen or len(seen) >= 32:
        return None
    seen = (*seen, node)
    if node.type == 'reference_type':
        return _nominal(source, field(node, 'type'), seen)
    if node.type in ('dynamic_type', 'abstract_type'):
        return _nominal(source, field(node, 'trait'), seen)
    if node.type in ('bracketed_type', 'tuple_type') and len(children(node)) == 1:
        return _nominal(source, children(node)[0], seen)
    if node.type == 'qualified_type':  # <B as EventBusProducer<...>>::publish
        return _nominal(source, field(node, 'alias'), seen)
    if node.type == 'bounded_type':
        return PRODUCER if any(_nominal(source, n, seen) == PRODUCER for n in children(node)) else None

    name = path(node)
    resolved = source.resolve(node)
    if name and '::' not in name:
        for scope in parents(node):
            params = field(scope, 'type_parameters')
            if params and any(path(field(p, 'name')) == name for p in children(params)):
                bounds = constraints(scope, name)
                return PRODUCER if any(_nominal(source, b, seen) == PRODUCER for b in bounds) else None
            if scope.type not in SCOPES:
                continue
            for item in children(scope):
                if item.type in TYPE_ITEMS and path(field(item, 'name')) == name:
                    if item.type != 'type_item':
                        return None  # A local declaration shadows an outer import.
                    return _nominal(source, field(item, 'type'), seen)
            if resolved == name and name in GLOBS and GLOBS[name] not in source.types:
                if GLOBS[name].split('::')[0] in source.globs.get(scope, ()):
                    return GLOBS[name]
            if scope.parent is not None and scope.parent.type == 'mod_item':
                break
    if resolved in TYPES and resolved not in source.types:
        return resolved
    return None


def _getter(node):
    """Indirect lookup: one getter arm with other arms leaving the function."""
    if node is None or node.type != 'match_expression':
        return node
    arms = [bare(field(arm, 'value')) for arm in children(field(node, 'body'))]
    values = [arm for arm in arms if arm is not None and arm.type != 'return_expression']
    return values[0] if len(values) == 1 else None


def _origin(source, node, depth=0):
    """Track nominal receivers and distinguish the optional event from its forced value."""
    node = bare(node)
    if node is None or depth >= 32:
        return None  # Only short local chains, not arbitrary data flow.
    if node.type == 'identifier':
        decl = binding(node)
        # A typed closure parameter is a source in its own right; otherwise respect
        # pattern shadowing (including `if let Some(e)` over an earlier `let e`).
        if decl is None or decl.parent.type != 'closure_parameters':
            decl = local(node)
        if decl is None:
            return None
        nominal = _nominal(source, field(decl, 'type'))
        if nominal or decl.type != 'let_declaration':
            return nominal
        origin = _origin(source, field(decl, 'value'), depth + 1)
        # Reassignment preserves the receiver type, not the event's provenance.
        return origin if origin in TYPES or not mutable(decl) else None
    if node.type in ('block', 'unsafe_block'):
        items = children(node)
        return _origin(source, items[-1], depth + 1) if items else None
    if node.type == 'unary_expression' and node.children[0].type == '*':
        return _origin(source, children(node)[0], depth + 1)
    if node.type == 'type_cast_expression':
        return _origin(source, field(node, 'value'), depth + 1)
    if node.type != 'call_expression':
        return None  # In particular, do not propagate through `?`, `match` or `if let`.

    fun, _ = follow(field(node, 'function'))
    fun = _getter(fun)
    if fun is None:
        return None
    if fun.type == 'closure_expression':
        return _origin(source, field(fun, 'body'), depth + 1)
    if (source.resolve(fun) == 'dtf_seedworks::commit' and binding(fun) is None
            and 'dtf_seedworks::commit' not in source.functions):
        return RESULT
    args = children(field(node, 'arguments'))
    if fun.type == 'field_expression':
        method = text(field(fun, 'field')).removeprefix('r#')
        receiver = field(fun, 'value')
        if method in TERMINALS and root_kind(source, direct_root(source, node)) == STAGED:
            return RESULT
    elif fun.type == 'scoped_identifier':
        method = path(field(fun, 'name'))
        owner = field(fun, 'path')
        if method == 'new' and _nominal(source, owner) == MEMORY:
            return MEMORY
        if method == 'event' and len(args) == 1 and _nominal(source, owner) == RESULT:
            return 'optional'
        if not args or source.resolve(owner) not in ('Option', 'std::option::Option', 'core::option::Option'):
            return None
        receiver, *args = args
    else:
        return None

    origin = _origin(source, receiver, depth + 1)
    if method == 'event' and not args and origin == RESULT:
        return 'optional'
    if method == 'clone' and not args:
        return origin
    if origin == 'optional':
        if method in FORCE:
            return 'forced'
        if method in ADAPTERS:
            return 'optional'
    return None


def diagnostics(source: Source):
    for call in source.calls:
        fun = bare(field(call, 'function'))
        if fun.type == 'field_expression':
            method = text(field(fun, 'field')).removeprefix('r#')
            if method not in PUBLISH or _origin(source, field(fun, 'value')) not in BUSES:
                continue
            arity = 1
        elif fun.type == 'scoped_identifier':
            method = path(field(fun, 'name'))
            if method not in PUBLISH or _nominal(source, field(fun, 'path')) not in BUSES:
                continue
            arity = 2  # UFCS passes the receiver first.
        else:
            continue
        args = children(field(call, 'arguments'))
        if len(args) != arity or _origin(source, args[-1]) != 'forced':
            continue
        owner = next((p for p in parents(call) if p.type == 'function_item'), None)
        yield {**position(args[-1]), 'id': 'QG112', 'severity': 'error', 'help': HELP,
               'operation': qualified(owner) if owner is not None else '<module>', 'rule': method,
               'message': 'Do not force AggregateResult::event() for publication; '
                          'match Some(event) and publish only that event.'}
