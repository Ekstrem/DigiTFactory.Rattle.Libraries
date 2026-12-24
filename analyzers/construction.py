"""Direct operation returns, typed stages, result construction and notifier scope."""

from .syntax import (SCOPES, bare, binding, children, field, follow, local, mutable,
                     parents, path, position, qualified, text, walk)


HELP = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/')
RESULT = 'dtf_seedworks::AggregateResult'
NOTIFIER = 'dtf_seedworks::ResultNotifier'
FLAT = 'dtf_seedworks::commit'
STAGED = 'dtf_seedworks::AggregateOperation::commit'
TERMINALS = {'finish', 'without_state_assertions', 'without_validation'}
SKIPS = {'without_command_validation': 'WithoutCommandValidation',
         'without_state_assertions': 'WithoutStateAssertions', 'without_validation': 'WithoutValidation'}


def arguments(call):
    return children(field(call, 'arguments'))


def root_kind(source, call):
    if call is None or call.type != 'call_expression':
        return None
    fun, _ = follow(field(call, 'function'))
    if fun is None or binding(fun) is not None:
        return None
    name = source.resolve(fun)
    if name in (FLAT, STAGED) and name not in source.functions and 'dtf_seedworks' not in source.types:
        return name
    return None


def method(call):
    fun = bare(field(call, 'function')) if call is not None and call.type == 'call_expression' else None
    if fun is not None and fun.type == 'field_expression':
        return text(field(fun, 'field')).removeprefix('r#'), bare(field(fun, 'value'))
    return '', None


def direct_root(source, expr):
    node = bare(expr)
    while node is not None and node.type == 'call_expression':
        if root_kind(source, node):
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
    skipped = []
    phase = 'start'
    error = '' if len(arguments(root)) == 2 else 'Commit expects old and candidate'
    for name, args, call in steps:
        if name in SKIPS:
            skipped.append(SKIPS[name])
        if name in ('validate_command', 'validate_state') and len(args) == 1:
            entries[name[9:]].append(args[0])
        elif name not in (*SKIPS, 'finish') or args:
            error = error or 'unexpected operation step or arity: ' + name
            continue
        if name == 'without_validation':
            if phase != 'start':
                error = error or 'WithoutValidation cannot discard registered stages'
        elif name == 'validate_command' and phase in ('start', 'command'):
            phase = 'command'
        elif name == 'without_command_validation' and phase == 'start':
            phase = 'skipped'
        elif phase == 'start':
            error = error or 'missing command stage before ' + name
        elif name == 'validate_state' and phase in ('command', 'skipped', 'state'):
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
    return entries, skipped, error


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
    # Only `let r = self.inner.same_method(...); self.observers().observe(r)`.
    name, port = method(expr)
    if name != 'observe' or len(arguments(expr)) != 1:
        return False
    accessor, receiver = method(port)
    if accessor != 'observers' or path(receiver) != 'self' or arguments(port):
        return False
    binding_node = local(arguments(expr)[0])
    body = children(field(fn, 'body'))
    if (len(body) != 2 or binding_node != body[0] or mutable(binding_node)
            or binding_node.type != 'let_declaration'):
        return False
    name, inner = method(field(binding_node, 'value'))
    return (name == path(field(fn, 'name')) and inner is not None and inner.type == 'field_expression'
            and path(field(inner, 'value')) == 'self' and text(field(inner, 'field')) == 'inner')


def traits(source):
    implemented = {}
    for item in walk(source.tree.root_node):
        if item.type == 'impl_item':
            key = source.resolve(field(item, 'type'))
            implemented.setdefault(key, set()).add(source.resolve(field(item, 'trait')))
    return implemented


def notifier_diagnostics(source):
    implemented = traits(source)
    for item in walk(source.tree.root_node):
        if item.type != 'struct_item' or path(field(item, 'name')) != 'Notifier':
            continue
        name = qualified(item)
        interfaces = implemented.get(name, set())
        if NOTIFIER not in interfaces or not any(i.endswith('Aggregate') for i in interfaces):
            yield {**position(field(item, 'name')), 'id': 'QG103', 'severity': 'error', 'operation': name,
                   'rule': 'Notifier', 'message': 'Notifier must implement *Aggregate and dtf_seedworks::ResultNotifier',
                   'help': HELP + '02-domainservices.md#qg-103'}


def diagnostics(source, domain_project, hidden):
    implemented = traits(source)

    def problem(code, node, op, reason):
        return {**position(node), 'id': 'QG' + code, 'severity': 'error', 'operation': op, 'stage': 'result',
                'rule': 'AggregateOperation' if code == '017' else 'AggregateResult', 'message': op + ': ' + reason,
                'help': HELP + '01-domain.md#qg-' + code}

    for node in walk(source.tree.root_node):
        if node.type == 'impl_item' and result_type(source, field(node, 'trait')):
            target = field(node, 'type')
            yield problem('023', target, path(target), 'cannot implement the closed AggregateResult type')
        if node.type == 'struct_expression' and result_type(source, field(node, 'name')):
            owner = next((p for p in parents(node) if p.type == 'function_item'), None)
            yield problem('023', node, qualified(owner) if owner else '<module>', 'direct AggregateResult construction')
        if node.type != 'function_item' or not result_type(source, field(node, 'return_type')):
            continue
        parent = node.parent.parent
        target = source.resolve(field(parent, 'type')) if parent and parent.type == 'impl_item' else ''
        interfaces = implemented.get(target, set())
        aggregate = any(i.endswith('Aggregate') for i in interfaces)
        # A public free operation is the idiomatic Rattle alternative in a domain package.
        business = aggregate or (domain_project and not target and any(
            c.type == 'visibility_modifier' for c in children(node)))
        operation = qualified(node)
        for expr in returned(node):
            if aggregate and NOTIFIER in interfaces and delegates(node, expr):
                continue
            root = direct_root(source, expr)
            if root is not None:
                # Stage errors are QG017, not a second helper/factory diagnostic.
                steps = list(chain(root)) if root_kind(source, root) == STAGED else []
                if root != expr and (not steps or steps[-1][2] != expr):
                    yield problem('017', expr, operation, 'unexpected transformation after Commit terminal')
                continue
            if business:
                # The outer return already diagnoses the hidden terminal. Retain the
                # inner steps for QG024/025, without a second QG017 at the same return.
                if expr.type == 'call_expression':
                    for arg in arguments(expr):
                        nested = direct_root(source, arg)
                        if root_kind(source, nested) == STAGED:
                            hidden.add(nested)
                yield problem('017', expr, operation, 'missing direct Commit; helper cannot hide the terminal')
            if expr.type != 'struct_expression' or not result_type(source, field(expr, 'name')):
                yield problem('023', expr, operation, 'helper returns an existing result or bypasses Commit')
