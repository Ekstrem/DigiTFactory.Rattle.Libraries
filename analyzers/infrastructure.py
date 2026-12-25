"""QG-106: service code consumes the platform ports, it does not supply them.

Inspect one service source, not library implementations. Local aliases and inline
modules are visible; there is no BUILD, cross-file, macro or general cfg expansion.
"""

from .catalog import diagnostic
from .crosscutting import NAMED
from .syntax import SCOPES, children, field, join, parents, path, position, text, uses


ORIGINAL = {'IRepository', 'IReadRepository', 'IQueryRepository', 'ICommandRepository', 'IEventBus',
            'IAnemicModelRepository', 'ICommandDbContext', 'IBusAdapter', 'INotifier', 'IReadModelStore'}
# Whole-model CRUD is neither command history nor a materialized view. Keep the
# exact platform names distinct from the legacy naming heuristics in QG-608.
CRUD_ROLES = {'CommandRepository': 'crud-command', 'QueryRepository': 'crud-query',
              'UnitOfWork': 'unit-of-work', 'SqlProgrammability': 'sql-programmability', 'Transaction': 'transaction'}
PORTS = {'ModelRepository', 'ReadRepository', 'QueryableReadRepository', 'ReadModelStore',
         'EventWriter', 'EventBusProducer', *CRUD_ROLES}
SEED_PORTS = {'dtf_seedworks::' + name for name in PORTS}
RESERVED = ORIGINAL | PORTS


def _test_cfg(attribute):
    parts = children(attribute)
    if len(parts) != 2 or text(parts[0]) != 'cfg' or parts[1].type != 'token_tree':
        return False
    return [text(t) for t in children(parts[1])] == ['test']


def product_items(root):
    """Omit entire test subtrees, including aliases that might hide product imports."""
    stack = [root]
    while stack:
        node = stack.pop()
        yield node
        if node.type not in SCOPES:
            stack.extend(reversed(children(node)))
            continue
        items = []
        test = cfg = False
        for item in children(node):
            if item.type == 'inner_attribute_item':
                if _test_cfg(children(item)[0]):
                    items.clear()
                    break
            elif item.type == 'attribute_item':
                attr = children(item)[0]
                parts = children(attr)
                test |= len(parts) == 1 and parts[0].type == 'identifier' and path(parts[0]) == 'test'
                cfg |= _test_cfg(attr)
            else:
                if not cfg and not (test and item.type == 'function_item'):
                    items.append(item)
                test = cfg = False
        stack.extend(reversed(items))


def _scope(node):
    return next((p for p in parents(node) if p.type in SCOPES), None)


def _resolve(scope, raw, names, stars):
    """Only a path rooted in the external crate is a library trait, not crate::dtf_seedworks."""
    relative = False
    seen = set()
    while scope and raw:
        if raw.startswith('::'):
            return raw[2:]
        head, _, tail = raw.partition('::')
        if head in ('crate', 'self', 'super'):
            while scope and scope.type == 'block':
                scope = _scope(scope)
            if head == 'crate':
                while scope and scope.parent:
                    scope = _scope(scope)
            elif head == 'super' and scope:
                scope = _scope(scope)
            raw, relative = tail, True
            continue
        key = scope, head
        if key in names:
            target = names[key]
            if isinstance(target, str):  # use (including re-exports) or extern crate alias
                if key in seen:
                    return ''
                seen.add(key)
                raw, relative = join(target, tail), False
            elif target.type == 'mod_item':
                scope, raw, relative = field(target, 'body'), tail, True
            else:
                return ''  # local nominal type or type alias hides a glob
        elif raw in PORTS and any(_resolve(scope, root, names, {}) == 'dtf_seedworks'
                                  for root in stars.get(scope, ())):
            return join('dtf_seedworks', raw)
        elif scope.type == 'block':
            scope = _scope(scope)
        else:
            return '' if relative else raw
    return ''


def diagnostics(source, filename):
    if any(part.endswith(('.Domain.Tests', '.IntegrationTests')) for part in filename.parts[:-1]):
        return
    names, stars, checks = {}, {}, []
    # Imports and types have scope-wide visibility, even after the impl.
    for item in product_items(source.tree.root_node):
        if item.type in NAMED or item.type in ('mod_item', 'type_item'):
            at = field(item, 'name')
            name = path(at)
            names[item.parent, name] = item
            if item.type in NAMED and name in RESERVED:
                checks.append((at, name))
        elif item.type == 'use_declaration':
            arg = field(item, 'argument')
            absolute = '::' if text(arg).startswith('::') else ''
            for alias, full in uses(arg):
                if alias == '*':
                    stars.setdefault(item.parent, []).append(absolute + full)
                elif alias != full or absolute:
                    names[item.parent, alias] = absolute + full
        elif item.type == 'extern_crate_declaration':
            crate = path(field(item, 'name'))
            names[item.parent, path(field(item, 'alias')) or crate] = '::' + crate
        elif item.type == 'impl_item' and (trait := field(item, 'trait')):
            checks.append((trait, None))
    for at, name in checks:
        if name:
            yield diagnostic('QG106', f'Use the platform infrastructure instead of declaring {name}',
                             rule=name, kind='declaration', **position(at))
        else:
            raw = ('::' if text(at).startswith('::') else '') + path(at)
            full = _resolve(_scope(at), raw, names, stars)
            owner, _, port = full.rpartition('::')
            if owner == 'dtf_seedworks' and port in PORTS:
                trait = field(at, 'type') or at
                yield diagnostic('QG106', f'Use a platform implementation of {full}', rule=port,
                                 kind='implementation', **position(field(trait, 'name') or trait))
