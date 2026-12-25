"""Independent expected outcomes on buildable clients of the one-shot provider."""

import re
from pathlib import Path


SRC = Path(__file__).parent
GOOD = ('101', '102', '105', '109')
ENTRIES = {
    'expected': GOOD, 'latest': GOOD, 'qualified': GOOD,
    'raw_queue': ('101',), 'reset': ('101',), 'early': ('101',), 'substitute_command': ('101',),
    'wrong_id': ('102',), 'blind_latest': ('102',), 'blind_empty': ('102',), 'fresh_token': ('102',),
    'silent': ('105',), 'success_only': ('105',), 'extra_read': ('109',), 'wrapped': ('109',),
}
DELIVERY = {'forwards': ('110',), 'lost': ('110',), 'lost_ack': ('110',), 'waits': ('612',), 'receives': ('612',)}


def inventory():
    if ({p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {'entries.rt', 'delivery.rt', 'lib.rt'} or
            (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines() !=
            ['#![dialect(Rust)]', '', 'pub mod entries;', 'pub mod delivery;']):
        raise ValueError('Missing or unregistered provider client module')
    result = {}
    for file, cases in (('entries.rt', ENTRIES), ('delivery.rt', DELIVERY)):
        lines = (SRC / file).read_text(encoding='utf-8').splitlines()
        actual = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.search(r'\bfn\s+(\w+)\b', line))]
        if ([name for name, _ in actual] != ['provider_' + key for key in cases]
                or not all(re.match(r'^pub (?:async )?fn provider_\w+[<(]', lines[i - 1]) for _, i in actual)):
            raise ValueError('Missing or substituted provider clients: ' + file)
        for key, line in actual:
            name = key.removeprefix('provider_')
            kind = ('допуск' if cases[name] == GOOD or name in ('forwards', 'receives') else
                    'предупреждение' if name in ('lost', 'lost_ack') else 'отказ')
            result[key] = (cases[name], kind, f'providers/{file}#L{line}')
    return result
