"""QG-104: a BusAdapter delegates publication, not persistence.

One file, module-level structs and their impls. Require a direct, unconditional
publication of the incoming DomainEvent on an injected port. Durable completion
and unsafe extraction are separate checks (QG-111/112). No call-graph claims.
"""

from collections import defaultdict

from .catalog import diagnostic
from .infrastructure import product_items
from .resilience import FileTypes, WRITER
from .syntax import SCOPES, bare, children, field, local, parents, path, position, qualified, text, walk


EVENT = 'dtf_seedworks::DomainEvent'
PRODUCER = 'dtf_seedworks::EventBusProducer'
MEMORY = 'dtf_eventbus::InMemoryBus'
REGISTRY = 'dtf_eventbus::registry::Registry'
BUSES = {PRODUCER, MEMORY}
PUBLISH = {'publish', 'publish_durable'}
ASYNC_PUBLISH = {'publish_async', 'publish_required'}
ENTRIES = PUBLISH | ASYNC_PUBLISH | {'send', 'dispatch', 'on_next'}
BOTH = '<EventBusProducer + EventWriter>'


class _Ports(FileTypes):
    def bound(self, items, seen):
        traits = {self.nominal(item, seen) for item in items}
        if BOTH in traits or {WRITER, PRODUCER} <= traits:
            return BOTH  # Recognize each method even on a combined generic port.
        return WRITER if WRITER in traits else PRODUCER if PRODUCER in traits else ''

    def nominal(self, node, seen=(), *, owned=False):
        resolved = super().nominal(node, seen, owned=owned)
        if not node or node.type not in ('identifier', 'type_identifier', 'generic_type', 'scoped_type_identifier',
                                         'scoped_identifier', 'generic_type_with_turbofish'):
            return resolved
        if resolved not in (MEMORY, REGISTRY, PRODUCER, WRITER, EVENT, 'InMemoryBus', 'Registry', 'DomainEvent'):
            return resolved
        # Source.resolve normally erases crate::/self:: for local paths. Never use
        # that normalization to turn a local lookalike into an external library.
        head = path(node).partition('::')[0]
        if head in ('self', 'super', 'crate') and self.source.resolve(node) == resolved:
            return ''
        for scope in parents(node):
            if scope.type not in SCOPES:
                continue
            target = self.source.imports.get(scope, {}).get(head)
            if target:
                if target.startswith(('crate::', 'self::', 'super::')) and self.source.resolve(node) == resolved:
                    return ''
                break
            if resolved == head and head not in self.source.types:
                for full in (MEMORY, REGISTRY, EVENT):
                    module, _, name = full.rpartition('::')
                    if (name == head and module in self.source.globs.get(scope, ())
                            and module.partition('::')[0] not in self.source.types):
                        return full
            if scope.parent and scope.parent.type == 'mod_item':
                break
        return resolved

    def receiver_type(self, node, depth=0):
        node = bare(node)
        if node and depth < 32 and node.type == 'call_expression':
            fn = self.value(field(node, 'function'))
            if (fn and fn.type == 'scoped_identifier' and path(field(fn, 'name')) == 'new'
                    and self.nominal(field(fn, 'path')) == REGISTRY):
                return REGISTRY
            if (text(field(fn, 'field')) == 'clone' and not children(field(node, 'arguments'))
                    and self.receiver_type(field(fn, 'value'), depth + 1) == REGISTRY):
                return REGISTRY
        return super().receiver_type(node, depth)

    def origin(self, expr):
        """Follow direct reborrows and short local chains, not arbitrary results."""
        for _ in range(32):
            expr = self.value(expr)
            if not expr or expr.type != 'unary_expression' or expr.children[0].type != '*':
                return expr
            expr = children(expr)[0]
        return None

    def route(self, call):
        fn = self.value(field(call, 'function'))
        if not fn or fn.type not in ('field_expression', 'scoped_identifier'):
            return None
        method = text(field(fn, 'field') or field(fn, 'name')).removeprefix('r#')
        if method != 'save' and method not in PUBLISH and method not in ASYNC_PUBLISH:
            return None
        args = children(field(call, 'arguments'))
        if fn.type == 'field_expression' and len(args) == 1:
            receiver = field(fn, 'value')
            port = self.receiver_type(receiver)
        elif fn.type == 'scoped_identifier' and len(args) == 2:
            receiver = args[0]
            port = self.nominal(field(fn, 'path'))  # UFCS selects a particular implementation.
        else:
            return None
        if ((port == REGISTRY and (method == 'publish' or method in ASYNC_PUBLISH))
                or (method == 'save' and port in (BOTH, WRITER))
                or (method in PUBLISH and (port == BOTH or port in BUSES))):
            return method, self.origin(receiver), self.origin(args[-1]), port
        return None


