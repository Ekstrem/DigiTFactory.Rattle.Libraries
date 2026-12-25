"""Compiled composition entries for QG-301 (event) and QG-302 (read)."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'src' / 'lib.rt'
NEGATIVE = 'foreign discard replace conditional wrong_port injected shadow'
CASES = (
    ('event', '301', 'допуск', 'open dispatch full snapshot state once fold fold_write'),
    ('read', '302', 'допуск', 'open get direct retained columns_open columns_direct'),
    ('event', '301', 'отказ', NEGATIVE + ' fold_discard fold_substitute'),
    ('read', '302', 'отказ', NEGATIVE + ' columns_foreign columns_substitute'),
)


def inventory():
    build = (SRC.parent.parent / 'BUILD.bazel').read_text(encoding='utf-8')
    if set(SRC.parent.rglob('*.rt')) != {SRC} or build.count('root = "src/lib.rt"') != 1:
        raise ValueError('Missing or unregistered store module')
    lines = SRC.read_text(encoding='utf-8').splitlines()
    rows = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'^\s*pub fn (store_\w+)[<(]', line))]
    entries = [(f'store_{port}_{key}', gate, outcome) for port, gate, outcome, keys in CASES for key in keys.split()]
    if [name for name, _ in rows] != [name for name, _, _ in entries] or len(rows) != len(dict(rows)):
        raise ValueError('Duplicate, missing or unexpected store client')
    return {name: ((gate,), outcome, f'stores/src/lib.rt#L{line}')
            for (name, gate, outcome), (_, line) in zip(entries, rows)}
