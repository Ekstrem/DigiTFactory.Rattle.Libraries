"""Domain type contracts in the explicit module trees supplied to the CLI. No BUILD execution."""

from collections import defaultdict
from pathlib import Path

from .catalog import diagnostic
from .syntax import children, field, join, module, mutable, parents, path, position, supertraits, text, walk


MODEL = 'dtf_seedworks::AnemicModel'
AGGREGATE = 'dtf_seedworks::Aggregate'
ROOT = 'dtf_seedworks::AggregateRoot'
VALUE = 'dtf_seedworks::ValueObject'
SUPERS = {AGGREGATE: MODEL, ROOT: VALUE, 'dtf_seedworks::Entity': VALUE}
MARKERS = {name.split('::')[-1] for name in {*SUPERS, *SUPERS.values()}}
TYPES = ('struct_item', 'enum_item', 'trait_item')
CELLS = {f'{lib}::cell::{name}' for lib in ('std', 'core') for name in ('Cell', 'RefCell', 'UnsafeCell')}


def _items(source):
    for node in walk(source.tree.root_node):
        if node.type in (*TYPES, 'impl_item', 'type_item', 'mod_item', 'use_declaration') and not any(
                p.type in ('block', 'trait_item', 'impl_item') for p in parents(node)):
            yield node


def _crates(items):
    """Follow mod declarations only among the given files. Each disconnected root is independent."""
    inputs = {file.absolute().as_posix(): file for file in items}
    mods = {file: [join(module(n), path(field(n, 'name'))) for n in nodes
                   if n.type == 'mod_item' and not field(n, 'body')] for file, nodes in items.items()}

    def edges(file, directory, tentative=False):
        for name in mods[file]:
            stem = directory.joinpath(*name.split('::'))
            matches = [inputs[p.as_posix()] for p in (stem.with_suffix('.rt'), stem / 'mod.rt')
                       if p.as_posix() in inputs]
            if len(matches) > 1 and not tentative:
                raise ValueError(f'Ambiguous module {name} in {file}')
            for match in matches:
                yield match, name, stem

    # A crate root may have any name, for example IJournal.rt. Non-root files
    # foo.rt and foo/mod.rt both resolve their own children below foo/.
    claimed = set()
    while remaining := items.keys() - claimed:
        incoming = set()
        for file in remaining:
            directory = file.absolute().parent
            for base in (directory, directory / file.stem):
                incoming.update(child for child, _, _ in edges(file, base, tentative=True) if child != file)
        if not remaining - incoming:
            raise ValueError(f'Cyclic module ownership: {sorted(remaining)}')
        for root in sorted(remaining - incoming):
            stack = [(root, 'crate', root.absolute().parent)]
            modules = {}
            while stack:
                file, prefix, directory = stack.pop()
                if file in claimed:
                    raise ValueError(f'Module in multiple trees: {file}')
                claimed.add(file)
                modules[file] = prefix
                stack.extend((child, join(prefix, name), base) for child, name, base in edges(file, directory))
            yield modules


class _Names:
    """Keep crate-local symbols separate from external SeedWorks names, even under aliases."""

    def __init__(self, entries, sources):
        self.locals = set()
        self.aliases = {}
        self.stars = set()
        imported = set()
        for file, scope, item in entries:
            name = join(scope, path(field(item, 'name')))
            if item.type in (*TYPES, 'mod_item'):
                self.locals.add(name)
            elif item.type == 'type_item':
                self.aliases[name] = self.nominal(field(item, 'type'))
            elif item.type == 'use_declaration' and scope not in imported:
                imported.add(scope)
                for alias, full in sources[file].imports.get(item.parent, {}).items():
                    if full != alias:
                        self.aliases[join(scope, alias)] = full
                if 'dtf_seedworks' in sources[file].globs.get(item.parent, ()):
                    self.stars.add(scope)

    @staticmethod
    def nominal(node):
        # A marker implemented on &T or on a wrapper does not belong to T.
        return path(node) if node is not None and node.type in (
            'type_identifier', 'scoped_type_identifier', 'generic_type') else ''

    def resolve(self, scope, node):
        raw = self.nominal(node)
        relative = False
        seen = set()
        while raw:
            head, _, tail = raw.partition('::')
            if head == 'crate':
                relative = True
                scope, raw = 'crate', tail
                continue
            if head in ('self', 'super'):
                relative = True
                if head == 'super':
                    scope = scope.rpartition('::')[0]
                    if not scope:
                        return ''
                raw = tail
                continue
            local = join(scope, head)
            if local in self.aliases:
                if local in seen or not self.aliases[local]:
                    return ''
                seen.add(local)
                relative = False
                raw = join(self.aliases[local], tail)
            elif local in self.locals:
                if not tail:
                    return local
                relative = True
                scope, raw = local, tail
            elif scope in self.stars and head in MARKERS:
                return join('dtf_seedworks', raw)
            else:
                return join(scope, raw) if relative else raw
        return ''


