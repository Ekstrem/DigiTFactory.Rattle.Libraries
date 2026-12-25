"""QG-608 compile-only clients, one function per admission or warning."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'src'
CASES = {
    'clean/ports.rt': ('допуск', ('interface_single_provider', 'interface_history_port', 'interface_read_port',
                                   'interface_write_ports', 'interface_impl_and_alias', 'interface_platform_bounds')),
    'duplicates.rt': ('предупреждение', ('interface_repeated_provider', 'interface_short_provider',
                                        'interface_aggregate_repository', 'interface_command_repository',
                                        'interface_query_repository', 'interface_model_clone', 'interface_read_clone',
                                        'interface_writer_clone', 'interface_store_clone', 'interface_bus_clone')),
}


def inventory():
    if set(SRC.parent.rglob('*.rt')) != {SRC / module for module in CASES}:
        raise ValueError('Missing or unregistered interface module')
    result = {}
    for module, (kind, names) in CASES.items():
        lines = (SRC / module).read_text(encoding='utf-8').splitlines()
        cases = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'^pub fn (\w+)[<(]', line))]
        if tuple(name for name, _ in cases) != names or result.keys() & set(names) or len(set(names)) != len(names):
            raise ValueError(f'Missing, duplicate or unregistered interface case: {module}')
        for name, line in cases:
            result[name] = (('608',), kind, f'interfaces/src/{module}#L{line}')
    return result
