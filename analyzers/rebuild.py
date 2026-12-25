"""Check a compiled Full ES replay adapter: one versioned snapshot row per stream.

The selected free function accepts the source, cancellation and view factory.
Only direct imports, a tuple projector and a single atomic write are supported.
Check incremental == rebuild and physical session lifetimes separately on PostgreSQL.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import projections
from .catalog import diagnostic
from .composition import CT, _arguments, _linear, _tokens
from .syntax import Source, children, field, mutable, path, position, text
from .writeback import READ, _row


ROLE = 'dtf_postgres::rebuild::EventProjector'
FULL = 'dtf_postgres::event::FullEventStore'
CALL = 'dtf_postgres::rebuild::rebuild_full'


def _arguments_of(ty):
    args = field(ty, 'type_arguments')
    return children(args) if args else []


def _binding(mod, fn, projector):
    params = children(field(fn, 'parameters'))
    body = children(field(fn, 'body'))
    if (len(params) != 3 or len(body) != 1 or field(fn, 'type_parameters') or
            any(p.type != 'parameter' or field(p, 'pattern').type != 'identifier' for p in params)):
        return 'QG307'
    names = [text(field(p, 'pattern')) for p in params]
    source, ct, factory = [field(p, 'type') for p in params]
    args = _arguments(body[0])
    if (len(set(names)) != 3 or projector in names or path(field(body[0], 'function')) in names
            or source.type != 'reference_type' or not mutable(source) or mod.resolve(source) != FULL
            or ct.type != 'reference_type' or mutable(ct) or mod.resolve(ct) != CT
            or mod.resolve(field(body[0], 'function')) != CALL or len(args) != 3
            or [_tokens(a) for a in args[:2]] != names[:2]):
        return 'QG307'
    ctor = field(factory, 'trait')
    outputs = _arguments_of(field(ctor, 'return_type'))
    if (factory.type != 'abstract_type' or not _tokens(factory).startswith('implFnMut()->Result<')
            or [mod.resolve(ty) for ty in outputs] != [READ, 'dtf_postgres::Error']
            or args[2].type != 'closure_expression' or _tokens(args[2]) != f'||{names[2]}().map({projector})'):
        return 'QG313'
    if [mod.resolve(arg) for arg in _arguments_of(field(source, 'type'))] != ['dtf_serialization::Serializer']:
        return 'QG308'
    return None


def analyze(data, entry, projector, value):
    source = Source(data)
    root = source.tree.root_node
    roots = {'dtf_postgres', 'dtf_seedworks', 'dtf_serialization', 'Result', 'FnMut'}
    mod = projections.Module(source, roots)
    functions = [f for f in children(root) if f.type == 'function_item']
    names = [path(field(f, 'name')) for f in functions]
    if (not re.fullmatch(projections.TYPE, value) or not re.fullmatch(projections.NAME, projector)
            or not re.fullmatch(projections.NAME, entry) or entry not in names or projector not in mod.types
            or len(set(names)) != len(names) or set(names) & (mod.names.keys() | mod.types.keys() | roots)):
        raise ValueError('Expected an unambiguous entry, local projector and qualified value type')
    fn = functions[names.index(entry)]
    issues = {}

    def reject(code, where):
        messages = {'QG307': 'Return rebuild_full with the original source, token and matching EventProjector',
                    'QG308': 'Use the JSON serializer and project the cumulative after values for the entry ID',
                    'QG312': 'Use the recorded entry.command.version for the snapshot row',
                    'QG313': 'Open a new read store per entry and return its atomic upsert with the same cancellation'}
        issues.setdefault(code, diagnostic(code, messages[code], **position(where)))

    failure = _binding(mod, fn, projector)
    if failure:
        reject(failure, field(fn, 'name'))
    owner = mod.types[projector]
    fields = field(owner, 'body')
    types = fields.children_by_field_name('type') if fields else []
    if not fields or fields.type != 'ordered_field_declaration_list' or len(types) != 1 or mod.resolve(types[0]) != READ:
        reject('QG313', field(owner, 'name'))
    impls = mod.impls[projector]
    role = field(impls[0], 'trait') if len(impls) == 1 else None
    methods = children(field(impls[0], 'body')) if role else []
    if (not role or mod.resolve(role) != ROLE or [mod.resolve(a) for a in _arguments_of(role)] != [value]
            or len(methods) != 1 or methods[0].type != 'function_item'
            or path(field(methods[0], 'name')) != 'project_from_entry'):
        reject('QG307', field(owner, 'name'))
    else:
        method = methods[0]
        site = field(method, 'name')
        params = children(field(method, 'parameters'))
        names = [text(field(p, 'pattern')) for p in params[1:]]
        refs = [field(p, 'type') for p in params[1:]]
        parts = _linear(method, names, [False])
        if (len(params) != 5 or _tokens(params[0]) != '&mutself' or not parts or not all(names)
                or any(p.type != 'parameter' or field(p, 'pattern').type != 'identifier' or mutable(p) for p in params[1:])
                or any(not r or r.type != 'reference_type' or mutable(r) for r in refs)
                or any([mod.resolve(arg) for arg in _arguments_of(field(r, 'type'))] != [value] for r in refs[1:3])
                or [mod.resolve(r) for r in refs] != ['dtf_postgres::event::Entry', 'dtf_seedworks::Model',
                                                      'dtf_seedworks::Model', CT]):
            reject('QG307', site)
        else:
            (row,), (init,), tail = parts
            event, _, after, ct = names
            cols = _row(mod, init)
            if _tokens(cols.get('version')) != event + '.command.version':
                reject('QG312', cols.get('version', site))
            if _tokens(cols.get('id')) != event + '.id' or _tokens(cols.get('data')) != after + '.values().clone()':
                reject('QG308', site)
            if _tokens(tail) != f'self.0.upsert_if_newer({row},{ct})':
                reject('QG313', tail)
    return [issues[k] for k in sorted(issues)]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('module', type=Path)
    for flag in ('entry', 'projector', 'value'):
        parser.add_argument('--' + flag, required=True)
    parser.add_argument('--deny-warnings', action='store_true')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        if args.module.suffix != '.rt' or args.module.is_symlink() or not args.module.is_file():
            raise ValueError('Expected a local .rt module')
        hits = analyze(args.module.read_bytes(), args.entry, args.projector, args.value)
    except (OSError, ValueError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps({'entry': args.entry, 'diagnostics': hits}, ensure_ascii=False))
    else:
        for h in hits:
            print(f"{args.module}:{h['line']}:{h['column']}: {h['severity']} {h['id']}: {h['formatted']}")
        print(f'QG307/308/312/313: {args.entry} -> {args.projector}, {len(hits)} diagnostics')
    return int(any(h['severity'] == 'error' or args.deny_warnings for h in hits))


if __name__ == '__main__':
    sys.exit(main())
