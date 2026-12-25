"""QG-607 functions compiled and analyzed outside a domain project."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'src'
CASES = {
    'clean/inputs.rt': ('допуск', 'delegate authorize binding query result ack metadata foreign'),
    'violations.rt': ('отказ', 'controller aliased match predicate callback flat staged finish ufcs bound named warning'),
}


def inventory():
    if set(SRC.rglob('*.rt')) != {SRC / name for name in CASES}:
        raise ValueError('Missing or unregistered invariant module')
    build = (SRC.parent / 'BUILD.bazel').read_text(encoding='utf-8')
    result = {}
    for rel, (outcome, names) in CASES.items():
        lines = (SRC / rel).read_text(encoding='utf-8').splitlines()
        rows = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'^\s*pub fn (invariant_\w+)[<(]', line))]
        if ([name for name, _ in rows] != ['invariant_' + key for key in names.split()]
                or build.count(f'root = "src/{rel}"') != 1):
            raise ValueError(f'Unregistered or missing invariant cases: {rel}')
        for name, line in rows:
            if name in result:
                raise ValueError('Duplicate invariant case: ' + name)
            result[name] = (('607',), outcome, f'invariants/src/{rel}#L{line}')
    return result
