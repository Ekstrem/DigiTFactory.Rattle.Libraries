"""QG-203/213 for one explicitly selected application handler, not all source files.

Require a known port for SeedWorks methods. The *Validator and model-family
suffixes are naming conventions, not semantic type tests. No macro expansion,
cross-file inference, general control flow or rules about every occurrence of if.
"""

from . import domain_types
from .catalog import diagnostic
from .construction import FLAT, REGISTRATIONS, SKIPS
from .infrastructure import product_items
from .resilience import FileTypes
from .syntax import (SCOPES, Source, bare, binding, children, field, local, parents, path,
                     pattern_binding, pattern_declaration, position, text)


LIB = 'dtf_seedworks::'
MODEL, RESULT, CHECK, RULES = (LIB + name for name in ('Model', 'AggregateResult', 'Check', 'Rules'))
OPERATION = LIB + 'AggregateOperation'
REPORTS = {LIB + 'ValidationReport', LIB + 'OutcomeReport'}
LEGACY = domain_types.LEGACY + '::'
VALIDATE = LEGACY + 'validate_command'
NAMED, MODEL_OPERATION = LEGACY + 'NamedOperation', LEGACY + 'ModelOperation'
AGGREGATE, OPERATIONS = LEGACY + 'NamedAggregate', LEGACY + 'Operations'
SPECIFICATION = LEGACY + 'Specification'
VARIANTS = {SPECIFICATION + '::Command', SPECIFICATION + '::State'}
STAGES = {OPERATION, LIB + 'CommandChecks', LIB + 'StateStart', LIB + 'StateChecks'}
STEPS = {*REGISTRATIONS, *SKIPS, 'finish'}
SPECS = {LIB + 'BusinessOperation' + kind for kind in ('Specification', 'Validator', 'Assertion')}
# Other marker globs are resolved by Traits, including module aliases and local shadows.
EXPORTS = {_name.rpartition('::')[2] for _name in {MODEL, RESULT, CHECK, RULES, FLAT, LIB + 'load', *STAGES}}
FAMILY = ('Root', 'State', 'AnemicModel')
BUILDERS = ('RootBuilder', 'StateBuilder', 'ModelBuilder', 'AggregateBuilder')
SETTERS = {'with_root', 'with_state', 'WithRoot', 'WithState'}
FACTORIES = {'new', 'create', 'create_instance', 'restore', 'Create', 'CreateInstance'}
MODEL_METHODS = {'empty', 'new', 'from_key', 'candidate', 'with'}
INPUT_NAMES = {'request', 'input', 'command', 'cmd', 'dto', 'payload', 'body'}


def _leaf(name):
    return name.rpartition('::')[2]


def _some_value(node):
    """Only a simple Some(op) in let-else, if-let or match; no inference from the name op."""
    decl = pattern_declaration(node, binding(node))
    if not decl or decl.type not in ('let_declaration', 'let_condition', 'match_arm'):
        return None
    pattern = field(decl, 'pattern')
    if decl.type == 'match_arm':
        pattern = children(pattern)[0]
        decl = decl.parent.parent
    if (pattern.type == 'tuple_struct_pattern' and path(field(pattern, 'type')) in ('Some', 'Option::Some')
            and len(children(pattern)) == 2 and path(children(pattern)[1]) == path(node)):
        return field(decl, 'value')


