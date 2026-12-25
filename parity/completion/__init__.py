"""Compile-only delivery controls. No extra .NET xUnit cases."""

import re
from pathlib import Path


SRC = Path(__file__).parent
CLIENTS = {
    'accepted': {'forward_completion': '110', 'await_delivery': '110', 'forward_sync_reply': '110',
                 'forward_durable': '111', 'propagate_save': '111', 'forward_save': '111', 'sync_shutdown': '612',
                 'forward_joined_save': '111'},
    'lost': {name: '110' for name in ('lost_admission', 'lost_completion', 'lost_load', 'lost_success',
                                     'lost_future', 'lost_async_reply', 'lost_sync_reply')},
    'durable': {'lost_publish': '111', 'lost_save': '111', 'lost_qualified_save': '111', 'lost_detached_save': '111'},
    'blocking': {'blocking_local_queue': '612', 'blocking_shutdown': '612'},
}


def inventory():
    root = (SRC / 'lib.rt').read_text(encoding='utf-8')
    if (set(re.findall(r'^pub mod (\w+);$', root, re.M)) != CLIENTS.keys()
            or {p.stem for p in SRC.glob('*.rt')} != CLIENTS.keys() | {'lib'}):
        raise ValueError('Missing or unregistered completion module')
    result = {}
    for module, group in CLIENTS.items():
        kind = 'допуск' if module == 'accepted' else 'предупреждение' if module == 'lost' else 'отказ'
        lines = (SRC / f'{module}.rt').read_text(encoding='utf-8').splitlines()
        for line, item in enumerate(lines, 1):
            if match := re.match(r'^pub (?:async )?fn (\w+)[(<]', item):
                name = match[1]
                if name in result or name not in group:
                    raise ValueError(f'Unexpected delivery client: {name}')
                result[name] = ((group[name],), kind, f'completion/{module}.rt#L{line}')
        if not group.keys() <= result.keys():
            raise ValueError(f'Missing delivery client in {module}')
    return result
