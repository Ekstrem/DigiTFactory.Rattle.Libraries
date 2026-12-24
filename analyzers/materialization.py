"""QG-616: prove a direct Iterator -> local Vec -> read-only collection use in one function."""

from collections.abc import Iterator

from tree_sitter import Node

from .syntax import Source, bare, children, field, mutable, parents, path, text, walk
from .syntax import bounds as _bounds, constraints as _constraints, local as _local


_STANDARD = {
    'Iterator': {'Iterator', 'std::iter::Iterator', 'core::iter::Iterator'},
    'IntoIterator': {'IntoIterator', 'std::iter::IntoIterator', 'core::iter::IntoIterator'},
    'Vec': {'Vec', 'std::vec::Vec', 'alloc::vec::Vec'},
}
_MUTATIONS = set('''append as_mut_ptr as_mut_slice clear dedup dedup_by dedup_by_key drain extend
    extend_from_slice extend_from_within fill fill_with first_mut get_mut insert iter_mut last_mut
    pop push remove reserve reserve_exact resize resize_with retain retain_mut reverse rotate_left
    rotate_right shrink_to shrink_to_fit sort sort_by sort_by_key sort_by_cached_key sort_unstable
    sort_unstable_by sort_unstable_by_key splice split_off swap swap_remove truncate'''.split())
_ADAPTERS = set('''chain cloned copied enumerate filter filter_map flat_map flatten inspect map map_while
    peekable rev scan skip skip_while step_by take take_while zip'''.split())
_TERMINALS = set('''all any collect count eq find find_map fold for_each last max max_by max_by_key min
    min_by min_by_key nth partition position product reduce rfold rposition sum try_fold try_for_each'''.split())


def _standard(source, node, kind):
    """Only a prelude name not shadowed here or an explicit library path/import."""
    resolved = source.resolve(node)
    if resolved not in _STANDARD[kind]:
        return False
    if resolved == kind:
        for scope in parents(node):
            params = field(scope, 'type_parameters')
            if params and any(path(field(p, 'name')) == kind for p in children(params)):
                return False
            if scope.type in ('source_file', 'declaration_list', 'block'):
                if any(c.type in ('trait_item', 'type_item', 'struct_item', 'enum_item', 'union_item')
                       and path(field(c, 'name')) == kind for c in children(scope)):
                    return False
                if scope.parent is not None and scope.parent.type == 'mod_item':
                    break
    return True


def _vector(source, node):
    # Also handle a local `type Rows<T> = Vec<T>`; not arbitrary wrapper or associated types.
    if _standard(source, node, 'Vec'):
        return True
    name = path(node)
    if not name or '::' in name:
        return False
    for scope in parents(node):
        if scope.type in ('source_file', 'declaration_list', 'block'):
            for item in children(scope):
                if item.type == 'type_item' and path(field(item, 'name')) == name:
                    return _standard(source, field(item, 'type'), 'Vec')
            if scope.parent is not None and scope.parent.type == 'mod_item':
                break
    return False


def _parameter_kind(source, function, param):
    node = field(param, 'type')
    while node.type == 'reference_type':
        node = field(node, 'type')
    if node.type in ('abstract_type', 'dynamic_type', 'bounded_type'):
        bounds = list(_bounds(node))
    elif node.type == 'type_identifier':
        bounds = list(_constraints(function, path(node)))
        owner = function.parent.parent
        if owner and owner.type in ('impl_item', 'trait_item'):
            bounds.extend(_constraints(owner, path(node)))
    else:
        return None
    for kind in ('Iterator', 'IntoIterator'):
        if any(_standard(source, trait, kind) for trait in bounds):
            return kind
    return None


def _receiver(source, call, method, trait):
    """Accept only no-argument method syntax or the one-argument standard UFCS spelling."""
    if not call or call.type != 'call_expression':
        return None
    fn = bare(field(call, 'function'))
    args = children(field(call, 'arguments'))
    if fn.type == 'field_expression' and text(field(fn, 'field')) == method and not args:
        return bare(field(fn, 'value'))
    if (fn.type == 'scoped_identifier' and path(field(fn, 'name')) == method and len(args) == 1
            and _standard(source, field(fn, 'path'), trait)):
        return bare(args[0])
    return None


