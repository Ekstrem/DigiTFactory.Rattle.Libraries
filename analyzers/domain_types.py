"""Domain type contracts in the explicit module trees supplied to the CLI. No BUILD execution."""

from collections import defaultdict
from dataclasses import dataclass, field as member
from pathlib import Path

from . import construction
from .catalog import diagnostic
from .syntax import (bare, binding, children, field, join, module, mutable, parents, path, pattern_binding,
                     position, supertraits, text, uses, walk)


MODEL = 'dtf_seedworks::AnemicModel'
AGGREGATE = 'dtf_seedworks::Aggregate'
ROOT = 'dtf_seedworks::AggregateRoot'
VALUE = 'dtf_seedworks::ValueObject'
CONTEXT_MODEL = 'dtf_seedworks::ContextModel'
CONTEXT_AGGREGATE = 'dtf_seedworks::ContextAggregate'
CONTEXT_ROOT = 'dtf_seedworks::ContextRoot'
CONTEXT_VALUE = 'dtf_seedworks::ContextValue'
SPECIFICATION = 'dtf_seedworks::BusinessOperationSpecification'
VALIDATOR = 'dtf_seedworks::BusinessOperationValidator'
ASSERTION = 'dtf_seedworks::BusinessOperationAssertion'
RESULT_SPECIFICATION = 'dtf_seedworks::ResultSpecification'
RESULT_VALIDATOR = 'dtf_seedworks::ResultValidator'
RESULT_ASSERTION = 'dtf_seedworks::ResultAssertion'
MODEL_VALIDATOR = 'dtf_seedworks::ModelValidator'
ENTITY_VALIDATOR = 'dtf_seedworks::EntityValidator'
OPERATION_VALIDATOR = 'dtf_seedworks::OperationValidator'
# Only business roles may register with AggregateOperation. Naming is broader.
ROLES = {'command': VALIDATOR, 'state': ASSERTION}
VALIDATORS = (VALIDATOR, RESULT_VALIDATOR, ENTITY_VALIDATOR, OPERATION_VALIDATOR)
ASSERTIONS = (ASSERTION, RESULT_ASSERTION)
PURE_PORTS = {SPECIFICATION, RESULT_SPECIFICATION, OPERATION_VALIDATOR}
SUCCESS_VALUES = {
    (SPECIFICATION, 'failure'): {'dtf_seedworks::Outcome::Success', 'dtf_seedworks::Check::Pass',
                                 'dtf_seedworks::SpecificationFailure::Success'},
    (RESULT_SPECIFICATION, 'domain_result'): {'dtf_seedworks::Outcome::Success'},
}
# Nominal edges only. The compiler checks the arguments, including agreement on C.
SUPERS = {AGGREGATE: (MODEL,), ROOT: (VALUE,), 'dtf_seedworks::Entity': (VALUE,),
          CONTEXT_MODEL: (MODEL,), CONTEXT_AGGREGATE: (AGGREGATE, CONTEXT_MODEL),
          CONTEXT_ROOT: (ROOT, CONTEXT_VALUE), CONTEXT_VALUE: (VALUE,),
          'dtf_seedworks::HasComplexKey': ('dtf_seedworks::HasKey', 'dtf_seedworks::HasVersion'),
          VALIDATOR: (SPECIFICATION,), ASSERTION: (SPECIFICATION,),
          RESULT_VALIDATOR: (RESULT_SPECIFICATION,), RESULT_ASSERTION: (RESULT_SPECIFICATION,),
          ENTITY_VALIDATOR: (MODEL_VALIDATOR,), OPERATION_VALIDATOR: (MODEL_VALIDATOR,)}
MARKERS = {name.split('::')[-1] for name in set(SUPERS).union(*SUPERS.values())}
GUID = 'dtf_seedworks::Guid'
LEGACY = 'dtf_seedworks::legacy'
LEGACY_EXPORTS = {'validate_command', 'Specification', 'NamedOperation', 'ModelOperation', 'NamedAggregate',
                  'Scope', 'BoundedContextScope', 'Operations'}
