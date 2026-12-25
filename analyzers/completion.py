"""QG-110/111: distinguish admission, one-shot reply and the durable operation's Result.

Follow only local, unambiguous uses. Returning a value or handing it to an
unknown callee transfers responsibility; it does not prove delivery.
"""

from . import adapters
from .catalog import diagnostic
from .naming import test_functions
from .publication import producer_method
from .resilience import COMPLETION, PROVIDER, QUEUE, WRITER, FileTypes
from .syntax import bare, binding, children, field, local, parents, path, pattern_binding, position, text, walk


def _uses(decl):
    name = path(field(decl, 'pattern'))
    scope = decl.parent if decl.type == 'let_declaration' else field(decl.parent.parent, 'body')
    for node in walk(scope):
        if node.start_byte < decl.end_byte or node.type not in ('identifier', 'shorthand_field_identifier'):
            continue
        if text(node).removeprefix('r#') != name:
            continue
        if (field(node.parent, 'pattern') == node or node.parent.type.endswith('_pattern')
                or node.parent.type == 'closure_parameters') and field(node.parent, 'condition') != node:
            continue
        if local(node) == decl:
            yield None if node.parent.type == 'token_tree' else node  # Macro use is opaque.


def _ok_wildcard(pattern):
    if not pattern:
        return False
    if pattern.type == 'match_pattern' and children(pattern):
        pattern = children(pattern)[0]
    return (pattern.type == 'tuple_struct_pattern' and path(field(pattern, 'type')) in ('Ok', 'Result::Ok')
            and any(c.type == '_' for c in pattern.children))


def _discard(file, node, stage):
    for _ in range(48):
        parent = node.parent
        if parent is None:
            return None
        kind = parent.type
        if kind == 'expression_statement':
            return stage if any(c.type == ';' for c in parent.children) else None
        if kind == 'assignment_expression' and text(field(parent, 'left')) == '_':
            return stage
        if kind in ('let_declaration', 'let_condition') and field(parent, 'value') == node:
            pattern = field(parent, 'pattern')
            if text(pattern) == '_':
                return stage
            if stage == 'admission' and _ok_wildcard(pattern):
                return 'completion'
            if kind != 'let_declaration' or pattern.type != 'identifier' or parent in file.writes:
                return None
            refs = _uses(parent)
            use = next(refs, False)
            if use is False:
                return stage
            if not use or next(refs, False) is not False:
                return None
            node = use
            continue
        if kind == 'match_expression' and stage == 'admission' and field(parent, 'value') == node:
            if any(_ok_wildcard(field(arm, 'pattern')) for arm in children(field(parent, 'body'))):
                return 'completion'
            return None
        if kind == 'arguments' and len(children(parent)) == 1:
            fun = bare(field(parent.parent, 'function'))
            name = fun and file.source.resolve(fun)
            if (name in ('drop', 'std::mem::drop', 'core::mem::drop') and not binding(fun) and not pattern_binding(fun)
                    and name not in file.source.functions and name not in file.source.globals
                    and name not in file.constant_names):
                return stage
            return None
        if kind == 'closure_expression' and stage == 'durable' and field(parent, 'body') == node:
            args = parent.parent
            if args.type != 'arguments' or len(children(args)) != 1:
                return None
            target = file.value(field(args.parent, 'function'))
            if not target or binding(target) or file.nominal(target) != 'std::thread::spawn':
                return None
            stage, parent = 'worker', args.parent
        elif kind == 'try_expression':
            if stage not in ('admission', 'joined'):
                return None  # Propagating the final error is not losing it.
            stage = 'completion' if stage == 'admission' else 'durable'
        elif kind == 'await_expression' and stage in ('future', 'durable_future'):
            stage = 'reply' if stage == 'future' else 'durable'
        elif kind == 'field_expression' and field(parent, 'value') == node:
            call = parent.parent
            if call.type != 'call_expression' or field(call, 'function') != parent:
                return None
            method = text(field(parent, 'field'))
            if stage == 'admission' and method in ('is_ok', 'is_err', 'err'):
                # The only use is a status/err check. Even on Ok the command
                # cannot be awaited after discarding the Completion itself.
                return 'completion'
            if stage == 'worker' and method == 'join':
                stage = 'joined'
            elif stage in ('admission', 'joined') and method in ('unwrap', 'expect'):
                stage = 'completion' if stage == 'admission' else 'durable'
            elif stage == 'durable' and method in ('map', 'inspect'):
                pass  # Transforming only the success value still leaves the failure unchecked.
            elif stage not in ('admission', 'durable', 'reply') or method not in (
                    'map_err', 'inspect_err', 'ok', 'err', 'is_ok', 'is_err'):
                return None  # wait and receive are new origins, never report twice.
            parent = call
        elif kind != 'parenthesized_expression' and not (kind == 'block' and children(parent)[-1] == node):
            return None
        node = parent
    return None


