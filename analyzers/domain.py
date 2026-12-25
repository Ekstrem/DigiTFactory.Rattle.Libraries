"""Domain type contracts and QG-016/017/023/024/025 for flat and staged operations."""

from functools import cache

from . import catalog, construction, domain_types, handler_logic
from .infrastructure import PORTS, SEED_PORTS
from .syntax import (Source, bare, binding, children, field, follow, mutable, parents,
                     path, position, qualified, text, walk)


INFRASTRUCTURE = (
    'std::fs', 'std::io', 'std::net', 'std::process', 'std::env', 'std::thread',
    'std::sync', 'std::cell', 'core::cell', 'core::sync', 'std::time::SystemTime', 'std::time::Instant',
    'dtf_eventbus', 'dtf_crosscutting',
)
LAYERS = {'application', 'domain_services', 'infrastructure', 'storage', 'api'}


class PortNames(domain_types.Traits):
    exports = domain_types.EXPORTS | PORTS

    @staticmethod
    def nominal(node):
        # A type alias for a borrowed trait object still depends on the port.
        # Do not grant the same equivalence to domain marker implementations.
        while node and node.type == 'reference_type':
            node = field(node, 'type')
        if node and node.type == 'dynamic_type':
            node = field(node, 'trait')
        return domain_types.Traits.nominal(node)

    def infrastructure(self, node):
        # Unlike Source.resolve, keep crate::dtf_* distinct from external crates.
        name = self.resolve(self._scope(node), node)
        if name == 'dtf_postgres' or name.startswith('dtf_postgres::'):
            return 'dtf_postgres'
        # A type, UFCS owner or explicit import, not a local variable.
        if node.type != 'identifier' or node.parent.type == 'use_list' or field(node.parent, 'alias') == node:
            port = '::'.join(name.split('::', 2)[:2])
            if port in SEED_PORTS:
                return port


def dependencies(source, node, names):
    if node is None:
        return
    for part in walk(node):
        if part.type not in ('scoped_identifier', 'scoped_type_identifier', 'identifier', 'type_identifier'):
            continue
        if part.parent.type in ('scoped_identifier', 'scoped_type_identifier'):
            continue
        if port := names.infrastructure(part):
            yield f'infrastructure {port}'
        name = source.resolve(part)
        for prefix in INFRASTRUCTURE:
            if name == prefix or name.startswith(prefix + '::'):
                yield f'infrastructure {prefix}'
        if LAYERS.intersection(name.split('::')[:-1]):
            yield f'infrastructure {name}'


def impurities(source, predicate, stage, names):
    body = field(predicate, 'body')
    yield from dependencies(source, predicate, names)  # Include parameter, return and generic bounds.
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
        yield from dependencies(source, ty, names)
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
    @cache
    def names(owner):
        # A specification's impl may live in a different source. Include local
        # imports and shadowing in that file, without merging lexical scopes.
        return PortNames.local(walk(owner.tree.root_node))

    operations, gaps, hidden = [], [], set()
    types = types or domain_types.single(source)
    legacy = dict(handler_logic.legacy_decisions(source, types)) if domain_project else {}
    diagnostics = list(construction.diagnostics(source, domain_project, hidden, types, notice, legacy))
    diagnostics.extend(types.diagnostics)
    for spec in types.declared:
        reasons = set(spec.issues)
        for owner, fn, _ in spec.methods:
            reasons.update(impurities(owner, fn, 'state', names(owner)))
        if reasons:
            diagnostics.append(diagnostic('024', spec.at, spec.name, path(spec.at), ','.join(sorted(spec.roles)),
                                          '; '.join(sorted(reasons))))
    checked = set()
    purity = {}
    for call in source.calls:
        kind = construction.root_kind(source, call, types)
        if not kind and call not in legacy:
            continue
        owner = next((p for p in parents(call) if p.type == 'function_item'), None)
        operation = qualified(owner) if owner is not None else '<module>'
        if (domain_project and owner in types.non_decision_exports and owner not in checked
                and next(p for p in parents(call) if p.type in ('function_item', 'closure_expression', 'async_block')) == owner):
            checked.add(owner)
            diagnostics.append(diagnostic('007', field(owner, 'name'), operation, 'AggregateResult', 'result',
                                          f'{operation} must return {construction.RESULT}'))
        if call in legacy:
            continue  # Compatibility decisions are never stages or coverage evidence.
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
                reasons = set(impurities(source, definition, stage, names(source)))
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