EXPORTS = MARKERS | {'Guid', 'AggregateOperation', 'AggregateResult', 'SpecificationFailure', 'Outcome', 'Check',
                     'KeyedEvent', 'ValidationReport', 'OutcomeReport', 'legacy'}
IMPLEMENTATION = {'implementation', 'Implementation'}
TYPES = ('struct_item', 'enum_item', 'trait_item')
ITEMS = (*TYPES, 'impl_item', 'type_item', 'mod_item', 'use_declaration', 'function_item', 'extern_crate_declaration')
CELLS = {f'{lib}::cell::{name}' for lib in ('std', 'core') for name in ('Cell', 'RefCell', 'UnsafeCell')}


@dataclass
class Specification:
    name: str
    file: Path
    at: object
    roles: set  # AggregateOperation stages only; empty for standalone checks.
    accepts_input: bool
    methods: list
    issues: set

    @property
    def key(self):
        return self.file, self.name


@dataclass
class TypeInfo:
    diagnostics: list = member(default_factory=list)
    business: set = member(default_factory=set)
    non_decision_exports: set = member(default_factory=set)
    # Key by syntax node, not name: different impls may share a method name.
    returns: dict = member(default_factory=dict)
    # One shared nominal index per explicit module tree. Keep registrations
    # local to the inspected file so multiple trees cannot satisfy one another.
    prefix: str = 'crate'
    names: object = None
    specifications: dict = member(default_factory=dict)
    standalone: dict = member(default_factory=dict)
    registrations: set = member(default_factory=set)
    declared: list = member(default_factory=list)

    def rule_name(self, arg):
        """Resolve unit, tuple and named forms, or explicit local type annotations."""
        node = bare(arg)
        while node and node.type == 'identifier':
            decl = binding(node)
            if pattern_binding(node, decl):
                return None
            if decl is None:
                break
            if mutable(decl):
                return None
            if ty := field(decl, 'type'):
                while ty and ty.type == 'reference_type':
                    ty = field(ty, 'type')
                return self.names.expression(ty, self.prefix)
            if decl.type != 'let_declaration':
                return None
            node = bare(field(decl, 'value'))
        if not node:
            return None
        if node.type == 'call_expression':
            node = bare(field(node, 'function'))
            if node and (binding(node) or (node.type == 'identifier' and pattern_binding(node))):
                return None
        elif node.type == 'struct_expression':
            node = field(node, 'name')
        if not node or node.type not in ('identifier', 'type_identifier', 'scoped_type_identifier', 'scoped_identifier'):
            return None
        return self.names.expression(node, self.prefix)

    def returns_result(self, source, fn):
        if fn in self.returns:
            return self.returns[fn]
        return construction.result_type(source, field(fn, 'return_type'))


