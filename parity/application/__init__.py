"""Independent inventory: a declared exception is not a successful ordinary command."""

import re
from pathlib import Path


SRC = Path(__file__).parent
GOOD = ('202', '210')
COMMANDS = {
    'direct': GOOD, 'pending': GOOD, 'ufcs': GOOD, 'receive': GOOD, 'full': GOOD,
    'missing': ('210',), 'raw': ('210',), 'unbound': ('210',), 'optional': ('210',),
    'borrow': ('210',), 'wrong_order': ('210',), 'ignored': ('202',), 'admission': ('202',),
    'token': ('202',), 'actor': ('202',), 'version': ('202',), 'mutated': ('202',),
    'unwrap': ('202',), 'mask': ('202',), 'blocked': ('202',), 'extra': ('202', '212'), 'rule': ('202', '203'),
}
QUERIES = {'lookup': ('204', '211'), 'query_port': ('211',), 'query_nested': ('211',), 'query_low': ('211', '204')}
EXCEPTIONS = {'refresh': ('210',), 'queue_exception': ('210',), 'port_exception': ('211', '210')}


def inventory():
    cases = {**COMMANDS, **QUERIES, **EXCEPTIONS}
    lines = (SRC / 'handlers.rt').read_text(encoding='utf-8').splitlines()
    actual = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.search(r'\bfn (\w+)', line))]
    if ({p.name for p in SRC.glob('*.rt')} != {'lib.rt', 'handlers.rt'} or
            (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines() != ['#![dialect(Rust)]', '', 'pub mod handlers;'] or
            [key for key, _ in actual] != ['handler_' + case for case in cases] or
            not all(lines[i - 1].startswith('pub ') for _, i in actual)):
        raise ValueError('Missing or substituted handler clients')
    result = {}
    for key, line in actual:
        name = key.removeprefix('handler_')
        kind = ('допуск' if cases[name] == GOOD or name == 'lookup' else
                'предупреждение' if name == 'refresh' else 'отказ')
        result[key] = (cases[name], kind, f'application/handlers.rt#L{line}')
    return result
