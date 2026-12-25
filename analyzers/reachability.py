"""QG-108: look for DomainServices functions with no direct call path from an API entry.

Run after a successful build, with the same fresh streamed_jsonproto dump as
analyzers.dependencies. This is a conservative source graph, not runtime coverage.
Only ordinary functions and inherent methods in three product crates are in scope.
"""

import argparse
import json
import re
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from . import dependencies
from .catalog import diagnostic
from .crosscutting import generated
from .infrastructure import product_items
from .syntax import (Source, bare, binding, children, field, join, module, parents, path,
                     pattern_binding, position, text, uses, walk)


LAYERS = ('Api', 'Application', 'DomainServices')
NOMINAL = ('struct_item', 'enum_item', 'union_item')
NAME = r'[A-Za-z_][A-Za-z_0-9]*'


@dataclass(frozen=True)
class Crate:
    name: str
    layer: str
    root: Path
    deps: frozenset[str]


@dataclass(frozen=True)
class Function:
    file: Path
    scope: str
    owner: str
    node: object
    public: bool


def products(root, lines):
    packages = dependencies._packages(root)
    roots = {}
    crates = dependencies._rules(lines, packages, roots=roots)
    labels = {label: label.partition(':')[2] for label in crates if packages[label.partition(':')[0]] in LAYERS}
    for label, name in labels.items():
        package = label.partition(':')[0]
        if not re.fullmatch(NAME + r'\.rt', roots[label]):
            raise ValueError(f'Expected a direct package-local .rt root for {label}')
        file = root / 'src' / package.rsplit('/', 1)[1] / roots[label]
        yield Crate(name, packages[package], file, frozenset(labels[k] for k in crates[label] if k in labels))


def _modules(crate):
    """Follow mod declarations from the product root, never by walking test targets."""
    pending = [(crate.root, crate.name, crate.root.parent)]
    seen = set()
    while pending:
        file, prefix, directory = pending.pop()
        if file in seen or not file.is_file() or file.is_symlink():
            raise ValueError(f'Missing or repeated product module: {file}')
        seen.add(file)
        source = Source(file.read_bytes())
        if generated(source):
            raise ValueError(f'Generated module outside the call graph profile: {file}')
        items = set(product_items(source.tree.root_node))
        for node in walk(source.tree.root_node):
            if node.type in ('inner_attribute_item', 'attribute_item') and node.parent in items:
                attr = children(node)[0]
                if path(children(attr)[0]) in ('path', 'cfg_attr', 'cfg') and not re.fullmatch(
                        r'cfg\s*\(\s*test\s*\)', text(attr)):
                    raise ValueError(f'Conditional or remapped source outside the call graph profile: {file}')
            if node not in items:
                continue
            if node.type == 'mod_item' and not field(node, 'body'):
                name = join(module(node), path(field(node, 'name')))
                if not all(re.fullmatch(NAME, p) for p in name.split('::')):
                    raise ValueError(f'Unsupported module name: {name}')
                stem = directory.joinpath(*name.split('::'))
                matches = [p for p in (stem.with_suffix('.rt'), stem / 'mod.rt') if p.is_file()]
                if len(matches) != 1:
                    raise ValueError(f'Expected exactly one module for {prefix}::{name}')
                pending.append((matches[0], join(prefix, name), stem))
            if node.type in ('use_declaration', 'mod_item', 'type_item', 'function_item', *NOMINAL):
                yield file, join(prefix, module(node)), node, items
            elif node.type == 'macro_invocation' and not any(p.type == 'function_item' for p in parents(node)):
                raise ValueError(f'Cannot expand module macros: {file}')


