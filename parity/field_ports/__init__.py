"""Field receivers of the publication and storage ports, including a direct registry adapter."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'lib.rt'
CASES = {
    'field_checked': (('111', '112'), 'допуск'), 'field_forward_write': (('111',), 'допуск'),
    'field_force': (('112',), 'отказ'), 'field_force_alias': (('112',), 'отказ'),
    'field_drop_publish': (('111',), 'отказ'), 'field_drop_write': (('111',), 'отказ'),
    'field_drop_write_alias': (('111',), 'отказ'), 'field_drop_and_force': (('111', '112'), 'отказ'),
    'field_registry_adapter': (('104', '111'), 'допуск'), 'field_registry_checked': (('111', '112'), 'допуск'),
    'field_registry_lost_future': (('111',), 'отказ'), 'field_registry_lost_required': (('111',), 'отказ'),
    'field_registry_lost_result': (('111',), 'отказ'), 'field_registry_force': (('112',), 'отказ'),
    'field_registry_force_async': (('112',), 'отказ'), 'field_registry_drop_and_force': (('111', '112'), 'отказ'),
}


def inventory():
    lines = SRC.read_text(encoding='utf-8').splitlines()
    actual = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.search(r'\bfn (\w+)\(', line))
              and line.strip() != 'fn description() -> Context { Scalar::context() }']
    if [name for name, _ in actual] != list(CASES):
        raise ValueError('Missing or unregistered field port case')
    return {key: (*CASES[key], f'field_ports/lib.rt#L{line}') for key, line in actual}