def _origin(file, call):
    fun = bare(field(call, 'function'))
    target = file.value(fun)
    if not target:
        return None
    # A local provider can expose the same delivery contract as the queue.
    fn = file.source.functions.get(file.source.resolve(target))
    if fn and not binding(target) and not any(c.type == 'async' for m in children(fn)
                                              if m.type == 'function_modifiers' for c in m.children):
        typ = field(fn, 'return_type')
        if file.nominal(typ, owned=True) == COMPLETION:
            return fun, path(target), 'completion'
        params = field(typ, 'type_arguments')
        if (params and children(params) and file.nominal(typ) in ('Result', 'std::result::Result', 'core::result::Result')
                and file.nominal(children(params)[0], owned=True) == COMPLETION):
            return fun, path(target), 'admission'
    args = children(field(call, 'arguments'))
    if target.type == 'field_expression':
        receiver = field(target, 'value')
        method = text(field(target, 'field')).removeprefix('r#')
        count = len(args)
    elif target.type == 'scoped_identifier':
        receiver = None
        method = path(field(target, 'name'))
        count = len(args) - 1
    else:
        return None
    at = (field(fun, 'field') or field(fun, 'name')) if fun == target else fun
    if method == 'publish_durable' and producer_method(file.source, call):
        return at, 'publish_durable', 'durable'
    if method in adapters.ASYNC_PUBLISH and producer_method(file.source, call):
        return at, method, 'durable_future'
    if (method, count) not in {('submit', 2), ('execute', 5), ('execute', 4), ('wait', 0), ('receive', 0), ('save', 1)}:
        return None
    owner = file.receiver_type(receiver) if receiver else file.nominal(field(target, 'path'))
    if method == 'execute' and count == 4 and owner == PROVIDER:
        return at, 'AggregateProvider::execute', 'admission'
    if (method, count) in (('submit', 2), ('execute', 5)) and owner == QUEUE:
        return at, 'CommandQueue::' + method, 'admission'
    if method in ('wait', 'receive') and (owner == COMPLETION or (receiver and file.completion(receiver))):
        return at, 'Completion::' + method, 'reply' if method == 'wait' else 'future'
    if method == 'save':
        if not hasattr(file, 'field_saves'):
            file.field_saves = adapters.writer_saves(file.source)
        if owner == WRITER or call in file.field_saves:
            return at, 'EventWriter::save', 'durable'
    return None


def diagnostics(source, filename, file=None):
    file = file or FileTypes(source)
    tests = set(test_functions(source))
    test_package = any(p.endswith(('.Domain.Tests', '.IntegrationTests')) for p in filename.parts[:-1])
    if not test_package:
        for fn in source.functions.values():
            if fn in tests or not field(fn, 'body'):
                continue
            for param in children(field(fn, 'parameters')):
                typ, pattern = field(param, 'type'), field(param, 'pattern')
                if (not typ or not pattern or file.nominal(typ, owned=True) != COMPLETION
                        or pattern.type not in ('identifier', '_')):
                    continue
                refs = _uses(param)
                use = next(refs, False)
                if use is False or (use and next(refs, False) is False and _discard(file, use, 'completion')):
                    yield diagnostic('QG110', 'discarded Completion parameter; pass it on or wait for delivery.',
                                     rule='Completion', discarded='completion', **position(pattern))
    for call in source.calls:
        origin = _origin(file, call)
        if not origin:
            continue
        at, rule, stage = origin
        # A filename merely containing "Tests" must not switch off the check.
        if stage not in ('durable', 'durable_future') and (test_package or any(p in tests for p in parents(call))):
            continue
        lost = _discard(file, call, stage)
        if not lost:
            continue
        if lost in ('worker', 'joined'):
            code, advice = 'QG111', 'lost background write result; join the worker and check the returned Result.'
        elif lost == 'durable_future':
            code, advice = 'QG111', 'discarded publication future; await it and handle the durable Result.'
        elif lost == 'durable':
            code, advice = 'QG111', 'discarded durable Result; propagate or handle the failure before acknowledging.'
        else:
            code = 'QG110'
            advice = {'admission': 'discarded admission Result; admission is not a commit.',
                      'completion': 'discarded Completion; await receive() or wait at a synchronous boundary.',
                      'future': 'discarded receive() future before awaiting the command reply.',
                      'reply': 'discarded delivery Result; do not acknowledge an unknown or failed write.'}[lost]
        yield diagnostic(code, advice, rule=rule, discarded=lost, **position(at))
