"""Direct operation returns, typed stages, result construction and notifier scope."""

from .catalog import diagnostic
from .syntax import (SCOPES, bare, binding, children, field, follow, local, mutable,
                     parents, path, position, qualified, text, walk)


RESULT = 'dtf_seedworks::AggregateResult'
NOTIFIER = 'dtf_seedworks::ResultNotifier'
FLAT = 'dtf_seedworks::commit'
STAGED = 'dtf_seedworks::AggregateOperation::commit'
TERMINALS = {'finish', 'without_state_assertions', 'without_validation'}
TYPED = {'validator': 'command', 'assertion': 'state'}
REGISTRATIONS = {'validate_command': 'command', 'validate_state': 'state', **TYPED}
SKIPS = {'without_command_validation': 'WithoutCommandValidation',
         'without_state_assertions': 'WithoutStateAssertions', 'without_validation': 'WithoutValidation'}


def arguments(call):
    return children(field(call, 'arguments'))


def root_kind(source, call, types=None):
    if call is None or call.type != 'call_expression':
        return None
    fun, _ = follow(field(call, 'function'))
    if fun is None or binding(fun) is not None:
        return None
    name = source.resolve(fun)
    # Domain scans can distinguish `use sw::*` (sw = SeedWorks) from a
    # lookalike renamed to dtf_seedworks. Keep flat function resolution separate.
    if types is not None and name != FLAT and path(field(fun, 'name')) == 'commit':
        name = types.names.expression(fun, types.prefix)
    if name in (FLAT, STAGED) and name not in source.functions and 'dtf_seedworks' not in source.types:
        return name
    return None


def method(call):
    fun = bare(field(call, 'function')) if call is not None and call.type == 'call_expression' else None
    if fun is not None and fun.type == 'field_expression':
        return text(field(fun, 'field')).removeprefix('r#'), bare(field(fun, 'value'))
    return '', None


def direct_root(source, expr, types=None):
    node = bare(expr)
    while node is not None and node.type == 'call_expression':
        if root_kind(source, node, types):
            return node
        name, node = method(node)
        if not name:
            break
    return None


def chain(root):
    """Follow only immediate receiver calls; do not jump across helper calls or lets."""
    receiver = root
    while True:
        parent = receiver.parent
        while parent.type == 'parenthesized_expression':
            parent = parent.parent
        if parent.type != 'field_expression':
            break
        call = parent.parent
        name, inner = method(call)
        if inner != receiver:
            break
        yield name, arguments(call), call
        if name in TERMINALS:
            break
        receiver = call


def stages(root):
    """Keep the matrix even for a rejected chain (e.g. duplicate + invalid skip)."""
    steps = list(chain(root))
    entries = {'command': [], 'state': []}
    skipped, typed = [], set()
    phase = 'start'
    error = '' if len(arguments(root)) == 2 else 'Commit expects old and candidate'
    for name, args, call in steps:
        if name in SKIPS:
            skipped.append(SKIPS[name])
        if name in REGISTRATIONS and len(args) == 1:
            entries[REGISTRATIONS[name]].append(args[0])
            if name in TYPED:
                typed.add(args[0])
        elif name not in (*SKIPS, 'finish') or args:
            error = error or 'unexpected operation step or arity: ' + name
            continue
        if name == 'without_validation':
            if phase != 'start':
                error = error or 'WithoutValidation cannot discard registered stages'
        elif REGISTRATIONS.get(name) == 'command' and phase in ('start', 'command'):
            phase = 'command'
        elif name == 'without_command_validation' and phase == 'start':
            phase = 'skipped'
        elif phase == 'start':
            error = error or 'missing command stage before ' + name
        elif REGISTRATIONS.get(name) == 'state' and phase in ('command', 'skipped', 'state'):
            phase = 'state'
        elif name == 'finish' and phase != 'state':
            error = error or 'missing state stage before finish'
        elif name == 'without_state_assertions' and phase == 'state':
            error = error or 'WithoutStateAssertions cannot discard assertions'
        elif name not in TERMINALS:
            error = error or 'invalid stage order at ' + name
    if not steps or steps[-1][0] not in TERMINALS:
        error = error or 'missing terminal; helper or split operation cannot hide finish'
    if skipped == ['WithoutValidation'] and not error:
        skipped = ['WithoutCommandValidation', 'WithoutStateAssertions', 'WithoutValidation']
    return entries, skipped, error, typed


def result_type(source, node, seen=()):
    if node is None or node in seen or len(seen) >= 24 or node.type == 'reference_type':
        return False
    name = path(node)
    if not name:
        return False
    if '::' not in name:
        for scope in parents(node):
            params = field(scope, 'type_parameters')
            if params and any(path(field(p, 'name')) == name for p in children(params)):
                return False
            if scope.type in SCOPES:
                for item in children(scope):
                    if path(field(item, 'name')) != name:
                        continue
                    if item.type == 'type_item':
                        return result_type(source, field(item, 'type'), (*seen, node))
                    if item.type in ('struct_item', 'trait_item', 'enum_item', 'union_item'):
                        return False
                if scope.parent is not None and scope.parent.type == 'mod_item':
                    break
    return source.resolve(node) == RESULT and RESULT not in source.types