def _items(source):
    for node in walk(source.tree.root_node):
        if node.type in ITEMS and not any(p.type in ('block', 'trait_item', 'impl_item') for p in parents(node)):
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

    exports = EXPORTS

    def __init__(self, entries):
        self.locals = set()
        self.aliases = {}
        self.stars = set()
        globs = []
        functions = set()
        for _, scope, item in entries:
            name = join(scope, path(field(item, 'name')))
            if item.type in (*TYPES, 'mod_item'):
                self.locals.add(name)
            elif item.type == 'function_item':
                functions.add(name)
            elif item.type == 'type_item':
                self.aliases[name] = self.nominal(field(item, 'type'))
            elif item.type == 'extern_crate_declaration':
                crate = path(field(item, 'name'))
                self.aliases[join(scope, path(field(item, 'alias')) or crate)] = '::' + crate
            elif item.type == 'use_declaration':
                arg = field(item, 'argument')
                for alias, full in uses(arg):
                    if text(arg).startswith('::'):
                        full = '::' + full
                    if alias == '*':
                        globs.append((scope, full))
                    elif full != alias:
                        self.aliases[join(scope, alias)] = full
        # A renamed library glob works in either declaration order. A local
        # module or another crate renamed to dtf_seedworks cannot grant markers.
        self.stars = {scope for scope, target in globs if self.qualify(scope, target) == 'dtf_seedworks'}
        # A root glob imports the module, not its contents. Explicit declarations
        # and imports take precedence over a separate legacy::* glob.
        for owner, exports in ((LEGACY, LEGACY_EXPORTS), (LEGACY + '::Specification', ('Command', 'State'))):
            for scope, target in globs:
                if self.qualify(scope, target) == owner:
                    for item in exports:
                        key = join(scope, item)
                        if key not in self.locals and key not in functions:
                            self.aliases.setdefault(key, join(owner, item))

    @staticmethod
    def nominal(node):
        # A marker implemented on &T or on a wrapper does not belong to T.
        if node is None or node.type not in ('type_identifier', 'scoped_type_identifier', 'generic_type',
                                             'identifier', 'scoped_identifier', 'generic_type_with_turbofish'):
            return ''
        raw = path(node)
        if text(node).startswith('::'):
            return '::' + raw
        head = raw.partition('::')[0]
        if any(path(field(p, 'name')) == head for parent in parents(node)
               if (params := field(parent, 'type_parameters')) for p in children(params)):
            return ''  # Includes type aliases with parameters shadowing imported names.
        return raw

    def resolve(self, scope, node):
        return self.qualify(scope, self.nominal(node))

    def expression(self, node, prefix):
        # A local declaration or parameter can hide a unit or tuple constructor.
        raw = self.nominal(node)
        if not raw or raw.startswith('::'):
            return raw.removeprefix('::')
        head, _, tail = raw.partition('::')
        scope = join(prefix, module(node))
        for parent in parents(node):
            if parent.type == 'mod_item':
                break
            if parent.type != 'block':
                continue
            seed_glob = False
            for item in children(parent):
                if item.type == 'use_declaration':
                    arg = field(item, 'argument')
                    for alias, full in uses(arg):
                        if text(arg).startswith('::'):
                            full = '::' + full
                        if alias == head:
                            return self.qualify(scope, join(full, tail))
                        if alias == '*' and head in self.exports and self.qualify(scope, full) == 'dtf_seedworks':
                            seed_glob = True
                elif item.type in (*TYPES, 'type_item', 'const_item', 'static_item', 'function_item', 'mod_item'):
                    if path(field(item, 'name')) == head:
                        return ''
            if seed_glob:
                return join('dtf_seedworks', raw)
        return self.qualify(scope, raw)

    def qualify(self, scope, raw):
        relative = False
        seen = set()
        while raw:
            if raw.startswith('::'):
                return raw[2:]
            head, _, tail = raw.partition('::')
            if head == 'crate':
                relative = True
                scope, raw = 'crate', tail
                continue
            if head in ('self', 'super'):
                relative = True
                while scope.rpartition('::')[2].startswith('#'):
                    scope = scope.rpartition('::')[0]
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
            elif scope in self.stars and head in self.exports:
                return join('dtf_seedworks', raw)
            elif scope.rpartition('::')[2].startswith('#'):
                scope = scope.rpartition('::')[0]  # Enclosing lexical scope of a file-local block.
            else:
                return join(scope, raw) if relative else raw
        return ''