class _Types(FileTypes):
    def __init__(self, source, project=None):
        self.project = project
        nodes = list(product_items(source.tree.root_node))
        self.traits = domain_types.Traits.local(nodes)
        self.models = self.traits.matching(domain_types.MODEL, domain_types.ROOT) | {MODEL}
        business = self.traits.matching(domain_types.SPECIFICATION) | {SPECIFICATION}
        self.ports = {'failure': business,
                      'is_satisfied_by': business | self.traits.matching(domain_types.RESULT_SPECIFICATION),
                      'validate_model': self.traits.matching(domain_types.MODEL_VALIDATOR)}
        self.specs = set().union(*self.ports.values())
        self.operations = self.traits.matching(NAMED) | {MODEL_OPERATION}
        self.registries = self.traits.matching(LEGACY + 'BoundedContextScope') | {LEGACY + 'Scope', AGGREGATE}
        self.known = self.models | self.specs | REPORTS | self.operations | self.registries | {
            OPERATIONS, VALIDATE, *VARIANTS}
        self.preferred = self.models
        super().__init__(source)
        self.builders, self.inherent = set(), set()
        for item in nodes:
            if item.type != 'impl_item' or field(item, 'trait'):
                continue
            owner = self.nominal(field(item, 'type'))
            if not owner:
                continue
            for fn in children(field(item, 'body')):
                if fn.type == 'function_item':
                    name = path(field(fn, 'name'))
                    self.inherent.add((owner, name))
                    if name in ('build', 'Build') and self.model(self.nominal(field(fn, 'return_type'))):
                        self.builders.add(owner)

    def model(self, name):
        return name in self.models or _leaf(name).endswith(FAMILY)

    def bound(self, items, seen):
        names = {self.nominal(item, seen) for item in items}
        return min(names & self.preferred or names & self.specs or names & self.models, default='')

    def nominal(self, node, seen=(), *, owned=False):
        resolved = super().nominal(node, seen, owned=owned)
        name = path(node)
        if not name or node.type not in ('identifier', 'type_identifier', 'generic_type', 'scoped_type_identifier',
                                         'scoped_identifier', 'generic_type_with_turbofish'):
            return resolved
        if self.project:
            # Domain scans can also resolve explicit re-exports in the supplied mod tree.
            full = self.project.names.expression(node, self.project.prefix)
            if full.startswith(LEGACY) and full in self.known:
                return full
        if marked := self.traits.file_marker(node, resolved, self.known):
            return marked
        head = name.partition('::')[0]
        if resolved.startswith(LIB) and head in ('crate', 'self', 'super') and self.source.resolve(node) == resolved:
            return ''
        for scope in parents(node):
            if scope.type not in SCOPES:
                continue
            imported = self.source.imports.get(scope, {}).get(head)
            if imported:
                if (resolved.startswith(LIB) and imported.startswith(('crate::', 'self::', 'super::'))
                        and self.source.resolve(node) == resolved):
                    return ''
                break
            if (resolved == name and name in EXPORTS and name not in self.source.types
                    and name not in self.source.functions and 'dtf_seedworks' in self.source.globs.get(scope, ())
                    and 'dtf_seedworks' not in self.source.types):
                return LIB + name
            if scope.parent and scope.parent.type == 'mod_item':
                break
        return resolved

    def target(self, call, depth=0):
        """Return the real owner where visible and the method, or ('', free function)."""
        fn = self.value(field(call, 'function'))
        if fn is None or binding(fn) or (fn.type == 'identifier' and pattern_binding(fn)):
            return '', ''
        if fn.type not in ('field_expression', 'scoped_identifier'):
            return '', self.nominal(fn)
        method = text(field(fn, 'field') or field(fn, 'name')).removeprefix('r#')
        # A generic can implement several ports as well as a context model. Choose
        # the bound for this call, restoring the outer choice after nested calls.
        previous, self.preferred = self.preferred, self.ports.get(method, self.models)
        if method == 'handle':
            self.preferred = self.operations
        elif method == 'operations':
            self.preferred = self.registries
        try:
            if fn.type == 'field_expression':
                return self.receiver_type(field(fn, 'value'), depth + 1), method
            return self.nominal(field(fn, 'path')), method
        finally:
            self.preferred = previous

    def lookup(self, node, depth):
        # get() alone, or passing the Option through a success-preserving adapter,
        # is not execution. Only infer the receiver of a subsequent handle call.
        for _ in range(8):
            node = self.value(node)
            if not node or node.type != 'call_expression':
                return False
            fn = self.value(field(node, 'function'))
            method = text(field(fn, 'field') or field(fn, 'name')).removeprefix('r#')
            if method == 'get':
                return self.target(node, depth)[0] in (AGGREGATE, OPERATIONS)
            if method not in ('copied', 'as_ref', 'ok_or', 'ok_or_else'):
                return False
            node = field(fn, 'value')
        return False

    def receiver_type(self, node, depth=0):
        node = bare(node)
        if node is None or depth >= 32:
            return ''
        inner = self.unwrapped(node)
        if self.preferred is self.operations:
            if self.lookup(_some_value(node) if node.type == 'identifier' else inner, depth):
                return NAMED
        if inner and inner.type == 'call_expression':
            fun = self.value(field(inner, 'function'))
            if fun and not binding(fun) and self.nominal(fun) == LIB + 'load':
                return MODEL
        if node.type == 'call_expression':
            owner, method = self.target(node, depth)
            if self.nominal(self.value(field(node, 'function'))) in VARIANTS:
                return SPECIFICATION
            if owner in self.registries and method == 'operations' and (owner, method) not in self.inherent:
                return OPERATIONS
            if ((owner == MODEL and method in MODEL_METHODS | {'clone'})
                    or (owner == RESULT and method in ('before', 'candidate'))):
                return MODEL
            if owner in STAGES:
                if method in REGISTRATIONS:
                    return LIB + ('CommandChecks' if REGISTRATIONS[method] == 'command' else 'StateChecks')
                if method == 'without_command_validation':
                    return LIB + 'StateStart'
                if method in ('finish', 'without_validation', 'without_state_assertions'):
                    return RESULT
                if method == 'commit':
                    return OPERATION
            if owner == RULES and method in ('skip', 'one', 'and'):
                return RULES
            if owner and (method in FACTORIES or method in SETTERS):
                return owner
        return super().receiver_type(node, depth)

    def predicate(self, target):
        """Free or injected function with the two-model SeedWorks predicate signature."""
        decl = local(target)
        fn = field(decl, 'type') if decl else self.source.functions.get(self.source.resolve(target))
        while fn and fn.type == 'reference_type':
            fn = field(fn, 'type')
        if fn and fn.type in ('dynamic_type', 'abstract_type'):
            fn = field(fn, 'trait')
        if not fn or self.nominal(field(fn, 'return_type')) != CHECK or not field(fn, 'parameters'):
            return False
        params = children(field(fn, 'parameters'))
        return len(params) == 2 and all(self.nominal(field(p, 'type') if p.type == 'parameter' else p) == MODEL
                                        for p in params)

    def legacy(self, target, owner, method):
        if method == 'handle' and owner in self.operations and (owner, method) not in self.inherent:
            return _leaf(owner) + '::handle'
        if (method and target.type in ('identifier', 'scoped_identifier') and self.nominal(target) == VALIDATE
                and (target.type != 'identifier' or self.free_function(target))):
            return 'legacy::validate_command'
        return ''

    def logic(self, call, owner, method):
        target = self.value(field(call, 'function'))
        if target is None:
            return ''
        if reason := self.legacy(target, owner, method):
            return reason
        if method == FLAT or (method == 'commit' and self.nominal(target) == FLAT):
            return 'commit'
        if owner == OPERATION and method == 'commit':
            return 'AggregateOperation::commit'
        if owner in REPORTS and method == 'evaluate' and target.type == 'scoped_identifier':
            return _leaf(owner) + '::evaluate'
        if owner in self.ports.get(method, ()) and (owner, method) not in self.inherent:
            return _leaf(owner) + '::' + method
        if ((owner in STAGES and method in STEPS) or (owner == RULES and method in ('one', 'and'))
                or (owner == CHECK and method in ('Block', 'Warn'))):
            return _leaf(owner) + '::' + method
        if target.type in ('identifier', 'scoped_identifier') and self.predicate(target):
            return 'predicate'
        return ''

    def construction(self, call, owner, method):
        if owner == MODEL and method in MODEL_METHODS:
            return 'Model::' + method
        if self.model(owner) and method in FACTORIES:
            return _leaf(owner) + '::' + method
        if method in SETTERS | {'build', 'Build'} and (
                owner in self.builders or self.model(owner) or _leaf(owner).endswith(BUILDERS)
                or (method in SETTERS and _leaf(owner).endswith('Builder'))):
            return _leaf(owner) + '::' + method
        # A tuple constructor, as opposed to a function whose name happens to end in Root.
        target = self.value(field(call, 'function'))
        if (target and target.type in ('identifier', 'scoped_identifier') and not binding(target)
                and self.source.resolve(target) not in self.source.functions):
            name = self.nominal(target)
            # This enum variant registers a rule; it does not construct a *State model.
            if name not in VARIANTS and self.model(name) and _leaf(name)[:1].isupper():
                return _leaf(name)
        return ''


