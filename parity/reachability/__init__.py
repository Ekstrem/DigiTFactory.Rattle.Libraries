"""Independent QG-108 expectations from Host::handle and deferred, not secondary."""

from pathlib import Path
import re


SRC = Path(__file__).parent
ENTRIES = ('reach_api::Host::handle', 'reach_api::deferred')
CASES = {
    'допуск': ('inner::submit', 'inner::decorate', 'shared', 'Bridge::forward', 'Bridge::validate'),
    'предупреждение': ('Detached::forward', 'never_called', 'cycle_left', 'cycle_right', 'test_only',
                       'secondary_only', 'shadowed'),
    'не определено': ('as_callback', 'deferred_call'),
}


def inventory():
    if {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {'api.rt', 'application.rt', 'services.rt'}:
        raise ValueError('Missing or unregistered reachability crate')
    functions = [name for names in CASES.values() for name in names]
    lines = (SRC / 'services.rt').read_text(encoding='utf-8').splitlines()
    actual = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.search(r'\bfn (\w+)\(', line))]
    if [name for name, _ in actual] != [name.rpartition('::')[2] for name in functions]:
        raise ValueError('Missing or unregistered call graph client')
    result = {}
    for symbol, (_, line) in zip(functions, actual, strict=True):
        kind, = [kind for kind, names in CASES.items() if symbol in names]
        result['reach_' + symbol.replace('::', '_').lower()] = (('108',), kind, f'reachability/services.rt#L{line}')
    return result