class Graph:
    def __init__(self, crates):
        crates = tuple(crates)
        self.crates = {c.name: c for c in crates}
        if (len(self.crates) != len(crates) or sorted(c.layer for c in crates) != sorted(LAYERS)
                or not all(re.fullmatch(NAME, c.name) for c in crates)):
            raise ValueError('Expected one distinct product crate each for Api, Application and DomainServices')
        self.aliases, self.functions, self.active = {}, {}, {}
        self.types, self.modules = set(), set(self.crates)
        self.methods = defaultdict(set)
        pending = []
        for crate in crates:
            for file, scope, node, active in _modules(crate):
                self.active[file] = active
                name = join(scope, path(field(node, 'name')))
                if any(p.type in ('trait_item', 'block') for p in parents(node)):
                    if node.type in ('use_declaration', 'function_item') and any(p.type == 'block' for p in parents(node)):
                        raise ValueError(f'Move block-local functions and imports to module scope: {file}')
                    continue
                if node.type == 'function_item':
                    pending.append((file, scope, node))
                elif node.type in NOMINAL:
                    self.types.add(name)
                elif node.type == 'mod_item':
                    self.modules.add(name)
                elif node.type == 'type_item':
                    if path(field(node, 'type')):
                        self.aliases[name] = path(field(node, 'type'))
                elif node.type == 'use_declaration':
                    for alias, full in uses(field(node, 'argument')):
                        key = join(scope, alias)
                        if alias == '*' or (key in self.aliases and self.aliases[key] != full):
                            raise ValueError(f'Expected unambiguous explicit imports: {file}')
                        if alias != full:
                            self.aliases[key] = full
        for file, scope, node in pending:
            impl = next((p for p in parents(node) if p.type == 'impl_item'), None)
            owner = ''
            if impl:
                if field(impl, 'trait'):
                    raise ValueError(f'Trait dispatch outside the direct call profile: {file}')
                owner = self.resolve(scope, path(field(impl, 'type')))
                if owner not in self.types:
                    raise ValueError(f'Unresolved method owner: {owner}')
            leaf = path(field(node, 'name'))
            name = join(owner or scope, leaf)
            if name in self.functions or name in self.aliases:
                raise ValueError(f'Ambiguous function: {name}')
            if owner:
                self.methods[leaf].add(name)
            public = any(n.type == 'visibility_modifier' and text(n) == 'pub' for n in children(node))
            self.functions[name] = Function(file, scope, owner, node, public)

    def layer(self, name):
        return self.crates[name.partition('::')[0]].layer

    def resolve(self, scope, raw):
        """Resolve explicit imports and re-exports. Crate boundaries require real direct deps."""
        seen = set()
        local = False
        while raw:
            head, _, tail = raw.partition('::')
            crate = scope.partition('::')[0]
            if head in ('self', 'super', 'crate'):
                if head == 'super':
                    scope = scope.rpartition('::')[0]
                    if not scope:
                        return ''
                elif head == 'crate':
                    scope = crate
                local, raw = True, tail
                continue
            key = join(scope, head)
            if key in self.aliases:
                if key in seen:
                    raise ValueError('Cyclic import or type alias: ' + key)
                seen.add(key)
                raw, local = join(self.aliases[key], tail), False
            elif key in self.modules:
                scope, raw, local = key, tail, True
            elif not local and head in self.crates:
                if head != crate and head not in self.crates[crate].deps:
                    raise ValueError(f'Call or import lacks direct Bazel dependency: {crate} -> {head}')
                scope, raw, local = head, tail, True
            else:
                return join(key, tail)
        return scope

    def receiver(self, fn, node):
        node = bare(node)
        if node.type == 'self':
            return fn.owner
        if node.type == 'struct_expression':
            node = field(node, 'name')
        if decl := binding(node):
            if pattern_binding(node, decl):
                return ''
            typ = field(decl, 'type')
            return self.resolve(fn.scope, path(typ)) if typ else ''
        if node.type == 'identifier' and pattern_binding(node):
            return ''
        return self.resolve(fn.scope, path(node)) if path(node) else ''

    def edges(self, fn):
        """Yield (symbol, uncertain): a function value or deferred body is not a direct call."""
        active = self.active[fn.file]
        stack = [(field(fn.node, 'body'), False)]
        while stack:
            node, uncertain = stack.pop()
            if node not in active:
                continue
            if node.type == 'macro_invocation':
                names = {path(n) for n in walk(node) if n.type == 'identifier'}
                for name in names:
                    candidate = self.resolve(fn.scope, name)
                    if candidate in self.functions:
                        yield candidate, True
                for symbol in self.functions:
                    if symbol.rpartition('::')[2] in names:
                        yield symbol, True
                continue
            if node.type == 'closure_expression':
                # Only SeedWorks' two immediate FnOnce calls are transparent. No
                # general closure inference, nested deferred body or alias trust.
                args = node.parent
                target = field(args.parent, 'function') if args.type == 'arguments' else None
                if not (text(target) in ('::dtf_seedworks::handle_command', '::dtf_seedworks::handle_query')
                        and len(children(args)) == 2 and children(args)[1] == node
                        and not any(c.type == 'async' for c in node.children)):
                    uncertain = True
            elif node.type == 'async_block':
                uncertain = True
            if node.type == 'let_declaration':
                # The new binding is not itself a reference to the imported function.
                for part in ('value', 'alternative'):
                    if expr := field(node, part):
                        stack.append((expr, uncertain))
                continue
            if node.type == 'if_expression' and field(node, 'condition').type == 'boolean_literal':
                branch = 'consequence' if text(field(node, 'condition')) == 'true' else 'alternative'
                if body := field(node, branch):
                    stack.append((body, uncertain))
                continue
            if node.type == 'call_expression':
                target = bare(field(node, 'function'))
                stack.append((field(node, 'arguments'), uncertain))
                if target.type == 'field_expression':
                    receiver = field(target, 'value')
                    stack.append((receiver, uncertain))
                    owner = self.receiver(fn, receiver)
                    method = text(field(target, 'field')).removeprefix('r#')
                    if owner in self.types:
                        name = join(owner, method)
                        if name in self.functions:
                            yield name, uncertain
                    else:
                        for possible in self.methods.get(method, ()):
                            yield possible, True
                elif path(target):
                    if binding(target) or (target.type == 'identifier' and pattern_binding(target)):
                        continue
                    raw = path(target)
                    name = (join(fn.owner, raw[6:]) if raw.startswith('Self::') else self.resolve(fn.scope, raw))
                    if name in self.functions:
                        yield name, uncertain
                else:
                    stack.append((target, True))
                continue
            if node.type in ('identifier', 'scoped_identifier'):
                # Taking a function as a value is not proof of invoking it.
                if not binding(node) and not (node.type == 'identifier' and pattern_binding(node)):
                    raw = path(node)
                    name = join(fn.owner, raw[6:]) if raw.startswith('Self::') else self.resolve(fn.scope, raw)
                    if name in self.functions:
                        yield name, True
                continue
            if node.type == 'block':
                for item in children(node):
                    stack.append((item, uncertain))
                    if item.type == 'expression_statement' and any(n.type == 'return_expression' for n in children(item)):
                        break
            else:
                stack.extend((item, uncertain) for item in children(node))

    def report(self, root, entries):
        queue = deque()
        starts = set()
        for entry in entries:
            crate, _, raw = entry.partition('::')
            if crate not in self.crates or self.layer(crate) != 'Api' or not re.fullmatch(rf'{NAME}(?:::{NAME})*', raw):
                raise ValueError('Expected a product Api entry: ' + entry)
            start = self.resolve(crate, raw)
            if (start not in self.functions or self.layer(start) != 'Api' or not self.functions[start].public
                    or start in starts):
                raise ValueError('Missing, duplicate or non-public Api entry: ' + entry)
            starts.add(start)
            queue.append((start, False, [start]))
        targets = sorted(k for k in self.functions if self.layer(k) == 'DomainServices')
        if not starts or not targets:
            raise ValueError('Expected at least one API root and one DomainServices function')
        paths, possible = {}, {}
        while queue:
            name, indirect, chain = queue.popleft()
            if name in paths or (indirect and name in possible):
                continue
            (possible if indirect else paths)[name] = chain
            for callee, deferred in sorted(set(self.edges(self.functions[name]))):
                queue.append((callee, indirect or deferred, [*chain, callee]))
        issues, gaps, witnesses = [], [], {}
        for name in targets:
            if name in paths:
                witnesses[name] = paths[name]
                continue
            fn = self.functions[name]
            site = dict(path=fn.file.relative_to(root).as_posix(), **position(field(fn.node, 'name')))
            if name in possible:
                gaps.append(dict(symbol=name, possible=possible[name], reason='indirect or deferred reference', **site))
            else:
                issues.append(diagnostic('QG108', f'No direct path to {name} from the supplied API entries',
                                         rule='unreached', symbol=name, **site))
        return dict(entries=sorted(starts), paths=witnesses, diagnostics=issues, gaps=gaps)


def analyze(root, lines, entries):
    return Graph(products(root, lines)).report(root, entries)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('query', type=Path)
    parser.add_argument('--entry', required=True, action='append', metavar='journal_api::Api::handle')
    parser.add_argument('--require', action='append', default=[], metavar='journal_services::provider::submit',
                        help='require a direct path to this canonical function as a separate CI assertion')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        with args.query.open(encoding='utf-8') as lines:
            report = analyze(args.root, lines, args.entry)
    except (ValueError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for chain in report['paths'].values():
            print('QG108: ' + ' -> '.join(chain))
        for issue in report['diagnostics']:
            print(f"{issue['path']}:{issue['line']}:{issue['column']}: warning QG108: {issue['formatted']} ({issue['help']})")
        for gap in report['gaps']:
            print(f"{gap['path']}:{gap['line']}:{gap['column']}: incomplete: {gap['symbol']}: {gap['reason']}", file=sys.stderr)
    missing = set(args.require) - report['paths'].keys()
    if missing:
        print('Missing required path: ' + ', '.join(sorted(missing)), file=sys.stderr)
    return 2 if report['gaps'] or missing else 0


if __name__ == '__main__':
    sys.exit(main())
