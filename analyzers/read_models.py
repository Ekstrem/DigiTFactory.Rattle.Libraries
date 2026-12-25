"""QG-303: check an explicit read-model inventory against one compiled InternalContracts root.

Use the DTO profile's flat, unconditional module tree, not a search across packages.
The manifest selects even unsuffixed models. As in the .NET rule, an unmarked
*ReadModel without a version can be a nested value rather than a top-level view.
The compiler checks method bodies and supertraits; this is not an idempotency check.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import dto
from .catalog import diagnostic
from .syntax import COMMENTS, children, field, join, path, position, text, walk


MARKER = 'dtf_seedworks::ReadModel'
VERSIONED = 'dtf_seedworks::VersionedReadModel'
BOUND = 'dtf_seedworks::BoundedContext'


def _nominal(mod, node):
    # syntax.path deliberately unwraps references, generics and some associated
    # paths. None is evidence for an *exact* nominal identity here.
    if not node or node.type not in ('type_identifier', 'scoped_type_identifier'):
        return ''
    if any(n.type not in ('type_identifier', 'scoped_type_identifier', 'identifier', 'scoped_identifier',
                          'crate', 'super', 'self') for n in walk(node)):
        return ''
    raw = path(node)
    if text(node).startswith('::') and not raw.startswith('dtf_seedworks::'):
        return ''
    if raw.startswith('self::dtf_seedworks::'):
        return ''
    return mod.resolve(node)


def _implementation(mod, impl, expected):
    trait = field(impl, 'trait')
    if not trait:
        return False
    # A negative impl, a where clause, or an impl on &Model is not the witness.
    tokens = [c.type for c in impl.children if c.type not in COMMENTS]
    if tokens != ['impl', trait.type, 'for', 'type_identifier', 'declaration_list']:
        return False
    head = field(trait, 'type') if trait.type == 'generic_type' else trait
    return _nominal(mod, head) == expected


def _bounded(entry, impl, *, require_public=True):
    mod, decl = entry
    if (require_public and not dto._public(decl)) or not _implementation(mod, impl, BOUND):
        return False
    body = children(field(impl, 'body'))
    if field(field(impl, 'trait'), 'type_arguments') or len(body) != 1 or body[0].type != 'function_item':
        return False
    fn = body[0]
    return (path(field(fn, 'name')) == 'description' and not children(field(fn, 'parameters'))
            and not field(fn, 'type_parameters') and _nominal(mod, field(fn, 'return_type')) == 'dtf_seedworks::Context')


def _marker(mod, impl, expected, context):
    if not _implementation(mod, impl, expected) or children(field(impl, 'body')):
        return False
    args = field(field(impl, 'trait'), 'type_arguments')
    return bool(args and len(children(args)) == 1 and _nominal(mod, children(args)[0]) == context)


def _check_module(mod):
    # DTO resolution canonicalises leading :: and self::. Do not confuse an
    # absolute external context or a crate-local seedworks alias with the real one.
    for node in mod.items:
        for part in walk(node):
            if part != node and part.type in ('impl_item', 'mod_item', 'struct_item', 'trait_item', 'use_declaration'):
                raise ValueError('Declare contracts and imports at module scope')
            if (node.type == 'use_declaration' and part.type in ('scoped_identifier', 'scoped_use_list')
                    and not field(part, 'path') and path(part) != 'dtf_seedworks'):
                raise ValueError('Only ::dtf_seedworks can be an absolute import')
    if any(full.split('::')[:2] == ['self', 'dtf_seedworks'] for full in mod.names.values()):
        raise ValueError('Cannot import a local dtf_seedworks')


def _versioned(name, node):
    body = field(node, 'body')
    return (name.endswith('ReadModel') and body is not None and body.type == 'field_declaration_list'
            and any(text(field(item, 'name')).removeprefix('r#') in ('version', 'Version') for item in children(body)))


def analyze(root, context, models):
    if root.parent.is_symlink() or not re.fullmatch(dto.NAME + r'\.InternalContracts', root.parent.name):
        raise ValueError('Run against the product root in Context.InternalContracts')
    if (not models or isinstance(models, str)
            or any(not isinstance(name, str) or not re.fullmatch(dto.NAME, name) for name in (context, *models))
            or len(set(models)) != len(models) or context in models):
        raise ValueError('Declare one context and distinct read model names')
    types, traits = dto._index(root)
    missing = {context, *models} - types.keys()
    if missing:
        raise ValueError('Missing declarations: ' + ', '.join(sorted(missing)))
    for mod in {entry[0] for entry in types.values()}:
        _check_module(mod)
    for name, (_, node) in types.items():
        if name not in models and ({MARKER, VERSIONED} & traits[name].keys() or _versioned(name, node)):
            raise ValueError('Unlisted read model: ' + name)

    bound = _bounded(types[context], traits[context].get(BOUND))
    target = join(types[context][0].prefix, context)
    issues = []
    for name in models:
        mod, node = types[name]
        impls = traits[name]
        if not bound:
            message = f'{name} requires a public context {context} implementing {BOUND}'
        elif not dto._public(node) or not _marker(mod, impls.get(MARKER), MARKER, target):
            message = f'Expected public {name} implementing {MARKER}<{context}>'
        elif VERSIONED in impls and not _marker(mod, impls[VERSIONED], VERSIONED, target):
            message = f'{name} must use the same context in {VERSIONED}<{context}>'
        else:
            continue
        issues.append(diagnostic('QG303', message, contract=name, path=mod.file.name, **position(field(node, 'name'))))
    return {'context': context, 'models': list(models), 'diagnostics': issues}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('root', type=Path)
    parser.add_argument('--context', required=True, action='append')
    parser.add_argument('--model', required=True, action='append')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if len(args.context) != 1:
            raise ValueError('Declare exactly one context')
        report = analyze(args.root, args.context[0], args.model)
    except (ValueError, OSError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        for d in report['diagnostics']:
            print(f"{d['path']}:{d['line']}:{d['column']}: {d['severity']} {d['id']}: {d['formatted']} ({d['help']})")
        if not report['diagnostics']:
            print(f"Read models OK: {len(args.model)} in {report['context']}")
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
