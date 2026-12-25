"""File-local syntax and simple name resolution; never execute the input."""

from tree_sitter import Language, Parser
import tree_sitter_rust


RUST = Language(tree_sitter_rust.language())
COMMENTS = {'line_comment', 'block_comment'}
SCOPES = {'source_file', 'declaration_list', 'block'}


def field(node, key):
    return node.child_by_field_name(key) if node is not None else None


def text(node):
    return node.text.decode('utf-8') if node is not None else ''


def children(node):
    return [c for c in node.named_children if c.type not in COMMENTS]


def walk(node):
    stack = [node]
    while stack:
        current = stack.pop()
        yield current
        stack.extend(reversed(children(current)))


def parents(node):
    current = node.parent
    while current is not None:
        yield current
        current = current.parent


def position(node):
    return {'line': node.start_point.row + 1, 'column': node.start_point.column + 1}


def bare(node):
    while node is not None:
        if node.type == 'parenthesized_expression':
            node = children(node)[0]
        elif node.type == 'reference_expression':
            node = field(node, 'value')
        elif node.type == 'generic_function':
            node = field(node, 'function')
        else:
            break
    return node


def path(node):
    if node is None:
        return ''
    if node.type in ('identifier', 'type_identifier', 'self', 'super', 'crate'):
        return text(node).removeprefix('r#')
    if node.type in ('scoped_identifier', 'scoped_type_identifier'):
        return join(path(field(node, 'path')), path(field(node, 'name')))
    if node.type in ('generic_type', 'reference_type', 'generic_type_with_turbofish'):
        return path(field(node, 'type'))
    return ''


def join(*parts):
    return '::'.join(p for p in parts if p)


def uses(node, prefix=''):
    if node.type == 'scoped_use_list':
        yield from uses(field(node, 'list'), join(prefix, path(field(node, 'path'))))
    elif node.type == 'use_list':
        for item in children(node):
            yield from uses(item, prefix)
    elif node.type == 'use_wildcard':
        yield '*', join(prefix, *(path(c) for c in children(node)))
    else:
        target = path(field(node, 'path') if node.type == 'use_as_clause' else node)
        full = prefix if target == 'self' else join(prefix, target)
        yield path(field(node, 'alias')) or full.split('::')[-1], full


def mutable(node):
    return node is not None and any(child.type == 'mutable_specifier' for child in children(node))


def external_item(source, node, crate):
    """Explicit external item for test witnesses, without erasing a local crate:: prefix."""
    name = path(node)
    first, sep, tail = name.partition('::')
    for scope in parents(node):
        if scope.type == 'mod_item':
            break
        if scope.type not in SCOPES:
            continue
        if any(c.type in ('function_item', 'struct_item', 'type_item', 'enum_item', 'trait_item', 'mod_item')
               and path(field(c, 'name')) == first for c in children(scope)):
            return ''
        if first in source.imports.get(scope, {}):
            name = source.imports[scope][first] + sep + tail
            break
    if (binding(node) or crate in source.types or name in source.functions or not name.startswith(crate + '::')
            or source.resolve(node) != name):
        return ''
    return name[len(crate) + 2:]


def binding(node):
    """Find a visible simple local binding, never a later declaration or a sibling block."""
    name = path(node)
    if not name or '::' in name:
        return None
    for scope in parents(node):
        if scope.type == 'block':
            for item in reversed(children(scope)):
                if (item.type == 'let_declaration' and item.end_byte <= node.start_byte
                        and path(field(item, 'pattern')) == name):
                    return item
        elif scope.type in ('function_item', 'closure_expression'):
            for param in children(field(scope, 'parameters')):
                if (path(field(param, 'pattern')) == name or path(param) == name
                        or (param.type == 'self_parameter' and name == 'self')):
                    return param
            if scope.type == 'function_item':
                break
    return None


def follow(node):
    """Follow immutable aliases back to their defining expression and optional closure name."""
    name = ''
    node = bare(node)
    while node is not None and node.type == 'identifier':
        item = binding(node)
        if item is None or item.type != 'let_declaration' or mutable(item):
            break
        name = path(node)
        node = bare(field(item, 'value'))
    return node, name


def bounds(node):
    # Descend through the bounds themselves, not Item=... or wrapper type arguments.
    if node.type in ('bounded_type', 'trait_bounds'):
        for item in children(node):
            yield from bounds(item)
    elif node.type in ('abstract_type', 'dynamic_type'):
        yield field(node, 'trait')
    else:
        yield node


def constraints(owner, name):
    generics = field(owner, 'type_parameters')
    if generics:
        for param in children(generics):
            if path(field(param, 'name')) == name and field(param, 'bounds'):
                yield from bounds(field(param, 'bounds'))
    for clause in children(owner):
        if clause.type == 'where_clause':
            for predicate in children(clause):
                if path(field(predicate, 'left')) == name and field(predicate, 'bounds'):
                    yield from bounds(field(predicate, 'bounds'))


def supertraits(trait):
    # Only bounds on Self count. T: Trait (or &Self: Trait) is not a supertrait.
    if field(trait, 'bounds'):
        yield from children(field(trait, 'bounds'))
    for clause in children(trait):
        if clause.type == 'where_clause':
            for predicate in children(clause):
                left = field(predicate, 'left')
                if left and left.type == 'type_identifier' and path(left) == 'Self':
                    yield from children(field(predicate, 'bounds'))


def local(node):
    """Use simple lexical bindings; never look through an intervening pattern binding."""
    node = bare(node)
    if not node or node.type != 'identifier':
        return None
    result = binding(node)
    return result if result and not pattern_binding(node, result) else None


