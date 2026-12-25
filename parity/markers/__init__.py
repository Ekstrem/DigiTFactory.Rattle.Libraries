"""Compile-only domain marker controls, not additional .NET test cases."""

import re
from pathlib import Path


SRC = Path(__file__).parent
CLIENTS = {
    'accepted': {
        'LedgerAnemicModel': '010', 'AliasAnemicModel': '010', 'PostedAnemicModel': '010',
        'ConstrainedAnemicModel': '010', 'BatchAnemicModel': '010',
        'LedgerRoot': '013', 'AliasRoot': '013', 'PostedRoot': '013', 'ConstrainedRoot': '013',
        'LedgerValue': '014', 'EntryValueObject': '014',
        'TypedAnemicModel': '010', 'TypedAggregateAnemicModel': '010', 'TypedRoot': '013', 'InheritedRoot': '013',
    },
    'controls': {
        'SnapshotAnemicModel': '010', 'AnemicModelEditor': '010',
        'SnapshotRoot': '013', 'RootCatalog': '013',
        'DraftValueObject': '014', 'ValueObjectDraft': '014', 'SplitValue': '014', 'SplitValueObject': '014',
    },
    'foreign': {'ForeignAnemicModel': '010', 'ForeignRoot': '013', 'ForeignValue': '014'},
    'missing': {
        'MissingAnemicModel': '010', 'DelegatedAnemicModel': '010',
        'MissingRoot': '013', 'DelegatedRoot': '013', 'ValueOnlyRoot': '013',
        'MissingValue': '014', 'MissingValueObject': '014',
        'ContextValueOnlyRoot': '013', 'DelegatedContextAnemicModel': '010',
    },
}


def inventory():
    root = (SRC / 'lib.rt').read_text(encoding='utf-8')
    if (sorted(re.findall(r'^pub mod (\w+);$', root, re.M)) != sorted(CLIENTS)
            or set(SRC.rglob('*.rt')) != {SRC / f'{name}.rt' for name in CLIENTS.keys() | {'lib'}}):
        raise ValueError('Missing or unregistered marker module')
    result = {}
    for module, group in CLIENTS.items():
        kind = 'допуск' if module in ('accepted', 'controls') else 'отказ'
        lines = (SRC / f'{module}.rt').read_text(encoding='utf-8').splitlines()
        missing = set(group)
        for line, item in enumerate(lines, 1):
            if match := re.match(r'^pub (?:trait|struct|enum) (\w+)', item):
                name = match[1]
                if name in result or name not in group:
                    raise ValueError(f'Duplicate or unregistered marker client: {name}')
                missing.remove(name)
                result[name] = ((group[name],), kind, f'markers/{module}.rt#L{line}')
        if missing:
            raise ValueError(f'Missing marker clients in {module}: {sorted(missing)}')
    return result
