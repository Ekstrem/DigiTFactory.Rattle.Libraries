"""QG-204/212 for a declared Application function, not for arbitrary call sites.

A projection read is not a query against the historical anemic model. The
Rattle read ports are ReadRepository and the optional QueryableReadRepository.
Check a closed, straight-line query profile after the caller has selected the
product module and assigned roles. No cross-file inference or macro expansion.
"""

from tree_sitter import Node

from .catalog import diagnostic
from .infrastructure import SEED_PORTS
from .syntax import (SCOPES, Source, bare, children, constraints, field, join, local,
                     mutable, parents, path, position, qualified, supertraits, text, walk)


READ = 'dtf_seedworks::ReadRepository'
QUERYABLE = 'dtf_seedworks::QueryableReadRepository'
READ_PORTS = {READ, QUERYABLE}
# All three concrete views expose writes. Application handlers must depend on
# a read-only port in queries and must not inject the projection in commands.
POSTGRES_VIEWS = {'dtf_postgres::read::ReadStore', 'dtf_postgres::read::RetainedStore',
                  'dtf_postgres::columns::ColumnStore'}
TOKEN = 'dtf_seedworks::Cancellation'
FORBIDDEN = (SEED_PORTS - READ_PORTS) | {
    'dtf_seedworks::' + name for name in ('Aggregate', 'AggregateOperation', 'AggregateResult', 'AnemicModel',
                                         'ContextAggregate', 'ContextModel', 'Model', 'DomainEvent', 'KeyedEvent')
} | POSTGRES_VIEWS | {'dtf_eventbus::AggregateProvider', 'dtf_eventbus::CommandQueue', 'dtf_eventbus::InMemoryBus',
     'dtf_eventbus::registry::Registry', 'dtf_postgres::crud::Crud'}
SEED_NAMES = {s.split('::')[-1] for s in FORBIDDEN | READ_PORTS | {TOKEN} if s.startswith('dtf_seedworks::')}
EXTENDED = {'select', 'count_matching'}
ARITY = {'get': 2, 'page': 2, 'count': 1, 'select': 2, 'count_matching': 2}
ADAPT = {'filter', 'map', 'map_err', 'and_then', 'or_else'}


class PortTypes:
    """Keep direct capabilities separate from port occurrences inside wrappers."""

    def __init__(self, source, external=()):
        self.source = source
        self.external = {'dtf_seedworks', 'dtf_eventbus', 'dtf_postgres', 'std', 'core', *external}
        root = children(source.tree.root_node)
        self.items = {qualified(n): n for n in root if n.type in ('type_item', 'trait_item')}
        self.crates = {path(field(n, 'alias')): path(field(n, 'name')) for n in root
                       if n.type == 'extern_crate_declaration' and field(n, 'alias')}

    def _imported(self, name, imports):
        # A renamed glob must follow the same chain as an explicit import.
        seen = set()
        head, _, rest = name.partition('::')
        while head in imports and imports[head] != head:
            if head in seen:
                return ''
            seen.add(head)
            name = join(imports[head], rest)
            head, _, rest = name.partition('::')
        return join(self.crates.get(head, head), rest)

    def resolve(self, node):
        name = path(node)
        for scope in parents(node):
            if scope.type not in SCOPES:
                continue
            imports = self.source.imports.get(scope, {})
            name = self._imported(name, imports)
            head, _, rest = name.partition('::')
            if head in ('self', 'super', 'crate'):
                # Local lookalikes must never witness an external port.
                return '' if rest.partition('::')[0] in self.external else rest
            if head in self.source.types:
                break
            if (name == head and head in SEED_NAMES and any(self._imported(m, imports) == 'dtf_seedworks'
                                                           for m in self.source.globs.get(scope, ()))):
                name = join('dtf_seedworks', head)
                break
        if name.partition('::')[0] in self.external and name.partition('::')[0] in self.source.types:
            return ''
        return name

    def names(self, node, nested=False, seen=None, depth=0):
        if seen is None:
            seen = set()
        if node is None or node in seen or depth >= 32:
            return set()
        seen.add(node)  # Repeated use of a type alias must not expand the same tree exponentially.

        def expand(items):
            return set().union(*(self.names(item, nested, seen, depth + 1) for item in items))

        kind = node.type
        if kind == 'reference_type':
            return self.names(field(node, 'type'), nested, seen, depth + 1)
        if kind == 'qualified_type':
            return self.names(field(node, 'alias'), nested, seen, depth + 1)
        if kind in ('dynamic_type', 'abstract_type'):
            return self.names(field(node, 'trait'), nested, seen, depth + 1)
        if kind in ('bounded_type', 'bracketed_type', 'trait_bounds') or (
                kind == 'tuple_type' and not any(c.type == ',' for c in node.children)):
            return expand(children(node))
        raw = path(node)
        if not raw:
            return expand(children(node)) if nested and kind not in ('lifetime', 'primitive_type') else set()
        for owner in parents(node):
            params = field(owner, 'type_parameters')
            if params and any(path(field(p, 'name')) == raw for p in children(params)):
                return expand(constraints(owner, raw))  # includes separate where predicates
        name = self.resolve(node)
        item = self.items.get(name)
        names = {name} if name else set()
        if item and item.type == 'type_item':
            names = self.names(field(item, 'type'), nested, seen, depth + 1)
        elif item and nested:
            names.update(expand(supertraits(item)))
        args = field(node, 'type_arguments')
        if nested and args:
            names.update(expand(children(args)))
        return names


