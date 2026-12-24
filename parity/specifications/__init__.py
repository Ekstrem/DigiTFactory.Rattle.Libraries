"""Independent inventory for QG analyzer clients. No parser dependency for parity/check.py."""

import re
from pathlib import Path


CLIENT = Path(__file__).parent / 'src/lib.rt'
NO_COMMAND = ['WithoutCommandValidation']
NO_STATE = ['WithoutStateAssertions']
NO_RULES = NO_COMMAND + NO_STATE + ['WithoutValidation']

# Gate, expected command predicates, state predicates, explicit skips. None: no operation.
CASES = {
    'pure_assertion': ('024', [], ['active'], NO_COMMAND),
    'input_validator': ('024', ['check'], [], NO_STATE),
    'input_assertion': ('024', [], ['check'], NO_COMMAND),
    'configured_validator': ('024', ['check'], [], NO_STATE),
    'store_assertion': ('024', [], ['check'], NO_COMMAND),
    'file_assertion': ('024', [], ['reads_file'], NO_COMMAND),
    'duplicate_commands': ('025', ['first', 'first'], [], NO_STATE),
    'duplicate_state': ('025', [], ['second', 'second'], NO_COMMAND),
    'distinct': ('025', ['first', 'second'], ['second', 'first'], []),
    'dual': ('025', ['first'], ['first'], []),
    'skip_each': ('025', [], [], NO_RULES),
    'skip_command': ('025', [], ['first'], NO_COMMAND),
    'skip_state': ('025', ['first'], [], NO_STATE),
    'skip_all': ('025', [], [], NO_RULES),
    'potentially_unused': ('025', None, None, None),
}

# Each negative case names its exact diagnostic site (last occurrence on the marked line).
REJECT = {
    'input_assertion': ('state input', '|_:', 'state', 'check', 'state captures candidate'),
    'configured_validator': ('primitive input', '|_:', 'command', 'check', 'input limit has no verified ValueObject type'),
    'store_assertion': ('injected storage', '|_:', 'state', 'check',
                        'infrastructure dtf_seedworks::ReadRepository; state captures db'),
    'file_assertion': ('filesystem', 'reads_file', 'state', 'reads_file', 'infrastructure std::fs'),
    'duplicate_commands': ('command duplicate', '&first', 'command', 'first',
                           'repeated command predicate first; Operation = duplicate_commands; '
                           'CommandSpecs = [first, first]; StateSpecs = []; Skipped = [WithoutStateAssertions]'),
    'duplicate_state': ('state duplicate', '&second', 'state', 'second',
                        'repeated state predicate second; Operation = duplicate_state; '
                        'CommandSpecs = []; StateSpecs = [second, second]; Skipped = [WithoutCommandValidation]'),
}


def location(name):
    marker, token, *_ = REJECT[name]
    lines = CLIENT.read_text(encoding='utf-8').splitlines()
    [(line, source)] = [(n, s) for n, s in enumerate(lines, 1) if s.endswith('// ' + marker)]
    return line, source.rindex(token) + 1


def inventory():
    text = CLIENT.read_text(encoding='utf-8')
    functions = list(re.finditer(r'^pub fn (\w+)\(', text, re.M))
    if len(functions) != len(CASES) or {m[1] for m in functions} != set(CASES):
        raise ValueError('Missing or unregistered analyzer client')
    result = {}
    for m in functions:
        name = m[1]
        line = location(name)[0] if name in REJECT else text.count('\n', 0, m.start()) + 1
        result[name] = ((CASES[name][0],), 'отказ' if name in REJECT else 'допуск',
                        f'specifications/src/lib.rt#L{line}')
    return result