def _member(expr):
    return expr and expr.type == 'field_expression' and path(field(expr, 'value')) == 'self'


def _port_routes(source):
    if not source.calls:
        return
    types = _Ports(source)
    for call in source.calls:
        route = types.route(call)
        if route and (_member(route[1]) or route[3] == REGISTRY):
            yield call, route[0]


def publication_methods(source):
    """Typed fields and Registry calls, including UFCS. No QG-104 scope or event filtering."""
    return {call: method for call, method in _port_routes(source) if method != 'save'}


def writer_saves(source):
    """Field receiver calls on the writer port, independent of result handling."""
    return {call for call, method in _port_routes(source) if method == 'save'}


def _direct(call, fn, method):
    # Constructing a lazy publication future alone never delegates the event.
    if method in ASYNC_PUBLISH:
        while call.parent.type == 'parenthesized_expression':
            call = call.parent
        if call.parent.type != 'await_expression':
            return False
        call = call.parent
    # A nested item, closure, conditional expression, loop or macro is not a
    # straight-line witness. Nor is a call after an early return or a `?`.
    body = field(fn, 'body')
    for item in parents(call):
        if item == body:
            return not any(n.end_byte <= call.start_byte and n.type in (
                'return_expression', 'try_expression', 'macro_invocation', 'loop_expression', 'attribute_item',
                'assignment_expression', 'compound_assignment_expr', 'let_condition')
                for n in walk(body))
        if item.type not in ('expression_statement', 'let_declaration', 'return_expression',
                             'try_expression', 'parenthesized_expression'):
            return False
    return False


def _forwards(fn, event, calls):
    if len(calls) != 1 or not event:
        return False
    call, method, receiver, argument = calls[0]
    if not _direct(call, fn, method) or local(argument) != event:
        return False
    # A freshly constructed empty bus or a factory result is not the injected port.
    param = local(receiver)
    return _member(receiver) or (param and param.parent == field(fn, 'parameters'))


def diagnostics(source, filename):
    if not any(k.rpartition('::')[2] == 'BusAdapter' for k in source.types):
        return
    if any(part.endswith(('.Domain.Tests', '.IntegrationTests')) for part in filename.parts[:-1]):
        return
    types = _Ports(source)
    active = set(product_items(source.tree.root_node))
    declarations = [n for n in active if n.type == 'struct_item' and path(field(n, 'name')) == 'BusAdapter'
                    and n.parent.type in ('source_file', 'declaration_list')]
    by_type = defaultdict(list)
    for item in active:
        if item.type == 'impl_item' and item.parent.type in ('source_file', 'declaration_list'):
            by_type[types.nominal(field(item, 'type'))].append(item)
    for struct in sorted(declarations, key=lambda n: n.start_byte):
        name = qualified(struct)
        saves, entries, invalid = [], [], []
        for impl in by_type[name]:
            for fn in children(field(impl, 'body')):
                if fn.type != 'function_item' or fn not in active:
                    continue
                calls = []
                for call in walk(field(fn, 'body')):
                    if call.type != 'call_expression' or call not in active:
                        continue
                    route = types.route(call)
                    if not route or next((p for p in parents(call) if p.type == 'impl_item'), None) != impl:
                        continue
                    method, receiver, argument, _ = route
                    if method == 'save':
                        saves.append(call.start_point.row + 1)
                    else:
                        calls.append((call, method, receiver, argument))
                if not field(impl, 'trait') and not any(c.type == 'visibility_modifier' for c in children(fn)):
                    continue
                events = [p for p in children(field(fn, 'parameters')) if types.nominal(field(p, 'type')) == EVENT]
                entry = path(field(fn, 'name'))
                if events or entry in ENTRIES:
                    entries.append(entry)
                    if len(events) != 1 or not _forwards(fn, events[0], calls):
                        invalid.append(entry)
        if saves or not entries or invalid:
            reason = ('move EventWriter::save to a separate EventStoreHandler' if saves else
                      'forward the incoming DomainEvent directly to the injected producer exactly once')
            yield diagnostic('QG104', 'BusAdapter must only publish: ' + reason, rule='BusAdapter',
                             adapter=name, saves=sorted(saves), invalid=sorted(invalid), **position(field(struct, 'name')))