class Traits(_Names):
    """Positive, nominal impls and supertraits, shared by domain and file-local checks."""

    def __init__(self, entries):
        super().__init__(entries)
        self.bases = defaultdict(set, {name: set(bases) for name, bases in SUPERS.items()})
        self.value_impls = set()
        for _, scope, item in entries:
            if item.type == 'trait_item':
                name = join(scope, path(field(item, 'name')))
                self.bases[name].update(self.resolve(scope, n) for n in supertraits(item))
            elif item.type == 'impl_item' and field(item, 'trait') and not any(c.type == '!' for c in item.children):
                owner = self.resolve(scope, field(item, 'type'))
                if owner:
                    base = self.resolve(scope, field(item, 'trait'))
                    self.bases[owner].add(base)
                    if base == VALUE:
                        self.value_impls.add(owner)

    @staticmethod
    def _scope(node):
        # A local declaration is visible throughout its own block, never its siblings.
        blocks = [f'#{p.start_byte}' for p in parents(node) if p.type == 'block']
        return join('crate', module(node), *reversed(blocks))

    @classmethod
    def local(cls, nodes):
        # Respect the caller's product/test boundary. Do not join unrelated files.
        return cls([(None, cls._scope(n), n) for n in nodes if n.type in ITEMS and
                    (n.parent.type in ('source_file', 'block') or n.parent.parent.type == 'mod_item')])

    def ancestors(self, name):
        visited, pending = set(), list(self.bases.get(name, ()))
        while pending:
            node = pending.pop()
            if node and node not in visited:
                visited.add(node)
                pending.extend(self.bases.get(node, ()))
        return visited

    @staticmethod
    def _local_name(name):
        # Match FileTypes' local names without turning a local facsimile into the library.
        return name if name.startswith('crate::dtf_seedworks::') else name.removeprefix('crate::')

    def matching(self, *roots):
        return set(roots) | {self._local_name(name) for name in self.bases if not self.ancestors(name).isdisjoint(roots)}

    def file_name(self, node):
        return self._local_name(self.resolve(self._scope(node), node))

    def file_marker(self, node, resolved, known):
        # A local declaration or imported lookalike can hide a marked name.
        # Keep FileTypes' inference for type parameters and other expressions.
        name = self.file_name(node)
        return name if name in known or (resolved in known and '::' in name) else ''


def _public(item):
    return any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(item))


def _parameters(fn):
    return [p for p in children(field(fn, 'parameters')) if p.type in ('parameter', 'self_parameter')]


def _receiver(fn):
    return any(p.type == 'self_parameter' or path(field(p, 'pattern')) == 'self' for p in _parameters(fn))


def _async(fn):
    return any(token.type == 'async' for part in children(fn) if part.type == 'function_modifiers'
               for token in part.children)


def _returns_owner(names, scope, fn, owner):
    target = field(fn, 'return_type')
    return target is not None and (path(target) == 'Self' and target.type == 'type_identifier'
                                   or names.resolve(scope, target) == owner)


def _factory(names, scope, fn, owner, code):
    if not _public(fn) or _receiver(fn) or _async(fn):
        return False
    name = path(field(fn, 'name'))
    if name != 'create_instance' and (code == '015' or name != 'create'):
        return False
    if not _returns_owner(names, scope, fn, owner):
        return False
    if code == '012':
        params = _parameters(fn)
        return bool(params) and names.resolve(scope, field(params[0], 'type')) == GUID
    return True


def _fields(body, *, restricted=False):
    if not body:
        return
    if body.type == 'ordered_field_declaration_list':
        for index, ty in enumerate(body.children_by_field_name('type')):
            prev = ty.prev_named_sibling
            while prev and prev.type in ('line_comment', 'block_comment'):
                prev = prev.prev_named_sibling
            visible = prev is not None and prev.type == 'visibility_modifier' and (restricted or text(prev) == 'pub')
            yield str(index), ty, ty, visible
    for node in children(body):
        if node.type == 'field_declaration':
            at = field(node, 'name')
            visible = _public(node) or (restricted and any(c.type == 'visibility_modifier' for c in children(node)))
            yield text(at).removeprefix('r#'), at, field(node, 'type'), visible
        if node.type == 'enum_variant':
            yield from _fields(field(node, 'body'), restricted=restricted)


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
        elif any(names.resolve(scope, part) in CELLS for part in walk(ty)
                 if part.parent.type not in ('scoped_type_identifier', 'generic_type')):
            yield member, at, 'interior mutable cell'