def _origin(node):
    """Follow immutable aliases and &mut *reborrows, never an arbitrary call or reassignment."""
    for _ in range(32):
        node = bare(node)
        if not node:
            break
        if node.type == 'unary_expression' and node.children[0].type == '*':
            node = children(node)[0]
            continue
        decl = local(node)
        if not decl or decl.type == 'parameter':
            return decl
        if decl.type != 'let_declaration' or mutable(decl):
            break
        node = field(decl, 'value')
    return None


def _flow(types, expr, readers, tokens, used, reasons, depth=0):
    """Require injected reads on the result path, not just somewhere in the body."""
    node = bare(expr)
    if not node or depth >= 48:
        return False

    def carries(part):
        return _flow(types, part, readers, tokens, used, reasons, depth + 1)

    if node.type == 'expression_statement':
        return bool(children(node)) and children(node)[0].type == 'return_expression' and carries(children(node)[0])
    if node.type in ('try_expression', 'return_expression'):
        used.add(node)
        return bool(children(node)) and carries(children(node)[0])
    if node.type == 'tuple_expression':
        return any([carries(c) for c in children(node)])  # inspect every returned component
    if node.type == 'identifier':
        decl = local(node)
        if not decl or decl.type != 'let_declaration' or mutable(decl) or decl in used:
            return False
        used.add(decl)
        return carries(field(decl, 'value'))
    if node.type != 'call_expression':
        return False
    fn = bare(field(node, 'function'))
    args = children(field(node, 'arguments'))
    method = text(field(fn, 'field') or field(fn, 'name')).removeprefix('r#')
    if (path(fn) in ('Ok', 'Some', 'Result::Ok', 'Option::Some') and len(args) == 1 and not local(fn)
            and types.source.resolve(fn) == path(fn) and path(fn) not in types.source.functions):
        used.add(node)
        return carries(args[0])
    if fn.type == 'field_expression':
        receiver = field(fn, 'value')
        if ((method in ADAPT and len(args) == 1 and args[0].type == 'closure_expression')
                or (method in ('as_ref', 'copied', 'cloned', 'transpose', 'len', 'is_empty') and not args)):
            used.add(node)
            return carries(receiver)
    elif fn.type == 'scoped_identifier' and args:
        scope = types.names(field(fn, 'path'))
        if not READ_PORTS & scope or (method in EXTENDED and QUERYABLE not in scope):
            return False
        receiver, *args = args
    else:
        return False
    if ARITY.get(method) != len(args):
        return False
    used.add(node)
    # Do not let an unused queryable parameter authorize an unrelated extension
    # method on a basic reader. Check both the UFCS path and the actual receiver.
    origin = _origin(receiver)
    if origin not in readers or (method in EXTENDED and QUERYABLE not in readers[origin]):
        reasons.add('receiver')
    if _origin(args[-1]) not in tokens:
        reasons.add('cancellation')
    return True


def diagnostics(source: Source, fn: Node, is_query: bool):
    """At most one error per declared product entry; the CLI supplies the role."""
    types = PortTypes(source)
    params = {p: field(p, 'type') for p in children(field(fn, 'parameters')) if p.type == 'parameter'}
    nested = set().union(*(types.names(t, nested=True) for t in params.values()))
    site = dict(operation=qualified(fn), **position(field(fn, 'name')))
    if not is_query:
        # Like IQueryRepository, the CRUD query port is also out of scope here.
        # This is an injection restriction, not a grant to read it in a query.
        forbidden = sorted(n for n in nested if n in READ_PORTS or n in POSTGRES_VIEWS
                           or n == 'dtf_seedworks::QueryRepository' or n.rpartition('::')[2] == 'IQueryRepository')
        if forbidden:
            yield diagnostic('QG212', 'Do not inject query repositories or projections outside query handlers: '
                             + ', '.join(forbidden), rule='query-scope', reasons=forbidden, **site)
        return

    reasons = {name for name in nested if name in FORBIDDEN or name.endswith(('QueryRepository', 'Aggregate'))
               or name.rpartition('::')[2] in ('IAnemicModelRepository', 'IEventStoreRepository')}
    direct = {p: types.names(t) for p, t in params.items()}
    readers = {p: names & READ_PORTS for p, names in direct.items() if names & READ_PORTS}
    tokens = {p for p, names in direct.items() if TOKEN in names}
    if not readers:
        reasons.add('read-port')
    if len(tokens) != 1:
        reasons.add('cancellation')
    body = field(fn, 'body')
    items = children(body)
    used = set()
    if not items or not _flow(types, items[-1], readers, tokens, used, reasons):
        reasons.add('read-result')
    # A dummy read cannot hide a history lookup, aggregate call, local function,
    # second query with a fresh token, macro expansion or non-linear bypass.
    if any(item.type != 'let_declaration' for item in items[:-1]):
        reasons.add('control-flow')
    for node in walk(body):
        if node.type == 'call_expression' and node not in used:
            reasons.add('other-call')
        elif node.type in ('return_expression', 'try_expression') and node not in used:
            reasons.add('control-flow')
        elif node.type in ('assignment_expression', 'compound_assignment_expr', 'macro_invocation', 'async_block',
                           'function_item', 'if_expression', 'match_expression', 'loop_expression', 'while_expression',
                           'for_expression', 'attribute_item'):
            reasons.add('control-flow')
    if reasons:
        yield diagnostic('QG204', 'Return get/page/count from a read port or select/count_matching from QueryableReadRepository '
                         'with the original Cancellation only: ' + ', '.join(sorted(reasons)),
                         rule='query-read', reasons=sorted(reasons), **site)