def _public(item):
    return any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(item))


def _fields(body):
    if not body:
        return
    if body.type == 'ordered_field_declaration_list':
        for index, ty in enumerate(body.children_by_field_name('type')):
            prev = ty.prev_named_sibling
            while prev and prev.type in ('line_comment', 'block_comment'):
                prev = prev.prev_named_sibling
            yield str(index), ty, ty, prev is not None and text(prev) == 'pub'
    for node in children(body):
        if node.type == 'field_declaration':
            at = field(node, 'name')
            yield text(at).removeprefix('r#'), at, field(node, 'type'), _public(node)
        if node.type == 'enum_variant':
            yield from _fields(field(node, 'body'))


def _exposure(names, scope, item):
    if item.type == 'impl_item':
        for method in children(field(item, 'body')):
            if method.type != 'function_item' or not _public(method):
                continue
            for param in children(field(method, 'parameters')):
                ty = field(param, 'type')
                if ((param.type == 'self_parameter' and mutable(param) and any(c.type == '&' for c in param.children))
                        or (path(field(param, 'pattern')) == 'self' and ty and ty.type == 'reference_type' and mutable(ty))):
                    at = field(method, 'name')
                    yield path(at), at, 'public &mut self method'
        return
    for member, at, ty, public in _fields(field(item, 'body')):
        if public:
            yield member, at, 'public field'
        elif any(names.resolve(scope, part) in CELLS for part in walk(ty)):
            yield member, at, 'interior mutable cell'


def _inspect(entries, sources, result):
    names = _Names(entries, sources)
    bases = defaultdict(set)
    for name, parent in SUPERS.items():
        bases[name].add(parent)
    declarations, surfaces = [], []
    for file, scope, item in entries:
        if item.type in TYPES:
            at = field(item, 'name')
            name = join(scope, path(at))
            declarations.append((file, name, at, item.type))
            if item.type == 'trait_item':
                bases[name].update(names.resolve(scope, n) for n in supertraits(item))
            else:
                surfaces.append((file, scope, item, name))
        if item.type == 'impl_item':
            target, trait = field(item, 'type'), field(item, 'trait')
            params = field(item, 'type_parameters')
            if params and any(path(field(p, 'name')) == path(target) for p in children(params)):
                continue
            owner = names.resolve(scope, target)
            if not owner or any(c.type == '!' for c in item.children):
                continue
            if trait:
                bases[owner].add(names.resolve(scope, trait))
            else:
                surfaces.append((file, scope, item, owner))

    def ancestors(name):
        visited, pending = set(), list(bases[name])
        while pending:
            node = pending.pop()
            if node and node not in visited:
                visited.add(node)
                pending.extend(bases[node])
        return visited

    for file, name, at, kind in declarations:
        rule = path(at)
        if kind == 'trait_item' and rule.endswith('AnemicModel'):
            code, need = '010', MODEL
        elif kind == 'trait_item' and rule.endswith('Root'):
            code, need = '013', ROOT
        elif kind != 'trait_item' and rule.endswith(('ValueObject', 'Value')):
            code, need = '014', VALUE
        else:
            continue
        if need not in ancestors(name):
            result[file].append(diagnostic('QG' + code, f'{rule} requires {need}',
                                           rule=rule, required=need, **position(at)))

    for file, scope, item, owner in surfaces:
        traits = ancestors(owner)
        codes = []
        if AGGREGATE in traits or {'Implementation', 'implementation'}.intersection(file.absolute().parent.parts):
            codes.append('006')
        if MODEL in traits:
            codes.append('011')
        if VALUE in traits:
            codes.append('015')
        if not codes:
            continue
        for member, at, reason in _exposure(names, scope, item):
            for code in codes:
                name = owner.removeprefix('crate::')
                result[file].append(diagnostic('QG' + code, f'{name} exposes {reason}: {member}',
                                               rule=member, owner=name, exposure=reason, **position(at)))


def scan(sources):
    result = {file: [] for file in sources}
    items = {file: list(_items(source)) for file, source in sources.items()}
    for modules in _crates(items):
        entries = [(file, join(prefix, module(n)), n) for file, prefix in modules.items() for n in items[file]]
        _inspect(entries, sources, result)
    return result


def single(source):
    file = Path('lib.rt')
    return scan({file: source})[file]
