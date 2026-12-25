"""Independent QG104 outcomes for buildable, module-isolated adapter clients."""

import re
from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'accepted': ('field', 'argument', 'field_alias', 'generic', 'qualified', 'separate_handler', 'memory',
                 'legacy', 'trait_method', 'foreign_save'),
    'rejected': ('empty', 'unused', 'foreign_publish', 'nested', 'closure', 'substituted', 'conditional',
                 'fresh_bus', 'duplicate', 'only_save', 'save_and_publish', 'private_save', 'qualified_save',
                 'extra_entry', 'alias_save'),
}


def inventory():
    if ({p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {'accepted.rt', 'rejected.rt', 'lib.rt'} or
            (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines() !=
            ['#![dialect(Rust)]', '', 'pub mod accepted;', 'pub mod rejected;']):
        raise ValueError('Missing or unregistered adapter client module')
    result = {}
    for file, cases in CASES.items():
        lines = (SRC / (file + '.rt')).read_text(encoding='utf-8').splitlines()
        modules, declarations = [], []
        for line, row in enumerate(lines, 1):
            if match := re.match(r'^pub mod (\w+) \{$', row):
                modules.append(match[1])
            if re.search(r'\bstruct\s+BusAdapter\b', row):
                if not modules or not row.startswith('    pub struct BusAdapter'):
                    raise ValueError('Unregistered adapter declaration')
                declarations.append(modules[-1])
                key = 'adapter_' + modules[-1]
                if key in result:
                    raise ValueError('Duplicate adapter client: ' + key)
                kind = 'допуск' if file == 'accepted' else 'отказ'
                result[key] = (('104',), kind, f'adapters/{file}.rt#L{line}')
        if modules != list(cases) or declarations != modules:
            raise ValueError('Missing or substituted adapter client: ' + file)
    return result
