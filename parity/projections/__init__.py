"""Compiled projection clients, independently declared outcomes for QG-304."""

import re
from pathlib import Path

ROOT = Path(__file__).parent / 'cases.rt'
GOOD = ('LocalEventHandler', 'LocalEventConsumer', 'Amounts')
BAD = ('EmptyEventConsumer', 'CommentEventHandler', 'MarkerEventHandler', 'WrongEventHandler',
       'AmbiguousEventHandler', 'AliasEventHandler', 'SplitEventHandler', 'WrongError', 'WrongValue')


def inventory():
    rows = [(m[1], i) for i, line in enumerate(ROOT.read_text(encoding='utf-8').splitlines(), 1)
            if (m := re.match(r'^pub struct (\w+);$', line))]
    if (tuple(name for name, _ in rows) != ('Local', 'Other', *GOOD, *BAD)
            or set(ROOT.parent.rglob('*.rt')) != {ROOT} or len(dict(rows)) != len(rows)):
        raise ValueError('Missing or unregistered projection client')
    return {'projection_' + name: (('304',), 'допуск' if name in GOOD else 'отказ', f'projections/cases.rt#L{line}')
            for name, line in rows[2:]}