def tails(expr):
    """Expand implicit returns and branch values, not the contents of arbitrary calls."""
    queue = [expr]
    while queue:
        node = queue.pop()
        if node is None:
            continue
        parts = children(node)
        if node.type in ('block', 'else_clause', 'parenthesized_expression', 'unsafe_block'):
            if parts:
                queue.append(parts[-1])
        elif node.type == 'expression_statement':
            if node.children[-1].type != ';':
                queue.append(parts[0])
        elif node.type == 'if_expression':
            queue.extend([field(node, 'alternative'), field(node, 'consequence')])
        elif node.type == 'match_expression':
            queue.extend(field(arm, 'value') for arm in reversed(children(field(node, 'body'))))
        elif node.type not in ('return_expression', 'let_declaration', 'empty_statement', 'function_item'):
            yield node


def returned(fn):
    body = field(fn, 'body')
    yield from tails(body)
    for item in walk(body):
        if item.type != 'return_expression' or not children(item):
            continue
        scope = next(p for p in parents(item) if p.type in ('function_item', 'closure_expression', 'async_block'))
        if scope == fn:
            yield from tails(children(item)[0])


def delegates(fn, expr):
    # One direct call, with all original arguments in order. Never grant the
    # exception to a helper, a second decision, or just one branch of a return.
    name, port = method(expr)
    if name != 'observe' or len(arguments(expr)) != 1:
        return False
    accessor, receiver = method(port)
    if accessor != 'observers' or path(receiver) != 'self' or arguments(port):
        return False
    result = arguments(expr)[0]
    binding_node = local(result)
    body = children(field(fn, 'body'))
    if (len(body) != 2 or result.type != 'identifier' or binding_node != body[0] or mutable(binding_node)
            or binding_node.type != 'let_declaration' or field(binding_node, 'pattern').type != 'identifier'):
        return False
    tail = body[-1]
    while tail.type in ('expression_statement', 'parenthesized_expression', 'return_expression') and children(tail):
        tail = children(tail)[0]
    call = field(binding_node, 'value')
    name, inner = method(call)
    if (tail != expr or name != path(field(fn, 'name')) or inner is None or inner.type != 'field_expression'
            or path(field(inner, 'value')) != 'self' or text(field(inner, 'field')) != 'inner'):
        return False
    params = [p for p in children(field(fn, 'parameters')) if p.type != 'self_parameter']
    args = arguments(call)
    return len(params) == len(args) and all(arg.type == 'identifier' and local(arg) == param
                                            for arg, param in zip(args, params))


def notifier_diagnostics(source):
    from . import notifiers
    yield from notifiers.single(source).diagnostics


def diagnostics(source, domain_project, hidden, types, notice=None, legacy=None):
    if notice is None:
        from . import notifiers
        notice = notifiers.single(source)

    def problem(code, node, op, reason):
        return diagnostic('QG' + code, op + ': ' + reason, operation=op, stage='result',
                          rule='AggregateOperation' if code == '017' else 'AggregateResult', **position(node))

    reported = set()
    for node in walk(source.tree.root_node):
        if node.type == 'impl_item' and result_type(source, field(node, 'trait')):
            target = field(node, 'type')
            yield problem('023', target, path(target), 'cannot implement the closed AggregateResult type')
        if node.type == 'struct_expression' and result_type(source, field(node, 'name')):
            owner = next((p for p in parents(node) if p.type == 'function_item'), None)
            yield problem('023', node, qualified(owner) if owner else '<module>', 'direct AggregateResult construction')
        if node.type != 'function_item' or not types.returns_result(source, node):
            continue
        parent = node.parent.parent
        in_impl = parent is not None and parent.type == 'impl_item'
        aggregate = node in types.business or node in notice.aggregate
        # A public free operation is the idiomatic Rattle alternative in a domain package.
        business = aggregate or (domain_project and not in_impl and any(
            c.type == 'visibility_modifier' for c in children(node)))
        operation = qualified(node)
        for expr in returned(node):
            if expr in notice.delegated:
                continue
            root = direct_root(source, expr, types)
            if root is not None:
                # Stage errors are QG017, not a second helper/factory diagnostic.
                steps = list(chain(root)) if root_kind(source, root, types) == STAGED else []
                if root != expr and (not steps or steps[-1][2] != expr):
                    yield problem('017', expr, operation, 'unexpected transformation after Commit terminal')
                continue
            if business:
                # The outer return already diagnoses the hidden terminal. Retain the
                # inner steps for QG024/025, without a second QG017 at the same return.
                if expr.type == 'call_expression':
                    for arg in arguments(expr):
                        nested = direct_root(source, arg, types)
                        if root_kind(source, nested, types) == STAGED:
                            hidden.add(nested)
                yield problem('017', expr, operation, 'missing direct Commit; helper cannot hide the terminal')
            if expr.type != 'struct_expression' or not result_type(source, field(expr, 'name')):
                yield problem('023', expr, operation, 'helper returns an existing result or bypasses Commit')
                # The return already reports this decision, including let r = ...;
                # r.unwrap(). Do not hide a different call beside a real Commit.
                if legacy:
                    value, _ = follow(expr)
                    while value and value.type == 'call_expression':
                        reported.update(n for n in walk(value) if n in legacy)
                        _, receiver = method(value)
                        value, _ = follow(receiver)

    for call, reason in (legacy or {}).items():
        if call not in reported:
            owner = next((p for p in parents(call) if p.type == 'function_item'), None)
            yield problem('023', call, qualified(owner) if owner else '<module>', reason + ' bypasses Commit')
