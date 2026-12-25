"""QG-607: flag domain decisions anywhere outside one explicitly named Domain project.

Recognizes the SeedWorks validation API and a limited command rejection idiom.
Does not prove business intent, inspect macros, or infer arbitrary data flow.
"""

import argparse
import json
import sys
from pathlib import Path

from .catalog import diagnostic
from .handler_logic import CHECK, LIB, MODEL, SPECS, _Types, _leaf
from .service_tree import identifier, sources
from .syntax import bare, binding, children, field, parents, path, position, text


def _command_field(types, node, inputs, depth=0):
    """Follow direct field reads and short immutable aliases, not arbitrary business calls."""
    if node is None or depth >= 32:
        return False
    node = types.value(node)
    if node is None:
        return False
    if node.type == 'field_expression':
        receiver = types.value(field(node, 'value'))
        return binding(receiver) in inputs or _command_field(types, receiver, inputs, depth + 1)
    if node.type == 'call_expression':
        fn = bare(field(node, 'function'))
        if text(field(fn, 'field')) in ('len', 'trim', 'is_empty', 'is_none', 'is_some', 'contains', 'starts_with', 'ends_with'):
            return _command_field(types, field(fn, 'value'), inputs, depth + 1)
    if node.type in ('binary_expression', 'unary_expression', 'type_cast_expression', 'let_condition', 'let_chain'):
        return any(_command_field(types, n, inputs, depth + 1) for n in children(node))
    return False


def _rejection(node):
    """Only a direct Err/false outcome, not the mere presence of a branch."""
    node = bare(node)
    if node is None:
        return False
    if node.type == 'block':
        items = children(node)
        return bool(items) and _rejection(items[-1])
    if node.type in ('else_clause', 'expression_statement', 'return_expression'):
        parts = children(node)
        return len(parts) == 1 and _rejection(parts[0])
    if node.type == 'boolean_literal':
        return text(node) == 'false'
    if node.type == 'call_expression':
        fn = bare(field(node, 'function'))
        return path(fn) in ('Err', 'Result::Err', 'std::result::Result::Err') and not binding(fn)
    return False


def _guard(node, types, inputs):
    if node.type == 'if_expression':
        condition = field(node, 'condition')
        branches = [field(node, 'consequence'), field(node, 'alternative')]
    elif node.type == 'match_expression':
        condition = field(node, 'value')
        branches = [field(arm, 'value') for arm in children(field(node, 'body'))]
    else:
        return False
    return _command_field(types, condition, inputs) and any(_rejection(branch) for branch in branches)


def _inspect(source, nodes, commands, seen):
    types = _Types(source)
    inputs = set()
    local_commands = {types.nominal(field(n, 'type')) for n in nodes if n.type == 'impl_item'
                      and types.nominal(field(n, 'trait')) == LIB + 'CommandRequest'} - {''}
    for item in nodes:
        if item.type != 'parameter':
            continue
        owner = types.nominal(field(item, 'type'))
        if owner and not owner.startswith(LIB) and (owner in local_commands or _leaf(owner) in commands
                                                     or _leaf(owner).endswith('Command')):
            inputs.add(item)
            seen.add(_leaf(owner))
    for node in nodes:
        if node.type == 'impl_item':
            trait = field(node, 'trait')
            if types.nominal(trait) in SPECS:
                yield trait, 'specification-impl', _leaf(types.nominal(trait))
        elif node.type == 'function_item':
            params = children(field(node, 'parameters'))
            if (types.nominal(field(node, 'return_type')) == CHECK and len(params) == 2
                    and all(types.nominal(field(p, 'type')) == MODEL for p in params)):
                yield field(node, 'name'), 'predicate-definition', 'Model, Model -> Check'
        elif node.type == 'call_expression':
            owner, method = types.target(node)
            reason = types.logic(node, owner, method)
            if not reason and (_leaf(owner).endswith(('Validator', 'Assertion', 'Specification'))
                               and method in ('validate', 'is_satisfied_by', 'assert_state')):
                reason = _leaf(owner) + '::' + method
            if reason:
                fn = bare(field(node, 'function'))
                yield field(fn, 'field') or field(fn, 'name') or fn, 'domain-decision', reason
        elif inputs and _guard(node, types, inputs):
            yield node, 'command-guard', 'direct rejection based on command data'


def analyze(root, context=None, commands=()):
    root = Path(root)
    domain = identifier(context) + '.Domain' if context is not None else None
    expected = {identifier(command) for command in commands}
    seen = set()
    report = dict(root=root.as_posix(), domain=domain, files=[], excluded={}, diagnostics=[])
    for relative, source, nodes in sources(root, report, domain=domain):
        for at, rule, detail in _inspect(source, nodes, expected, seen):
            fn = next((path(field(p, 'name')) for p in parents(at) if p.type == 'function_item'), '')
            report['diagnostics'].append(diagnostic('QG607', f'Keep invariants in the domain aggregate: {detail}',
                rule=rule, detail=detail, function=fn, path=relative, **position(at)))
    if not expected <= seen:
        raise ValueError(f'No command parameter found for: {sorted(expected - seen)}')
    report['commands'] = sorted(seen)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('root', type=Path, metavar='DIR')
    parser.add_argument('--context', help='Exclude exactly DIR/<context>.Domain (must exist)')
    parser.add_argument('--command', action='append', default=[], help='Additional command type name, repeatable')
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root, args.context, args.command)
    except (OSError, ValueError) as exc:
        print(f'{args.root}: {exc}', file=sys.stderr)
        return 2
    issues = report['diagnostics']
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for issue in issues:
            print(f"{issue['path']}:{issue['line']}:{issue['column']}: error QG607: {issue['rule']}: {issue['formatted']}")
        print(f"QG607: {len(report['files'])} files, {len(issues)} errors, {len(report['excluded'])} files excluded")
    return int(bool(issues))


if __name__ == '__main__':
    sys.exit(main())
