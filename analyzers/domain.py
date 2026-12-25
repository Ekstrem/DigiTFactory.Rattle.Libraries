"""Domain type contracts and QG-016/017/023/024/025 for flat and staged operations."""

from . import catalog, construction, domain_types
from .syntax import (Source, bare, binding, children, field, follow, mutable, parents,
                     path, position, qualified, text, walk)


INFRASTRUCTURE = (
    'std::fs', 'std::io', 'std::net', 'std::process', 'std::env', 'std::thread',
    'std::sync', 'std::cell', 'core::cell', 'core::sync', 'std::time::SystemTime', 'std::time::Instant',
    'dtf_eventbus', 'dtf_postgres', 'dtf_crosscutting', 'dtf_seedworks::ReadRepository',
    'dtf_seedworks::QueryableReadRepository', 'dtf_seedworks::ReadModelStore', 'dtf_seedworks::ModelRepository',
    'dtf_seedworks::EventWriter', 'dtf_seedworks::EventBusProducer',
)
LAYERS = {'application', 'domain_services', 'infrastructure', 'storage', 'api'}


def dependencies(source, node):
    if node is None:
        return
    for part in walk(node):
        if part.type not in ('scoped_identifier', 'scoped_type_identifier', 'identifier', 'type_identifier'):
            continue
        if part.parent.type in ('scoped_identifier', 'scoped_type_identifier'):
            continue
        name = source.resolve(part)
        for prefix in INFRASTRUCTURE:
            if name == prefix or name.startswith(prefix + '::'):
                yield f'infrastructure {prefix}'
        if LAYERS.intersection(name.split('::')[:-1]):
            yield f'infrastructure {name}'


def impurities(source, predicate, stage):
    body = field(predicate, 'body')
    yield from dependencies(source, body)
    for node in walk(body):
        if node.type == 'macro_invocation' and path(field(node, 'macro')) in (
                'print', 'println', 'eprint', 'eprintln', 'dbg', 'env', 'include_str', 'include_bytes'):
            yield f'infrastructure {path(field(node, "macro"))}!'
        if node.type not in ('identifier', 'self'):
            continue
        decl = binding(node)
        if decl is None:
            if source.resolve(node) in source.globals:
                yield f'static state {path(node)}'
            continue
        if decl.start_byte >= predicate.start_byte:
            continue  # predicate parameters and locals are not captured state
        name = path(node)
        ty = field(decl, 'type')
        yield from dependencies(source, ty)
        if stage == 'state':
            yield f'state captures {name}'
        elif mutable(decl) or mutable(ty):
            yield f'mutable input {name}'
        elif source.resolve(ty) not in source.values:
            yield f'input {name} has no verified ValueObject type'


def arguments(call):
    return children(field(call, 'arguments'))


def rules(source, expr):
    """Recover registration order, including a simple immutable local chain."""
    items = []
    while True:
        current, _ = follow(expr)
        if current is None or current.type != 'call_expression':
            return None
        fun = bare(field(current, 'function'))
        args = arguments(current)
        if fun.type == 'field_expression' and text(field(fun, 'field')) == 'and' and len(args) == 1:
            items.append(args[0])
            expr = field(fun, 'value')
            continue
        target = source.resolve(fun)
        if target == 'dtf_seedworks::Rules::one' and len(args) == 1:
            items.append(args[0])
        elif target != 'dtf_seedworks::Rules::skip' or args:
            return None
        return list(reversed(items))


def specification(source, arg):
    node, alias = follow(arg)
    if node is not None and node.type == 'closure_expression':
        pos = position(node)
        return alias or f'closure@{pos["line"]}:{pos["column"]}', node
    if node is not None and path(node) and binding(node) is None:
        name = source.resolve(node)
        return name, source.functions.get(name)
    return '?', None


def matrix(row):
    def show(items):
        return '[' + ', '.join(items) + ']'
    return (f'Operation = {row["operation"]}; CommandSpecs = {show(row["command"])}; '
            f'StateSpecs = {show(row["state"])}; Skipped = {show(row["skipped"])}')


def diagnostic(number, node, operation, rule, stage, message):
    return catalog.diagnostic('QG' + number, message, operation=operation, rule=rule, stage=stage, **position(node))


def analyze(data):
    return inspect_source(Source(data))