def legacy_decisions(source, project):
    """Share the handler's positive call evidence with the Domain result gates."""
    types = _Types(source, project)
    for node in product_items(source.tree.root_node):
        if node.type == 'call_expression':
            target = types.value(field(node, 'function'))
            if target and (reason := types.legacy(target, *types.target(node))):
                yield node, reason


def _input_field(types, fn, node, depth=0):
    """Follow direct DTO field tests, not arguments passed to commands or query filters."""
    if node is None or depth >= 32:
        return False
    node = types.value(node)
    if node is None:
        return False
    if node.type == 'field_expression':
        receiver = types.value(field(node, 'value'))
        param = local(receiver)
        if param and param.parent == field(fn, 'parameters'):
            owner = types.nominal(field(param, 'type'))
            if (owner.startswith(('dtf_seedworks::', 'dtf_eventbus::', 'std::'))
                    or _leaf(owner).endswith(('Response', 'Result', 'Receipt', 'Error', 'Row'))):
                return False
            return (path(field(param, 'pattern')) in INPUT_NAMES or owner.partition('::')[0].endswith('_contracts')
                    or _leaf(owner).endswith(('Record', 'Request', 'Command', 'Dto', 'Input')))
        return _input_field(types, fn, receiver, depth + 1)
    if node.type == 'call_expression':
        fun = bare(field(node, 'function'))
        if fun.type != 'field_expression' or text(field(fun, 'field')) not in (
                'is_empty', 'is_none', 'is_some', 'len', 'trim', 'contains', 'starts_with', 'ends_with'):
            return False
        return _input_field(types, fn, field(fun, 'value'), depth + 1)
    if node.type in ('let_condition', 'let_chain', 'unary_expression', 'binary_expression', 'type_cast_expression'):
        return any(_input_field(types, fn, child, depth + 1) for child in children(node))
    return False