def pattern_binding(node, stop=None):
    """Does a pattern before `stop` hide this name? A match guard is not a pattern."""
    return pattern_declaration(node, stop) is not None


def pattern_declaration(node, stop=None):
    """Return the nearest masking declaration, not just a pattern with a matching spelling."""
    name = path(node)

    def masks(pattern):
        if pattern and pattern.type == 'match_pattern':
            return any(masks(c) for c in children(pattern) if c != field(pattern, 'condition'))
        return pattern and any(n.type in ('identifier', 'shorthand_field_identifier') and text(n).removeprefix('r#') == name
                                for n in walk(pattern))

    for scope in parents(node):
        if scope.type == 'block':
            for item in reversed(children(scope)):
                if item.type != 'let_declaration' or item.end_byte > node.start_byte:
                    continue
                if item == stop:
                    return None
                if masks(field(item, 'pattern')):
                    return item
        elif scope.type == 'for_expression' and node.start_byte >= field(scope, 'body').start_byte:
            if masks(field(scope, 'pattern')):
                return scope
        elif scope.type == 'match_arm' and masks(field(scope, 'pattern')):
            return scope
        elif scope.type in ('if_expression', 'while_expression'):
            body = field(scope, 'consequence') or field(scope, 'body')
            condition = field(scope, 'condition')
            clauses = children(condition) if condition.type == 'let_chain' else [condition]
            if node.start_byte < body.end_byte:
                for clause in reversed(clauses):
                    if (clause.type == 'let_condition' and clause.end_byte <= node.start_byte
                            and masks(field(clause, 'pattern'))):
                        return clause
        elif scope.type == 'closure_expression':
            if stop and stop.parent == field(scope, 'parameters'):
                return None
            for param in children(field(scope, 'parameters')):
                if masks(field(param, 'pattern') or param):
                    return param
        elif scope.type == 'function_item':
            return next((p for p in children(field(scope, 'parameters'))
                         if p != stop and masks(field(p, 'pattern'))), None)
    return None


def module(node):
    return join(*(path(field(p, 'name')) for p in reversed(list(parents(node))) if p.type == 'mod_item'))


def qualified(node):
    owner = next((p for p in parents(node) if p.type == 'impl_item'), None)
    return join(module(node), path(field(owner, 'type')), path(field(node, 'name')))


class Source:
    def __init__(self, data):
        data.decode('utf-8')  # Do not silently recover invalid bytes or parse errors.
        self.tree = Parser(RUST).parse(data)
        root = self.tree.root_node
        if root.has_error:
            at = next((n for n in walk(root) if n.is_error or n.is_missing), root)
            raise ValueError(f'Unsupported syntax at {position(at)}')
        self.imports = {}
        self.globs = {}
        self.functions = {}
        self.types = set()
        self.globals = set()
        self.values = {'dtf_serialization::Scalar'}
        self.calls = []
        impls = []
        for item in walk(root):
            if item.type == 'use_declaration':
                aliases = self.imports.setdefault(item.parent, {})
                for alias, full in uses(field(item, 'argument')):
                    if alias == '*':
                        self.globs.setdefault(item.parent, set()).add(full)
                    else:
                        aliases[alias] = full
            elif item.type == 'function_item':
                self.functions[qualified(item)] = item
            elif item.type in ('enum_item', 'struct_item', 'mod_item', 'trait_item', 'type_item', 'union_item'):
                self.types.add(qualified(item))
            elif item.type == 'static_item':
                self.globals.add(qualified(item))
            elif item.type == 'impl_item':
                impls.append(item)
            elif item.type == 'call_expression':
                self.calls.append(item)
        for item in impls:
            if self.resolve(field(item, 'trait')) == 'dtf_seedworks::ValueObject':
                self.values.add(self.resolve(field(item, 'type')))

    def resolve(self, node):
        name = path(node)
        if not name:
            return ''
        first, _, tail = name.partition('::')
        prefix = module(node)
        for scope in parents(node):
            if scope.type not in SCOPES:
                continue
            imports = self.imports.get(scope, {})
            if first in imports:
                name = join(imports[first], tail)
                break
            if scope in self.globs:
                local = join(prefix, first)
                if local not in self.functions and local not in self.types:
                    if ('dtf_seedworks' in self.globs[scope] and first in
                            ('commit', 'Rules', 'ValueObject', 'Aggregate', 'BoundedContext',
                             'AggregateOperation', 'AggregateResult', 'ResultNotifier', 'EventBusProducer', 'Check',
                             'BusinessOperationSpecification', 'BusinessOperationValidator', 'BusinessOperationAssertion',
                             'SpecificationFailure', 'Outcome')):
                        return join('dtf_seedworks', name)
                    if 'dtf_crosscutting::routing' in self.globs[scope] and first == 'ApiController':
                        return join('dtf_crosscutting::routing', name)
            if scope.parent is not None and scope.parent.type == 'mod_item':
                break  # imports are not inherited by a child module
        if name.startswith('crate::'):
            return name[7:]
        if name.startswith('self::'):
            return join(prefix, name[6:])
        while name.startswith('super::'):
            name, prefix = name[7:], prefix.rpartition('::')[0]
        if name.startswith('Self::'):
            owner = next((p for p in parents(node) if p.type == 'impl_item'), None)
            name = join(path(field(owner, 'type')), name[6:])
        local = join(prefix, name)
        if local in self.functions or local in self.types or local in self.globals:
            return local
        return name