def inspect_source(source, domain_project=False, types=None, notice=None):
    operations, gaps, hidden = [], [], set()
    types = types or domain_types.single(source)
    diagnostics = list(construction.diagnostics(source, domain_project, hidden, types, notice))
    diagnostics.extend(types.diagnostics)
    for spec in types.declared:
        reasons = set(spec.issues)
        for owner, fn, _ in spec.methods:
            reasons.update(impurities(owner, fn, 'state'))
            reasons.update(dependencies(owner, field(fn, 'parameters')))
            reasons.update(dependencies(owner, field(fn, 'return_type')))
        if reasons:
            diagnostics.append(diagnostic('024', spec.at, spec.name, path(spec.at), ','.join(sorted(spec.roles)),
                                          '; '.join(sorted(reasons))))
    checked = set()
    purity = {}
    for call in source.calls:
        kind = construction.root_kind(source, call, types)
        if not kind:
            continue
        owner = next((p for p in parents(call) if p.type == 'function_item'), None)
        operation = qualified(owner) if owner is not None else '<module>'
        if (domain_project and owner in types.non_decision_exports and owner not in checked
                and next(p for p in parents(call) if p.type in ('function_item', 'closure_expression', 'async_block')) == owner):
            checked.add(owner)
            diagnostics.append(diagnostic('007', field(owner, 'name'), operation, 'AggregateResult', 'result',
                                          f'{operation} must return {construction.RESULT}'))
        args = arguments(call)
        row = {**position(call), 'operation': operation, 'skipped': []}
        typed = set()
        if kind == construction.STAGED:
            stages, row['skipped'], error, typed = construction.stages(call)
            if error and call not in hidden:
                diagnostics.append(diagnostic('017', call, operation, 'AggregateOperation', 'chain', error))
        else:
            if len(args) != 4:
                gaps.append({**position(call), 'reason': 'expected four commit arguments'})
                continue
            stages = {stage: rules(source, expr) for stage, expr in zip(('command', 'state'), args[2:])}
        duplicates = []
        for stage, entries in stages.items():
            if entries is None:
                expr = args[2 if stage == 'command' else 3]
                gaps.append({**position(expr), 'reason': f'cannot resolve {stage} chain'})
                row[stage] = ['?']
                continue
            row[stage] = []
            if kind == construction.FLAT and not entries:
                row['skipped'].append('WithoutCommandValidation' if stage == 'command' else 'WithoutStateAssertions')
            seen, reported = set(), set()
            for arg in entries:
                if arg in typed:
                    candidate = types.rule_name(arg)
                    spec = types.specifications.get(candidate)
                    definition = spec.at if spec else types.standalone.get(candidate)
                    name = candidate if definition else '?'
                    if spec and stage in spec.roles:
                        types.registrations.add(spec.key)
                    elif definition:
                        diagnostics.append(diagnostic('016', arg, operation, name, stage,
                                                      f'{name} requires {domain_types.ROLES[stage]} for {stage}'))
                else:
                    name, definition = specification(source, arg)
                row[stage].append(name)
                if definition is None:
                    gaps.append({**position(arg), 'reason': f'cannot inspect {stage} predicate {name}'})
                    continue
                # Identity is the declaration, not the spelling or the closure body.
                key = ('typed', name) if arg in typed else ('function', definition.start_byte)
                if key in seen and key not in reported:
                    duplicates.append((stage, name, arg))
                    reported.add(key)
                seen.add(key)
                if arg in typed:
                    continue  # checked once at its type declaration, including unregistered rules
                reasons = set(impurities(source, definition, stage))
                if reasons:
                    at = field(definition, 'name') or definition
                    record = purity.setdefault(key, (at, operation, name, set(), set()))
                    record[3].add(stage)
                    record[4].update(reasons)
        if kind == construction.FLAT and len(row['skipped']) == 2:
            row['skipped'].append('WithoutValidation')
        operations.append(row)
        for stage, name, at in duplicates:
            diagnostics.append(diagnostic('025', at, operation, name, stage,
                                          f'repeated {stage} predicate {name}; {matrix(row)}'))
    for at, operation, name, stages, reasons in purity.values():
        diagnostics.append(diagnostic('024', at, operation, name, ','.join(sorted(stages)),
                                      '; '.join(sorted(reasons))))
    diagnostics.sort(key=lambda d: (d['line'], d['column'], d['id']))
    return {'operations': operations, 'diagnostics': diagnostics, 'gaps': gaps}


def unregistered(infos, report):
    """Project-only warning; absence in the supplied tree is not global dead code."""
    used = {key for info in infos.values() for key in info.registrations}
    for file, info in infos.items():
        issues = report[file.as_posix()]['diagnostics']
        for spec in info.declared:
            if spec.roles and spec.key not in used:
                issues.append(catalog.diagnostic('QG025W', f'{spec.name}: no typed registration in this domain',
                                                 rule=path(spec.at), **position(spec.at)))
        issues.sort(key=lambda d: (d['line'], d['column'], d['id']))
