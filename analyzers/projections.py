"""QG-304: require both projection roles on each declared local handler.

Run on one compiled, flat module. The manifest supplies the bounded context and
the exact value and error types of the bus. No macro expansion or body analysis.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

from .catalog import diagnostic
from .crosscutting import generated
from .dto import NAME
from .read_models import BOUND, _bounded, _implementation, _marker, _nominal
from .syntax import Source, children, field, join, mutable, path, position, text, uses, walk


HANDLER = 'dtf_seedworks::DomainEventHandler'
OBSERVER = 'dtf_seedworks::EventObserver'
EVENT = 'dtf_seedworks::DomainEvent'
TYPE = rf'{NAME}(?:::{NAME})*'


class Module:
    def __init__(self, source, roots):
        root = source.tree.root_node
        if generated(source) or source.globs:
            raise ValueError('Expected explicit imports in a hand-written projection module')
        self.names, self.types, self.impls = {}, {}, defaultdict(list)
        for item in walk(root):
            if item.type in ('attribute_item', 'inner_attribute_item') and text(item) != '#![dialect(Rust)]':
                raise ValueError('Conditional or generated projection roles are not supported')
            # An associated type (e.g. ReadCodec::Value) is not a module alias.
            if (item.type == 'type_item' and item.parent.type == 'declaration_list'
                    and item.parent.parent.type == 'impl_item' and field(item.parent.parent, 'trait')):
                continue
            if item.type in ('mod_item', 'macro_definition', 'extern_crate_declaration', 'trait_item', 'type_item'):
                raise ValueError('Use one flat projection module with direct implementations')
            if item.type in ('struct_item', 'impl_item', 'use_declaration') and item.parent != root:
                raise ValueError('Declare handlers and imports only at module scope')
        for item in children(root):
            if item.type == 'use_declaration':
                for alias, full in uses(field(item, 'argument')):
                    if alias in self.names or alias in roots:
                        raise ValueError('Shadowed import: ' + alias)
                    self.names[alias] = full
            elif item.type == 'struct_item':
                name = path(field(item, 'name'))
                if name in self.types or name in roots or field(item, 'type_parameters'):
                    raise ValueError('Expected a unique concrete projection type: ' + name)
                self.types[name] = item
            elif item.type == 'impl_item':
                self.impls[path(field(item, 'type'))].append(item)
            elif item.type not in ('function_item', 'inner_attribute_item'):
                raise ValueError('Unsupported projection declaration: ' + item.type)
        if self.types.keys() & self.names.keys() or self.impls.keys() - self.types.keys():
            raise ValueError('Cannot resolve local projection types')
        for full in self.names.values():
            if full.partition('::')[0] in self.names:
                raise ValueError('Use direct imports rather than alias chains')

    def resolve(self, node):
        raw = path(node)
        head, _, tail = raw.partition('::')
        return raw if text(node).startswith('::') else join(self.names.get(head, head), tail)

    def roles(self, name, role):
        return [i for i in self.impls[name] if _implementation(self, i, role)]


def _observer(mod, impl, value, error):
    args = field(field(impl, 'trait'), 'type_arguments')
    methods = children(field(impl, 'body'))
    if (not args or [_nominal(mod, a) for a in children(args)] != [value, error] or len(methods) != 1
            or methods[0].type != 'function_item' or path(field(methods[0], 'name')) != 'on_next'):
        return False
    params = children(field(methods[0], 'parameters'))
    if len(params) != 2 or not re.fullmatch(r'&\s*mut\s+self', text(params[0])):
        return False
    ref = field(params[1], 'type')
    event = field(ref, 'type')
    payload = field(event, 'type_arguments')
    return bool(ref and ref.type == 'reference_type' and not mutable(ref) and payload
                and _nominal(mod, field(event, 'type')) == EVENT
                and [_nominal(mod, a) for a in children(payload)] == [value])


def analyze(data, context, value, error, handlers):
    if (not handlers or isinstance(handlers, str) or len(set(handlers)) != len(handlers) or context in handlers
            or not all(re.fullmatch(NAME, n) for n in (context, *handlers))
            or not all(re.fullmatch(TYPE, t) for t in (value, error))):
        raise ValueError('Declare distinct handlers, one local context and nominal bus types')
    mod = Module(Source(data), {'dtf_seedworks', *(t.partition('::')[0] for t in (value, error) if '::' in t)})
    missing = {context, *handlers} - mod.types.keys()
    if missing:
        raise ValueError('Missing declarations: ' + ', '.join(sorted(missing)))
    for name in mod.types.keys() - set(handlers):
        if name.endswith(('EventHandler', 'EventConsumer')) or mod.roles(name, HANDLER) or mod.roles(name, OBSERVER):
            raise ValueError('Unlisted handler: ' + name)
    bound = mod.roles(context, BOUND)
    valid = len(bound) == 1 and _bounded((mod, mod.types[context]), bound[0], require_public=False)
    diagnostics = []
    for name in handlers:
        markers, observers = mod.roles(name, HANDLER), mod.roles(name, OBSERVER)
        if not valid:
            message = f'Expected local {context}: {BOUND}'
        elif len(markers) != 1 or not _marker(mod, markers[0], HANDLER, context):
            message = f'Expected {name}: {HANDLER}<{context}>'
        elif len(observers) != 1 or not _observer(mod, observers[0], value, error):
            message = f'Expected {name}: {OBSERVER}<{value}, {error}> with on_next(&mut self, &DomainEvent<{value}>)'
        else:
            continue
        diagnostics.append(diagnostic('QG304', message, handler=name, **position(field(mod.types[name], 'name'))))
    return diagnostics


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('module', type=Path)
    for name in ('context', 'value', 'error', 'handler'):
        parser.add_argument('--' + name, action='append', required=True)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if (args.module.is_symlink() or args.module.suffix != '.rt' or not args.module.is_file()
                or any(len(a) != 1 for a in (args.context, args.value, args.error))):
            raise ValueError('Expected a local .rt file and one context/value/error triple')
        hits = analyze(args.module.read_bytes(), args.context[0], args.value[0], args.error[0], args.handler)
    except (ValueError, OSError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({'handlers': args.handler, 'diagnostics': hits}, ensure_ascii=False))
    elif not hits:
        print(f'Projection roles OK: {len(args.handler)} in {args.context[0]}')
    for item in ([] if args.json else hits):
        print(f"{args.module}:{item['line']}:{item['column']}: error QG304: {item['formatted']} ({item['help']})")
    return int(bool(hits))


if __name__ == '__main__':
    sys.exit(main())
