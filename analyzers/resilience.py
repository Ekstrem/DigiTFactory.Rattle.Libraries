"""Client-side checks for HTTP, database connections, blocking waits and retries.

Require evidence in this file. In particular a policy received from a caller is not
known to be empty, and a method named send does not by itself identify HTTP.
"""

import re

from .catalog import diagnostic
from .syntax import (SCOPES, Source, bare, binding, children, constraints, field, join,
                     local, module, parents, path, pattern_binding, position, qualified, text, walk)


TRANSPORT = 'dtf_crosscutting::http::Transport'
HTTPS = 'dtf_http::Client'
HTTPS_FACTORIES = {'dtf_http::resilient': 3, 'dtf_http::configured': 5}
CURL = {'curl_easy_perform': 1, 'curl_multi_perform': 2}
HTTP_FFI = {'dtf_http_' + name for name in ('init', 'start', 'step', 'size', 'copy', 'close')}
PIPELINE = 'dtf_crosscutting::resilience::Pipeline'
RETRY = 'dtf_crosscutting::resilience::Retry'
SLEEP = 'std::thread::sleep'
POSTGRES = 'dtf_postgres::Client'
COMPLETION = 'dtf_eventbus::Completion'
QUEUE = 'dtf_eventbus::CommandQueue'
PROVIDER = 'dtf_eventbus::AggregateProvider'
WRITER = 'dtf_seedworks::EventWriter'
ROUTES = 'dtf_crosscutting::routing::Routes'
HEALTH = 'dtf_crosscutting::health::HealthChecks'
GLOBS = {}
for _name in (TRANSPORT, PIPELINE, RETRY, SLEEP, POSTGRES, COMPLETION, QUEUE, PROVIDER, WRITER, ROUTES, HEALTH,
              HTTPS, *HTTPS_FACTORIES, 'dtf_crosscutting::http::Client', 'dtf_crosscutting::http::resilient'):
    _prefix, _, _item = _name.rpartition('::')
    GLOBS.setdefault(_item, set()).add(_prefix)
DECLARATIONS = {'function_item', 'type_item', 'struct_item', 'enum_item', 'trait_item', 'mod_item'}
LOOPS = {'loop_expression', 'for_expression', 'while_expression'}


def _resolve(source, node):
    """Extend Source's ordinary imports with the relevant wildcard imports."""
    name = path(node)
    if not name:
        return ''
    first, _, tail = name.partition('::')
    resolved = source.resolve(node)
    origin = first
    for scope in parents(node):
        if scope.type not in SCOPES:
            continue
        if first in source.imports.get(scope, {}):
            origin = source.imports[scope][first].partition('::')[0]
            break
        # A local declaration wins over an outer use or a glob.
        item = next((c for c in children(scope) if c.type in DECLARATIONS and path(field(c, 'name')) == first), None)
        if item:
            if item.type == 'function_item' and scope.type == 'block':
                return ''  # A block-local fn has no module-qualified identity.
            resolved = join(qualified(item), tail)
            break
        matches = GLOBS.get(first, set()).intersection(source.globs.get(scope, ()))
        if matches:
            if len(matches) != 1:  # e.g. two different Client types
                return ''
            resolved = join(matches.pop(), name)
            break
        if scope.parent is not None and scope.parent.type == 'mod_item':
            break
    # Do not mistake a local std/dtf_crosscutting imitation for the library.
    root = resolved.partition('::')[0]
    if (root in ('std', 'dtf_crosscutting', 'dtf_postgres', 'dtf_eventbus', 'dtf_seedworks', 'dtf_http')
            and (root in source.types or origin in ('crate', 'self', 'super'))):
        return ''
    return resolved


def _foreign_name(item):
    """An explicit link_name replaces the identifier in an extern block."""
    sibling = item.prev_named_sibling
    while sibling and sibling.type in ('attribute_item', 'line_comment', 'block_comment'):
        if sibling.type == 'attribute_item':
            attr = children(sibling)[0]
            if path(children(attr)[0]) == 'link_name':
                return text(field(attr, 'value')).strip('"')
        sibling = sibling.prev_named_sibling
    return path(field(item, 'name'))


