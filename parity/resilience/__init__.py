"""Compile-only client controls, not additional .NET test cases."""

import re
from pathlib import Path


SRC = Path(__file__).parent / 'src'
CLIENTS = {
    'lib.rt': {'res_direct_send': ('609',), 'res_qualified_send': ('609',)},
    'warnings.rt': {'res_empty_pipeline': ('611',), 'res_retry_off': ('611',), 'res_backoff_loop': ('613',)},
    'accepted.rt': {
        'res_factory_once': ('609', '611'), 'res_factory_with_clock': ('609', '611'),
        'res_deadline': ('611',), 'res_policy_retry': ('611', '613'), 'res_cooperative_wait': ('613',),
    },
    'blocked.rt': {'res_raw_pg': ('610',), 'res_pg_pointer': ('610',), 'res_wait_in_async': ('612',),
                   'res_wait_qualified': ('612',), 'res_wait_after_submit': ('612',)},
    'hosted.rt': {'res_socket': ('610',), 'res_receive': ('612',), 'res_on_sync_worker': ('612',)},
    'missing_health.rt': {'res_no_health': ('614',)},
    'missing_probe.rt': {'res_no_probe': ('614',)},
    'missing_map.rt': {'res_no_map': ('614',)},
    'healthy.rt': {'res_health': ('614',)},
}


def inventory():
    if {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != set(CLIENTS):
        raise ValueError('Missing or unregistered resilience source')
    root = (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines()
    result = {}
    for path, group in CLIENTS.items():
        if path != 'lib.rt' and f'pub mod {Path(path).stem};' not in root:
            raise ValueError(f'Client module {path} not included by lib.rt')
        lines = (SRC / path).read_text(encoding='utf-8').splitlines()
        for line, item in enumerate(lines, 1):
            match = re.match(r'^pub (?:async )?fn (\w+)[(<]', item)
            if not match:
                continue
            name = match[1]
            if name in result or name not in group:
                raise ValueError(f'Duplicate or unregistered resilience client: {name}')
            kind = 'допуск' if path in ('accepted.rt', 'hosted.rt', 'healthy.rt') else 'отказ'
            result[name] = (group[name], kind, f'resilience/src/{path}#L{line}')
        if not group.keys() <= result.keys():
            raise ValueError(f'Missing resilience client in {path}')
    return result
