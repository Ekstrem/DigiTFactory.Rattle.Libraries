"""Independent QG-209 expectations for the compile-only API methods."""

import re
from pathlib import Path


SRC = Path(__file__).parent / 'lib.rt'
CASES = {
    'допуск': ('direct', 'routed', 'qualified', 'aliased'),
    'отказ': ('from_body', 'literal', 'wrong_claim', 'body_token', 'fallback', 'other_port',
              'unchecked', 'untrimmed', 'shadow', 'pattern', 'mutable', 'decoy'),
}


def inventory():
    if set(SRC.parent.rglob('*.rt')) != {SRC}:
        raise ValueError('Missing or unregistered actor module')
    actual = [(m[1], i) for i, line in enumerate(SRC.read_text(encoding='utf-8').splitlines(), 1)
              if (m := re.match(r'^    pub fn (\w+)\(', line))]
    expected = [(name, policy) for policy, names in CASES.items() for name in names]
    if [name for name, _ in actual] != [name for name, _ in expected] or len(dict(actual)) != len(actual):
        raise ValueError('Missing, duplicate or unregistered actor method')
    return {'actor_' + name: (('209',), policy, f'actors/lib.rt#L{line}')
            for (name, policy), (_, line) in zip(expected, actual, strict=True)}
