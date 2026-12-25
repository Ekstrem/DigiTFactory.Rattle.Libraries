"""Independent QG-303 declarations and expectations for the compiled package."""

import re
from pathlib import Path


ROOT = Path(__file__).parent / 'Probe.InternalContracts/Cases.rt'
CONTEXT = 'ProbeContext'
GOOD = ('DirectReadModel', 'QualifiedReadModel', 'AliasReadModel', 'FullReadModel', 'Selection')
BAD = ('UnmarkedReadModel', 'CommentReadModel', 'OtherContextReadModel', 'AliasContextReadModel',
       'VersionOnlyReadModel', 'FalseAliasReadModel', 'BorrowedReadModel', 'WrongVersionedReadModel',
       'UnmarkedSelection')
MODELS = GOOD + BAD


def inventory():
    if set(ROOT.parents[1].rglob('*.rt')) != {ROOT}:
        raise ValueError('Missing or unregistered read model module')
    lines = ROOT.read_text(encoding='utf-8').splitlines()
    structs = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'pub struct (\w+)', line))]
    if tuple(name for name, _ in structs) != (CONTEXT, 'RemoteContext', *MODELS) or len(dict(structs)) != len(structs):
        raise ValueError('Missing, duplicate or unregistered read model client')
    return {'read_model_' + name: (('303',), 'допуск' if name in GOOD else 'отказ',
                                   f'read_models/Probe.InternalContracts/Cases.rt#L{line}')
            for name, line in structs[2:]}
