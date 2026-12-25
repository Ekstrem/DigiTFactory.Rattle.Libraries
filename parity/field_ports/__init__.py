"""Field receivers of the publication and storage ports, independent of QG-104."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'lib.rt'
CASES = {
    'field_checked': (('111', '112'), 'допуск'), 'field_forward_write': (('111',), 'допуск'),
    'field_force': (('112',), 'отказ'), 'field_force_alias': (('112',), 'отказ'),
    'field_drop_publish': (('111',), 'отказ'), 'field_drop_write': (('111',), 'отказ'),
    'field_drop_write_alias': (('111',), 'отказ'), 'field_drop_and_force': (('111', '112'), 'отказ'),
}


def inventory():
    lines = SRC.read_text(encoding='utf-8').splitlines()
    actual = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.search(r'\bfn (\w+)\(', line))]
    if [name for name, _ in actual] != list(CASES):
        raise ValueError('Missing or unregistered field port case')
    return {key: (*CASES[key], f'field_ports/lib.rt#L{line}') for key, line in actual}