def _query_filter(node):
    for scope in parents(node):
        if scope.type != 'closure_expression':
            continue
        enclosing = scope.parent.parent
        if enclosing and enclosing.type == 'call_expression':
            target = bare(field(enclosing, 'function'))
            if text(field(target, 'field')) in ('filter', 'filter_map'):
                return True
    return False


def diagnostics(source: Source, fn):
    """QG203 once per selected function; QG213 at each construction, as in Roslyn."""
    types = _Types(source)
    handler = path(field(fn, 'name'))
    reasons, sites = set(), []
    for node in product_items(fn):
        if node == fn or any(p != fn and p.type in ('function_item', 'macro_invocation', 'use_declaration', 'impl_item')
                             for p in parents(node)):
            continue
        if node.type in ('identifier', 'type_identifier', 'field_identifier'):
            if text(node).endswith('Validator') or _leaf(types.nominal(node)).endswith('Validator'):
                reasons.add('Validator')
        elif node.type in ('if_expression', 'match_expression', 'match_pattern', 'while_expression'):
            condition = field(node, 'value' if node.type == 'match_expression' else 'condition')
            if _input_field(types, fn, condition) and not _query_filter(node):
                reasons.add('input-branch')
        elif node.type == 'call_expression':
            owner, method = types.target(node)
            if reason := types.logic(node, owner, method):
                reasons.add(reason)
            if rule := types.construction(node, owner, method):
                target = bare(field(node, 'function'))
                sites.append((field(target, 'field') or field(target, 'name') or target, rule))
        elif node.type == 'struct_expression':
            at = field(node, 'name')
            owner = types.nominal(at)
            if types.model(owner):
                sites.append((at, _leaf(owner)))
    if reasons:
        yield diagnostic('QG203', f'{handler}: move validation and transitions into the aggregate: '
                         + ', '.join(sorted(reasons)), handler=handler, rule='handler-logic',
                         reasons=sorted(reasons), **position(field(fn, 'name')))
    for node, rule in sorted(sites, key=lambda row: row[0].start_byte):
        yield diagnostic('QG213', f'{handler}: build the new state in a business operation, not the handler ({rule})',
                         handler=handler, rule=rule, **position(node))
