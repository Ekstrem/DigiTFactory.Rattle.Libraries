"""One witness per member, not one per diagnostic (an aggregate is also a model)."""

from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'plain_dto': ('lib', 'pub struct Plain {', ('006', '011', '015'), False),
    'plain_setter': ('lib', 'pub fn set_count(', ('006', '011', '015'), False),
    'record_factory': ('implementation/record', 'pub fn create(', ('006',), False),
    'record_getter': ('implementation/record', 'pub fn count(', ('006',), False),
    'record_builder': ('implementation/record', 'pub fn with_count(', ('006',), False),
    'record_field': ('implementation/record', 'pub(crate) struct Counter {', ('006',), True),
    'record_tuple': ('implementation/record', 'pub(crate) struct Pair(', ('006',), True),
    'record_mutation': ('implementation/record', 'pub fn replace_first(', ('006',), True),
    'record_leak': ('implementation/record', 'pub fn second(', ('006',), True),
    'price_factory': ('values', 'pub fn create_instance(cents:', ('015',), False),
    'price_getter': ('values', 'pub fn cents(', ('015',), False),
    'price_field': ('values', 'pub struct OpenPrice(', ('015',), True),
    'price_cell': ('values', 'pub struct HiddenPrice {', ('015',), True),
    'balance_factory': ('snapshot', 'pub fn create(', ('006', '011'), False),
    'snapshot_builder': ('snapshot', 'pub fn with_price(', ('011',), False),
    'snapshot_field': ('snapshot', 'pub struct Snapshot {', ('011',), True),
    'amount_reset': ('access', 'pub fn reset(', ('015',), True),
    'snapshot_setter': ('access', 'pub fn set_current(', ('011',), True),
    'balance_replace': ('access', 'pub fn replace_balance(', ('006', '007', '011'), True),
}


def inventory():
    files = {f'{case[0]}.rt' for case in CASES.values()}
    if files != {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')}:
        raise ValueError('Unregistered or missing mutability sources')
    sources = {f: (SRC / f).read_text(encoding='utf-8').splitlines() for f in files}
    if not (all('pub mod ' + name + ';' in sources['lib.rt'] for name in ('values', 'snapshot', 'access'))
            and 'pub mod implementation {' in sources['lib.rt'] and '    pub mod record;' in sources['lib.rt']):
        raise ValueError('Missing mutability module')
    result = {}
    for key, (module, needle, gates, reject) in CASES.items():
        path = module + '.rt'
        line, = [i for i, s in enumerate(sources[path], 1) if s.lstrip().startswith(needle)]
        result[key] = (gates, 'отказ' if reject else 'допуск', f'mutability/{path}#L{line}')
    return result