def _collect(source, let, kinds, aliases):
    value = bare(field(let, 'value'))
    recv = _receiver(source, value, 'collect', 'Iterator')
    if not recv:
        return None
    types = field(field(value, 'function'), 'type_arguments')
    target = children(types)[0] if types else None
    if target is None or path(target) == '_':
        target = field(let, 'type')
    if not _vector(source, target):
        return None  # collect() without a known type could return a set, a map, a string, ...
    into = _receiver(source, recv, 'into_iter', 'IntoIterator')
    node = _local(into or recv)
    param = aliases.get(node, node)
    if param in kinds and (into or kinds[param] == 'Iterator'):
        return param
    return None


def _method(receiver):
    member = receiver.parent
    if member.type != 'field_expression' or field(member, 'value') != receiver:
        return '', None
    fn = member.parent if member.parent.type == 'generic_function' else member
    call = fn.parent
    if call.type != 'call_expression' or field(call, 'function') != fn:
        return '', None
    return text(field(member, 'field')), call


def _use(node):
    # One iterator expression counts at most once, even with multiple lazy adapters.
    while node.parent.type in ('parenthesized_expression', 'reference_expression'):
        node = node.parent
        if mutable(node):
            return 'mutation'
    parent = node.parent
    if parent.type == 'index_expression' and children(parent)[0] == node:
        node = parent
        while node.parent.type in ('field_expression', 'parenthesized_expression', 'index_expression'):
            if _method(node)[0] in _MUTATIONS:
                return 'mutation'
            node = node.parent
        if field(node.parent, 'left') == node and node.parent.type in ('assignment_expression', 'compound_assignment_expr'):
            return 'mutation'
        if node.parent.type == 'reference_expression' and mutable(node.parent):
            return 'mutation'
        return 'collection'
    if parent.type == 'assignment_expression' and field(parent, 'left') == node:
        return 'mutation'
    name, call = _method(node)
    if name in _MUTATIONS:
        return 'mutation'
    if name in ('len', 'is_empty', 'get'):
        return 'collection'
    if name in ('iter', 'into_iter'):
        node = call
        if node.parent.type == 'for_expression' and field(node.parent, 'value') == node:
            return 'collection'
        method, call = _method(node)
        while method in _ADAPTERS:
            node = call
            method, call = _method(node)
        if method in _TERMINALS:
            return 'pass'
        if node.parent.type == 'for_expression' and field(node.parent, 'value') == node:
            return 'pass'  # A single transformed traversal is not a direct for over the Vec.
    if node.parent.type == 'for_expression' and field(node.parent, 'value') == node:
        return 'collection'
    return None


def findings(source: Source) -> Iterator[tuple[Node, str, str]]:
    """Report once per input parameter in source order, independent of the number of reads."""
    for function in walk(source.tree.root_node):
        if function.type != 'function_item':
            continue
        kinds = {p: kind for p in children(field(function, 'parameters'))
                 if p.type == 'parameter' and field(p, 'pattern').type == 'identifier'
                 and (kind := _parameter_kind(source, function, p))}
        if not kinds:
            continue
        aliases, collected, uses = {}, {}, {}
        names = {path(field(p, 'pattern')) for p in kinds}
        for node in walk(field(function, 'body')):
            if node.type == 'let_declaration' and field(node, 'pattern').type == 'identifier':
                param = _collect(source, node, kinds, aliases)
                if param:
                    collected[node] = param
                    uses[node] = []
                else:
                    local = _local(field(node, 'value'))
                    origin = aliases.get(local, local)
                    if origin not in collected and (origin not in kinds or mutable(node)):
                        continue
                    aliases[node] = origin
                names.add(path(field(node, 'pattern')))
            elif node.type == 'identifier' and path(node) in names:
                local = _local(node)
                vector = aliases.get(local, local)
                if vector in collected:
                    uses[vector].append(_use(node))
        bad = {collected[v] for v, reads in uses.items() if 'mutation' not in reads
               and ('collection' in reads or reads.count('pass') >= 2)}
        for param in kinds:
            if param in bad:
                name = field(param, 'pattern')
                yield name, path(field(function, 'name')), path(name)
