"""QG-103 and the narrowly scoped QG-017/023 delegation exception.

Join by nominal identity within one explicit module tree, not by short type
name or filesystem proximity. This does not execute BUILD, expand macros,
select cfg branches, infer generic specializations or resolve method dispatch.
"""

from collections import defaultdict
from dataclasses import dataclass, field as member
from pathlib import Path

from . import construction, domain_types
from .catalog import diagnostic
from .crosscutting import generated
from .syntax import children, field, join, module, path, position, supertraits


@dataclass
class Info:
    diagnostics: list = member(default_factory=list)
    aggregate: set = member(default_factory=set)
    delegated: set = member(default_factory=set)


def _inspect(entries, sources, result):
    names = domain_types._Names(entries, sources)
    # The domain index knows the domain exports, not this additional service port.
    for scope in names.stars:
        key = join(scope, 'ResultNotifier')
        if key not in names.locals:
            names.aliases.setdefault(key, construction.NOTIFIER)

    # A standalone scan of Foo.rt may contain `use crate::XAggregate::XAggregate`.
    # With no crate root supplied the indexed alias points back to its own key.
    # Preserve the spelled aggregate suffix only; never grant a library port this way.
    def trait_name(scope, node):
        value = names.resolve(scope, node)
        raw = names.nominal(node)
        if not value and scope == 'crate' and raw.endswith('Aggregate'):
            target = names.aliases.get(join(scope, raw), '')
            if target == join(scope, raw, raw):
                return target
        return value

    declarations, bases, methods, shadowed = {}, defaultdict(set), [], set()
    for file, scope, item in entries:
        at = field(item, 'name')
        if item.type == 'struct_item' and path(at) == 'Notifier':
            owner = join(scope, 'Notifier')
            if owner in declarations:
                raise ValueError(f'{file}: ambiguous notifier declaration {owner}')
            declarations[owner] = file, at
        elif item.type == 'trait_item':
            bases[join(scope, path(at))].update(trait_name(scope, t) for t in supertraits(item))
        elif item.type == 'impl_item' and not any(c.type == '!' for c in item.children):
            owner = names.resolve(scope, field(item, 'type'))
            if not owner:
                continue  # wrapper, reference or parameter, not the declared nominal type
            if '::' not in owner:
                owner = join(scope, owner)  # unresolved short names must not join different modules
            interface = trait_name(scope, field(item, 'trait'))
            if interface:
                bases[owner].add(interface)
            for fn in children(field(item, 'body')):
                if fn.type != 'function_item':
                    continue
                if not field(item, 'trait') and path(field(fn, 'name')) == 'observers':
                    shadowed.add(owner)  # inherent accessors take precedence over the external trait
                if names.resolve(scope, field(fn, 'return_type')) == construction.RESULT:
                    methods.append((file, owner, interface, fn))

    def interfaces(owner):
        reached, pending = set(), list(bases[owner])
        while pending:
            node = pending.pop()
            if node and node not in reached:
                reached.add(node)
                pending.extend(bases[node])
        return reached

    aggregates, decorators = set(), set()
    for owner in declarations.keys() | {o for _, o, _, _ in methods}:
        ports = interfaces(owner)
        if any(t.endswith('Aggregate') for t in ports):
            aggregates.add(owner)
            if construction.NOTIFIER in ports:
                decorators.add(owner)
                continue
        if owner in declarations:
            file, at = declarations[owner]
            result[file].diagnostics.append(diagnostic(
                'QG103', 'Notifier must implement *Aggregate and dtf_seedworks::ResultNotifier',
                operation=owner.removeprefix('crate::'), rule='Notifier', **position(at)))

    for file, owner, interface, fn in methods:
        if owner in aggregates:
            result[file].aggregate.add(fn)
        if owner not in decorators or not interface.endswith('Aggregate'):
            continue
        # A registered notifier is not a blanket exception. Only the exact
        # return expression can bypass the usual direct Commit requirement.
        returns = list(construction.returned(fn))
        if owner not in shadowed and len(returns) == 1 and construction.delegates(fn, returns[0]):
            result[file].delegated.add(returns[0])
        elif owner in declarations:
            at = field(fn, 'name')
            result[file].diagnostics.append(diagnostic(
                'QG103', 'Delegate to the same inner operation and observe its unchanged result',
                rule='Notifier', operation=join(owner.removeprefix('crate::'), path(at)), **position(at)))


def scan(sources):
    result = {file: Info() for file in sources}
    items = {file: list(domain_types._items(source)) for file, source in sources.items() if not generated(source)}
    for modules in domain_types._crates(items):
        entries = [(file, join(prefix, module(n)), n) for file, prefix in modules.items() for n in items[file]]
        _inspect(entries, sources, result)
    for info in result.values():
        info.diagnostics.sort(key=lambda d: (d['line'], d['column']))
    return result


def single(source):
    file = Path('lib.rt')
    return scan({file: source})[file]
