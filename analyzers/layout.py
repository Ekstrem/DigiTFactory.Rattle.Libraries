"""QG-022: inspect the explicit module tree of one src/X.Domain without evaluating BUILD."""

import argparse
import json
import sys
from pathlib import Path

from . import domain_types
from .catalog import diagnostic
from .coverage import _project
from .crosscutting import NAMED
from .structure import _linked, project_name
from .syntax import children, field, join, module, path, position, walk


BRANCHES = {'Abstraction', 'Implementation', 'Specifications', 'abstraction', 'implementation', 'specifications'}
ATTRIBUTES = {'attribute_item', 'inner_attribute_item'}


def _module_scope(parent):
    return parent.type == 'source_file' or (parent.type == 'declaration_list' and parent.parent.type == 'mod_item')


def _declarations(file, source):
    # Do not silently drop a module, follow an arbitrary path or assume a cfg branch is active.
    for node in walk(source.tree.root_node):
        if node.type == 'mod_item':
            if not _module_scope(node.parent):
                raise ValueError(f'{file}:{position(node)["line"]}: unsupported block-local module')
            yield node
        elif node.type in ATTRIBUTES and _module_scope(node.parent):
            attribute, = children(node)
            key = path(children(attribute)[0])
            if key in ('cfg', 'cfg_attr', 'path'):
                raise ValueError(f'{file}:{position(node)["line"]}: unsupported module-scope attribute {key}')
        elif node.type == 'macro_invocation':
            parent = node.parent.parent if node.parent.type == 'expression_statement' else node.parent
            if _module_scope(parent):
                raise ValueError(f'{file}:{position(node)["line"]}: cannot expand item macro')


def _type_file(name, file, source):
    # QG-615's one-file-per-type convention need not add a namespace branch.
    items = children(source.tree.root_node)
    return (file.name == name + '.rt'
            and [path(field(n, 'name')) for n in items if n.type in NAMED] == [name]
            and not any(n.type in ('mod_item', 'function_item', 'foreign_mod_item') for n in items))


def analyze(root: Path):
    root = root.absolute()
    project = project_name(root)
    if not project or project[1] != 'Domain' or root.parent.name != 'src' or _linked(root.parent.lstat()):
        raise ValueError('Expected a local src/X.Domain project')
    sources = dict(_project(root))
    declarations = [(file, node) for file, source in sources.items() for node in _declarations(file, source)]
    index = domain_types.scan(sources)
    # The shared index also supports several unrelated roots and partial input. Neither is
    # sufficient here: every external declaration must have one body in a single crate.
    files = {info.prefix: file for file, info in index.items()}
    if len(files) != len(sources) or 'crate' not in files:
        raise ValueError('Expected one explicit module tree; check for disconnected .rt files')
    entry = files['crate']
    if not any(n.type not in ATTRIBUTES for n in children(sources[entry].tree.root_node)):
        raise ValueError(f'Empty domain root: {entry}')
    modules, diagnostics, seen = [], [], set()
    folder = root.parent.parent.name
    if folder[:3].casefold() == 'bc-' and folder[3:].casefold() != project[0].casefold():
        diagnostics.append(diagnostic('QG022', f'{root.name}: expected {folder[3:]}.Domain under {folder}',
                                      rule='context', path=entry.relative_to(root).as_posix(),
                                      module='crate', line=1, column=1))
    for file, node in declarations:
        at = field(node, 'name')
        name = path(at)
        parent = join(index[file].prefix, module(node))
        full = join(parent, name)
        if full in seen:
            raise ValueError(f'{file}: duplicate module {full}')
        seen.add(full)
        inline = field(node, 'body') is not None
        body = file if inline else files.get(full)
        if body is None:
            raise ValueError(f'{file}: missing .rt source for {full}')

        site = {'path': file.relative_to(root).as_posix(), **position(at), 'module': full}
        if parent != 'crate':
            kind = 'nested'  # Only the first segment determines the prefix. Never cascade warnings.
        elif name in BRANCHES:
            kind = 'branch'
        elif not inline and _type_file(name, body, sources[body]):
            kind = 'type-file'
        else:
            kind = 'unexpected'
            message = (f'{root.name}: unexpected module {full}; use the domain root, Abstraction, '
                       'Implementation or Specifications (also lowercase), or one matching type file')
            diagnostics.append(diagnostic('QG022', message, rule=name, **site))
        modules.append({**site, 'source': body.relative_to(root).as_posix(), 'kind': kind})
    return {'project': root.name, 'root': entry.relative_to(root).as_posix(),
            'modules': modules, 'diagnostics': diagnostics}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, metavar='PATH/src/X.Domain')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for d in report['diagnostics']:
            print(f'{d["path"]}:{d["line"]}:{d["column"]}: {d["severity"]} {d["id"]}: {d["formatted"]} ({d["help"]})')
    else:
        print(f'{report["project"]}: QG022 passed ({len(report["modules"])} explicit modules)')
    return 0  # QG022 is a warning; missing or ambiguous input is not a warning.


if __name__ == '__main__':
    sys.exit(main())
