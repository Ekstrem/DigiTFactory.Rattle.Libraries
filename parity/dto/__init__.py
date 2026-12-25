"""Independent product manifest and expected diagnostic per contract client."""

import re
from pathlib import Path


ROOT = Path(__file__).parent / 'Probe.InternalContracts/Cases.rt'
GOOD = ('201', '206', '209')
COMMANDS = {
    'Flat': GOOD, 'Qualified': GOOD,
    'MissingRequest': ('201',), 'NoRole': ('201',), 'OtherRole': ('201',), 'BothRoles': ('201',), 'WrongReply': ('201',),
    'AsValue': ('206',), 'Embedded': ('206',), 'OptionalEmbedded': ('206',), 'Collection': ('206',), 'Tuple': ('206',),
    'FromClient': ('209',), 'FromSubject': ('209',), 'FromOwner': ('209',),
}
QUERIES = {'Direct': 'Pair', 'Swapped': 'Reverse', 'Extra': 'Padded', 'Missing': 'Short', 'Nullable': 'Maybe',
           'Computed': 'Offset', 'OtherView': 'Limits', 'ActorInQuery': 'Pair'}
COLUMNS = ('Selection=low:i32,high:i32', 'Unmarked=low:i32,high:i32')
EVENTS = ('ChangedEvent', 'OpaqueEvent')
ARGS = (['%s=Ack' % name for name in COMMANDS],
        [name + '=' + reply + (':Unmarked' if name == 'OtherView' else ':Selection') for name, reply in QUERIES.items()],
        COLUMNS, EVENTS)


def inventory():
    lines = ROOT.read_text(encoding='utf-8').splitlines()
    structs = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'pub struct (\w+)', line))]
    expected = {'ContextId', 'Ack', *COMMANDS, *QUERIES, *QUERIES.values(), 'Selection', 'Unmarked', *EVENTS}
    if len(structs) != len(expected) or {n for n, _ in structs} != expected:
        raise ValueError('Missing or substituted DTO clients')
    cases = {**COMMANDS, 'ChangedEvent': ('501',), 'OpaqueEvent': ('501',), 'Unmarked': ('501',),
             'Direct': (*GOOD, '205', '501'), 'ActorInQuery': ('209',),
             **{k: ('205',) for k in ('Swapped', 'Extra', 'Missing', 'Nullable', 'Computed')}}
    result = {}
    for name, gates in cases.items():
        kind = ('допуск' if name in ('Flat', 'Qualified', 'ChangedEvent', 'Direct') else
                'отказ' if gates[0] in ('201', '209') else 'предупреждение')
        result['dto_' + name] = (gates, kind, f'dto/Probe.InternalContracts/Cases.rt#L{dict(structs)[name]}')
    return result
