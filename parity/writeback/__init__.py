"""One projector per control, including cases with two independent diagnostics."""

import re
from pathlib import Path


SRC = Path(__file__).parent / 'src/lib.rt'
CASES = [
    (('305', '306'), 'допуск', 'delegate alias where direct reversed'),
    (('305',), 'отказ', 'strict inverted predecessor sentinel gap stale_row'),
    (('306',), 'отказ', 'read_key write_key cancellation double'),
    (('305', '306'), 'отказ', 'blind no_read discarded lookalike dead'),
]


def inventory():
    expected = {'writeback_' + n: (g, k) for g, k, names in CASES for n in names.split()}
    functions = [(m[1], i) for i, line in enumerate(SRC.read_text(encoding='utf-8').splitlines(), 1)
                 if (m := re.match(r'^pub fn (\w+)[<(]', line))]
    build = (SRC.parents[1] / 'BUILD.bazel').read_text(encoding='utf-8')
    if ([key for key, _ in functions] != list(expected) or build.count('root = "src/lib.rt"') != 1
            or 'name = "writeback_clients"' not in build):
        raise ValueError('Missing or unregistered writeback clients')
    return {k: (*expected[k], f'writeback/src/lib.rt#L{line}') for k, line in functions}