class FileTypes:
    def __init__(self, source):
        self.source = source
        self.aliases = {}
        self.block_aliases = {}
        self.constant_names = set()
        self.foreign = {}
        self.structs = {}
        self.writes = {}
        impls = []
        for item in walk(source.tree.root_node):
            if item.type == 'type_item' and item.parent.type == 'block':
                self.block_aliases[item.parent, path(field(item, 'name'))] = field(item, 'type')
            elif item.type == 'type_item':
                self.aliases[qualified(item)] = field(item, 'type')
            elif item.type == 'const_item':
                self.constant_names.add(qualified(item))
            elif (item.type == 'function_signature_item' and item.parent.type == 'declaration_list'
                  and item.parent.parent.type == 'foreign_mod_item'):
                self.foreign[qualified(item)] = _foreign_name(item)
            elif item.type == 'struct_item':
                self.structs[qualified(item)] = item
            elif item.type == 'impl_item':
                impls.append(item)
            elif item.type == 'assignment_expression':
                decl = local(field(item, 'left'))
                if decl:
                    self.writes.setdefault(decl, item.end_byte)
        # An inherent send wins over a trait method. Only explicit Transport UFCS
        # is unambiguous in that case.
        self.adapters = set()
        inherent = set()
        for impl in impls:
            trait, body = field(impl, 'trait'), field(impl, 'body')
            if self.nominal(trait) == TRANSPORT:
                self.adapters.add(self.nominal(field(impl, 'type')))
            elif trait is None and body and any(path(field(c, 'name')) == 'send' for c in children(body)):
                inherent.add(self.nominal(field(impl, 'type')))
        self.adapters.difference_update(inherent, {''})

    def nominal(self, node, seen=(), *, owned=False):
        """Only the outer type or a direct trait bound, never e.g. Vec<T: Transport>."""
        if node is None or node in seen or len(seen) >= 32:
            return ''
        seen = (*seen, node)
        if node.type == 'reference_type':
            return '' if owned else self.nominal(field(node, 'type'), seen)
        if node.type in ('dynamic_type', 'abstract_type'):
            return self.nominal(field(node, 'trait'), seen)
        if node.type == 'bounded_type':
            return self.bound(children(node), seen)
        if node.type in ('bracketed_type', 'tuple_type') and len(children(node)) == 1:
            if any(c.type == ',' for c in node.children):
                return ''
            return self.nominal(children(node)[0], seen, owned=owned)
        if node.type == 'qualified_type':  # <T as Transport>::send
            return self.nominal(field(node, 'alias'), seen)
        name = path(node)
        if not name:
            return ''
        if '::' not in name:
            for scope in parents(node):
                if name in ('Self', 'self') and scope.type == 'impl_item':
                    return self.nominal(field(scope, 'type'), seen)
                params = field(scope, 'type_parameters')
                if params and any(path(field(p, 'name')) == name for p in children(params)):
                    return self.bound(constraints(scope, name), seen)
                if scope.type == 'block':
                    if (scope, name) in self.block_aliases:
                        return self.nominal(self.block_aliases[scope, name], seen, owned=owned)
                    if name in self.source.imports.get(scope, {}):
                        break
        resolved = _resolve(self.source, node)
        if resolved in self.aliases:
            return self.nominal(self.aliases[resolved], seen, owned=owned)
        return resolved

    def bound(self, items, seen):
        traits = {self.nominal(item, seen) for item in items} & {TRANSPORT, WRITER}
        return traits.pop() if len(traits) == 1 else ''

    def value(self, node):
        """Follow short let chains, including `let mut p` needed for &mut self, until a write."""
        node = bare(node)
        for _ in range(32):
            if not node or node.type != 'identifier':
                break
            decl = local(node)
            if not decl or decl.type != 'let_declaration':
                break
            if decl in self.writes and self.writes[decl] <= node.start_byte:
                break
            node = bare(field(decl, 'value'))
        return node

    def free_function(self, target):
        if not target or target.type not in ('identifier', 'scoped_identifier'):
            return ''
        if target.type == 'identifier' and (binding(target) or pattern_binding(target)):
            return ''
        name = _resolve(self.source, target)
        fn = self.source.functions.get(name)
        if (fn and fn.parent.type != 'block') or name in self.source.globals or name in self.constant_names:
            return ''
        return name

    def raw_http(self, target, arity):
        """Client profile: native entry points, not methods with similar names."""
        name = self.free_function(target)
        if not name:
            return ''
        symbol = self.foreign.get(join(module(target), name), self.foreign.get(name))
        if symbol is None:
            # Only the six concrete shim names are recognized without a declaration.
            if name in HTTP_FFI:
                return name
            symbol = name if 'curl_sys' in self.source.types else name.removeprefix('curl_sys::')
        elif symbol.startswith('dtf_http_'):
            return symbol  # An explicit extern declaration, including a renamed import.
        if CURL.get(symbol) == arity:
            return symbol
        return ''

    def receiver_type(self, node, depth=0):
        node = bare(node)
        if not node or depth >= 32:
            return ''
        if node.type == 'identifier':
            decl = local(node)
            if decl:
                if field(decl, 'type'):
                    return self.nominal(field(decl, 'type'))
                return self.receiver_type(field(decl, 'value'), depth + 1)
        if node.type == 'unary_expression' and node.children[0].type == '*':
            return self.receiver_type(children(node)[0], depth + 1)
        if node.type == 'block' and children(node):
            return self.receiver_type(children(node)[-1], depth + 1)
        inner = self.success(node)
        if inner and inner.type == 'call_expression':
            fun = self.value(field(inner, 'function'))
            if HTTPS_FACTORIES.get(self.free_function(fun)) == len(children(field(inner, 'arguments'))):
                return HTTPS
            if (fun and fun.type == 'scoped_identifier' and path(field(fun, 'name')) == 'start'
                    and self.nominal(field(fun, 'path')) == QUEUE):
                return QUEUE
        if node.type == 'struct_expression':
            return self.nominal(field(node, 'name'))
        if node.type == 'call_expression':
            fun = bare(field(node, 'function'))
            if fun.type == 'scoped_identifier' and path(field(fun, 'name')) == 'new':
                constructor = self.nominal(field(fun, 'path'))
                if constructor in (HEALTH, PROVIDER):
                    return constructor
            return self.nominal(field(self.source.functions.get(self.source.resolve(fun)), 'return_type') or fun)
        if node.type == 'field_expression' and path(field(node, 'value')) == 'self':
            return self.member_type(node)
        return self.nominal(node)

    def member_type(self, node):
        owner = next((p for p in parents(node) if p.type == 'impl_item'), None)
        target = field(owner, 'type')
        struct = self.structs.get(self.nominal(target))
        body = field(struct, 'body')
        if not body:
            return ''
        member = next((c for c in children(body) if text(field(c, 'name')) == text(field(node, 'field'))), None)
        typ = field(member, 'type')
        # `struct Gateway<T> { wire: T } impl<U: Transport> Gateway<U>`
        params, args = field(struct, 'type_parameters'), field(target, 'type_arguments')
        if params and args and path(typ):
            for param, arg in zip(children(params), children(args)):
                if path(field(param, 'name')) == path(typ):
                    return self.nominal(arg) or self.nominal(typ)
        return self.nominal(typ)

    def unwrapped(self, node):
        if node.type == 'try_expression':
            return self.value(children(node)[0])
        if node.type == 'call_expression' and text(field(field(node, 'function'), 'field')) in ('unwrap', 'expect'):
            return self.value(field(field(node, 'function'), 'value'))
        return None

    def success(self, node):
        """An error-only mapping leaves the success type of a Result unchanged."""
        result = node and self.unwrapped(node)
        for _ in range(16):
            if (not result or result.type != 'call_expression'
                    or text(field(field(result, 'function'), 'field')) not in ('map_err', 'inspect_err')):
                break
            result = self.value(field(field(result, 'function'), 'value'))
        return result

    def completion(self, receiver):
        if self.receiver_type(receiver) == COMPLETION:
            return True
        node = self.value(receiver)
        while node and node.type == 'block' and children(node):
            node = self.value(children(node)[-1])
        result = self.success(node)
        if not result:
            return False
        if result.type == 'call_expression':
            fun = self.value(field(result, 'function'))
            if not fun:
                return False
            method = text(field(fun, 'field') or field(fun, 'name'))
            if method in ('submit', 'execute'):
                owner = (self.receiver_type(field(fun, 'value')) if fun.type == 'field_expression'
                         else self.nominal(field(fun, 'path')))
                return owner == QUEUE or (owner == PROVIDER and method == 'execute')
            typ = field(self.source.functions.get(self.source.resolve(fun)), 'return_type')
        else:
            typ = field(local(result), 'type')
        args = field(typ, 'type_arguments')
        return (self.nominal(typ) in ('Result', 'std::result::Result', 'core::result::Result')
                and args and children(args) and self.nominal(children(args)[0]) == COMPLETION)

    def adapter_body(self, call):
        fn = next((p for p in parents(call) if p.type == 'function_item'), None)
        owner = fn.parent.parent if fn and fn.parent else None
        return (path(field(fn, 'name')) == 'send' and owner is not None and owner.type == 'impl_item'
                and self.nominal(field(owner, 'trait')) == TRANSPORT)

    def zero_retry(self, node):
        retry = self.value(node)
        if not retry or retry.type != 'call_expression':
            return False
        fun = self.value(field(retry, 'function'))
        args = children(field(retry, 'arguments'))
        if len(args) != 2 or path(field(fun, 'name')) != 'new' or self.nominal(field(fun, 'path')) != RETRY:
            return False
        count = self.value(args[0])
        return (count and count.type == 'integer_literal'
                and re.fullmatch(r'(?:0[box])?0+(?:u32)?', text(count).replace('_', '')) is not None)

    def empty_pipeline(self, receiver, operation):
        # Prove an empty policy from a fresh constructor. Unknown steps, a breaker
        # or a timeout stop the proof. Only the last with_retry applies; once ignores it.
        check_retry = operation == 'replayable'
        for _ in range(32):
            node = self.value(receiver)
            if not node or node.type != 'call_expression':
                return False
            fun = self.value(field(node, 'function'))
            if not fun:
                return False
            args = children(field(node, 'arguments'))
            if fun.type == 'scoped_identifier' and self.nominal(field(fun, 'path')) == PIPELINE:
                method = path(field(fun, 'name'))
                if method != 'with_retry' or len(args) != 2:
                    return (method, len(args)) in {('new', 0), ('with_clock', 1)}
                receiver, retry = args
            elif text(field(fun, 'field')) == 'with_retry' and len(args) == 1:
                receiver, retry = field(fun, 'value'), args[0]
            else:
                return False
            if check_retry and not self.zero_retry(retry):
                return False
            check_retry = False
        return False