def _inspect(entries, sources, result, modules):
    names = Traits(entries)
    ancestors = names.ancestors
    specs, standalone, purity = {}, {}, {}
    for file, prefix in modules.items():
        info = result[file]
        info.names, info.prefix, info.specifications = names, prefix, specs
        info.standalone = standalone
    declarations, surfaces, functions = [], [], []
    methods = defaultdict(list)
    for file, scope, item in entries:
        if item.type in TYPES:
            at = field(item, 'name')
            name = join(scope, path(at))
            declarations.append((file, name, at, item))
            if item.type != 'trait_item':
                surfaces.append((file, scope, item, name))
        elif item.type == 'function_item':
            functions.append((file, scope, item, '', ''))
        elif item.type == 'impl_item':
            target, trait = field(item, 'type'), field(item, 'trait')
            owner = names.resolve(scope, target)
            if not owner or any(c.type == '!' for c in item.children):
                continue
            interface = names.resolve(scope, trait)
            if not trait:
                surfaces.append((file, scope, item, owner))
            for fn in children(field(item, 'body')):
                if fn.type == 'function_item':
                    functions.append((file, scope, fn, owner, interface))
                    if not trait:
                        methods[owner].append((scope, fn))

    members = defaultdict(list)
    for file, scope, fn, owner, interface in functions:
        # OperationValidator inherits its actual validation method from ModelValidator.
        # An entity-only validator does not introduce a specification purity obligation.
        if owner and (not interface or interface in PURE_PORTS
                      or not ancestors(interface).isdisjoint((RESULT_SPECIFICATION, OPERATION_VALIDATOR))
                      or (interface == MODEL_VALIDATOR and OPERATION_VALIDATOR in ancestors(owner))):
            members[owner].append((sources[file], fn, interface))

    for file, name, at, item in declarations:
        kind = item.type
        rule = path(at)
        traits = ancestors(name)
        findings = result[file].diagnostics
        if kind != 'trait_item':
            if SPECIFICATION not in traits and (RESULT_SPECIFICATION in traits or MODEL_VALIDATOR in traits):
                # Recognize a wrong registration without admitting it to the business index.
                standalone[name] = at
            if not traits.isdisjoint(PURE_PORTS):
                roles = {stage for stage, marker in ROLES.items() if marker in traits}
                accepts_input = (traits.isdisjoint(ASSERTIONS)
                                 and not traits.isdisjoint((VALIDATOR, RESULT_VALIDATOR, OPERATION_VALIDATOR)))
                issues = set()
                scope = name.rpartition('::')[0]
                if kind == 'enum_item' and len([n for n in children(field(item, 'body')) if n.type == 'enum_variant']) > 1:
                    issues.add('state in enum variants')
                for label, _, ty, public in _fields(field(item, 'body'), restricted=True):
                    vo = names.resolve(scope, ty)
                    if not accepts_input:
                        issues.add(f'state in field {label}')
                    elif public or kind == 'enum_item':
                        issues.add(f'exposed input {label}')
                    elif vo != 'dtf_serialization::Scalar' and vo not in names.value_impls:
                        issues.add(f'input {label} has no verified owned ValueObject type')
                if name in purity:
                    raise ValueError(f'{file}: ambiguous specification declaration {name}')
                spec = Specification(name, file, at, roles, accepts_input, members[name], issues)
                purity[name] = spec
                if SPECIFICATION in traits:
                    specs[name] = spec
                result[file].declared.append(spec)
            if _public(item) and IMPLEMENTATION.intersection(name.split('::')[1:-1]):
                findings.append(diagnostic('QG020', f'{rule}: implementation type must not be public',
                                           rule=rule, **position(at)))
            required = {}
            if AGGREGATE in traits:
                required['005'] = 'closed construction and pub create/create_instance returning Self'
            if rule in ('AnemicModel', 'DefaultAnemicModel'):
                required['012'] = 'pub create/create_instance(Guid, ...) returning Self'
            if VALUE in traits and kind == 'struct_item':
                required['015'] = 'closed construction and pub create_instance returning Self'
            for code, contract in required.items():
                # QG015 reports each public field separately; unit structs have no such location.
                fields = _fields(field(item, 'body'))
                open_constructor = ((code == '005' and (kind != 'struct_item' or all(f[3] for f in fields)))
                                    or (code == '015' and not any(fields)))
                if open_constructor or not any(_factory(names, scope, fn, name, code) for scope, fn in methods[name]):
                    findings.append(diagnostic('QG' + code, f'{rule} requires {contract}',
                                               rule=rule, required=contract, **position(at)))
        if kind == 'trait_item' and rule.endswith('AnemicModel'):
            code, needs = '010', (MODEL,)
        elif kind == 'trait_item' and rule.endswith('Root'):
            code, needs = '013', (ROOT,)
        elif kind != 'trait_item' and rule.endswith(('ValueObject', 'Value')):
            code, needs = '014', (VALUE,)
        elif kind != 'trait_item' and rule.endswith(('Validator', 'Assertion')):
            code, needs = '016', VALIDATORS if rule.endswith('Validator') else ASSERTIONS
        else:
            continue
        # A supertrait is an obligation, not the concrete impl required by
        # QG014. QG015 still guards all values, including derived markers.
        verified = name in names.value_impls if code == '014' else not traits.isdisjoint(needs)
        if not verified:
            need = ' or '.join(needs)
            findings.append(diagnostic('QG' + code, f'{rule} requires {need}',
                                       rule=rule, required=need, **position(at)))

    for file, scope, fn, owner, interface in functions:
        info = result[file]
        method = path(field(fn, 'name'))
        if forbidden := SUCCESS_VALUES.get((interface, method)):
            for value in construction.returned(fn):
                if (value.type in ('identifier', 'scoped_identifier') and not binding(value)
                        and not (value.type == 'identifier' and pattern_binding(value))
                        and names.expression(value, info.prefix) in forbidden):
                    info.diagnostics.append(diagnostic('QG018', f'{owner}: {method} cannot report success',
                                                       operation=owner, rule=method, **position(value)))
        if owner in purity and not interface and not _receiver(fn) and _returns_owner(names, scope, fn, owner):
            for param in children(field(fn, 'parameters')):
                if param.type != 'parameter':
                    continue
                vo = names.resolve(scope, field(param, 'type'))
                if not purity[owner].accepts_input or (vo != 'dtf_serialization::Scalar' and vo not in names.value_impls):
                    purity[owner].issues.add(f'invalid input to {method}')
        info.returns[fn] = names.resolve(scope, field(fn, 'return_type')) == construction.RESULT
        invalid = not info.returns[fn] or _async(fn)
        if not owner and _public(fn) and invalid:
            info.non_decision_exports.add(fn)
        if not owner or not _receiver(fn):
            continue
        # Port methods (HasKey, AnemicModel, etc.) are not business operations.
        if not (interface.endswith('Aggregate') or (not interface and _public(fn) and AGGREGATE in ancestors(owner))):
            continue
        info.business.add(fn)
        if invalid:
            at = field(fn, 'name')
            name = owner.removeprefix('crate::')
            info.diagnostics.append(diagnostic('QG007', f'{name}::{path(at)} must return {construction.RESULT}',
                                               rule=path(at), owner=name, operation=join(name, path(at)), stage='result',
                                               required=construction.RESULT, **position(at)))

    for file, scope, item, owner in surfaces:
        traits = ancestors(owner)
        if owner in purity and item.type == 'impl_item':
            for label, _, reason in _exposure(names, scope, item):
                purity[owner].issues.add(f'{reason}: {label}')
        codes = []
        if AGGREGATE in traits or IMPLEMENTATION.intersection(file.absolute().parent.parts):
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
                result[file].diagnostics.append(diagnostic('QG' + code, f'{name} exposes {reason}: {member}',
                                                           rule=member, owner=name, exposure=reason, **position(at)))


def scan(sources):
    result = {file: TypeInfo() for file in sources}
    items = {file: list(_items(source)) for file, source in sources.items()}
    for modules in _crates(items):
        entries = [(file, join(prefix, module(n)), n) for file, prefix in modules.items() for n in items[file]]
        _inspect(entries, sources, result, modules)
    return result


def single(source):
    file = Path('lib.rt')
    return scan({file: source})[file]