def _loop(call):
    for parent in parents(call):
        if parent.type in ('function_item', 'closure_expression', 'async_block', 'const_block'):
            return None  # The operation may execute later, outside this loop.
        if parent.type in LOOPS:
            if parent.type != 'for_expression' or call.start_byte >= field(parent, 'body').start_byte:
                return parent  # The iterator expression is evaluated once.
    return None


def _sleep(source, target):
    if not target or binding(target) is not None or _resolve(source, target) != SLEEP:
        return False
    if target.type == 'identifier':
        for scope in parents(target):
            if scope.type in ('for_expression', 'match_arm') and any(
                    path(n) == path(target) for n in walk(field(scope, 'pattern'))):
                return False
    return True


def _async_body(node):
    # A nested synchronous function or worker closure is a separate execution context.
    for scope in parents(node):
        if scope.type == 'async_block':
            return True
        if scope.type == 'closure_expression':
            return any(c.type == 'async' for c in scope.children)
        if scope.type == 'function_item':
            return any(c.type == 'async' for mod in children(scope) if mod.type == 'function_modifiers'
                       for c in mod.children)
    return False


def diagnostics(source: Source, file=None):
    file = file or FileTypes(source)
    reported = set()
    for call in source.calls:
        fun = bare(field(call, 'function'))
        args = children(field(call, 'arguments'))
        target = file.value(fun)
        raw = file.raw_http(target, len(args))
        if raw:
            at = field(fun, 'name') or fun
            yield diagnostic('QG609', f'Direct {raw} bypasses dtf_http::resilient / dtf_http::configured.',
                             rule=raw, **position(at))
            continue
        if len(args) <= 1:
            if target is not None and target.type == 'scoped_identifier' and len(args) == 1:
                owner = file.nominal(field(target, 'path'))
                method = path(field(target, 'name'))
                at = fun if fun != target else field(target, 'name')
                if method == 'connect' and owner == POSTGRES:
                    yield diagnostic('QG610', 'Client::connect bypasses ConnectPolicy; only retry opening a new session.',
                                     rule='Client::connect', **position(at))
                if method == 'wait' and owner == COMPLETION and _async_body(call):
                    yield _blocking_wait(at)
                if method == 'shutdown' and owner == QUEUE and _async_body(call):
                    yield _blocking_shutdown(at)
            elif (fun.type == 'field_expression' and not args and text(field(fun, 'field')) == 'wait'
                  and _async_body(call) and file.completion(field(fun, 'value'))):
                yield _blocking_wait(field(fun, 'field'))
            elif (fun.type == 'field_expression' and not args and text(field(fun, 'field')) == 'shutdown'
                  and _async_body(call) and file.receiver_type(field(fun, 'value')) == QUEUE):
                yield _blocking_shutdown(field(fun, 'field'))
        if len(args) == 1 and path(fun):
            loop = _loop(call)
            if loop and loop not in reported and _sleep(source, target):
                reported.add(loop)
                yield diagnostic('QG613', 'Blocking std::thread::sleep in a loop; use a configured Pipeline for retries.',
                                 rule=SLEEP, **position(loop))
            continue
        method = text(field(fun, 'field') or field(target, 'name')).removeprefix('r#')
        if method not in ('send', 'once', 'replayable'):
            continue
        if fun.type == 'field_expression':
            receiver = field(fun, 'value')
            at, arity = field(fun, 'field'), len(args)
            owner = None
        elif target and target.type == 'scoped_identifier' and args:
            receiver = args[0]  # UFCS passes the receiver explicitly.
            at, arity = field(fun, 'name') or fun, len(args) - 1
            owner = file.nominal(field(target, 'path'))
        else:
            continue
        if method == 'send':
            if arity != 2:
                continue
            if owner is None:
                owner = file.receiver_type(receiver)
            if (owner == TRANSPORT or owner in file.adapters) and not file.adapter_body(call):
                yield diagnostic('QG609', 'Direct Transport::send bypasses http::resilient / http::with_clock.',
                                 rule='Transport::send', **position(at))
        elif arity == 4 and _async_body(call):
            if owner is None:
                owner = file.receiver_type(receiver)
            if owner == HTTPS:
                rule = HTTPS + '::' + method
                yield diagnostic('QG612', f'{rule} blocks an async body; run it on a blocking worker.',
                                 rule=rule, **position(at))
        elif arity == 2 and owner in (None, PIPELINE) and file.empty_pipeline(receiver, method):
            rule = 'Pipeline::' + method
            advice = 'a timeout or breaker' if method == 'once' else 'a timeout, breaker or replay-safe retry'
            yield diagnostic('QG611', f'{rule} has no effective policy; configure {advice}.',
                             rule=rule, **position(at))


def _blocking_wait(at):
    return diagnostic('QG612', 'Completion::wait blocks an async body; release guards and use receive().await.',
                      rule='Completion::wait', **position(at))


def _blocking_shutdown(at):
    return diagnostic('QG612', 'CommandQueue::shutdown joins both workers; drain at a synchronous boundary.',
                      rule='CommandQueue::shutdown', **position(at))
