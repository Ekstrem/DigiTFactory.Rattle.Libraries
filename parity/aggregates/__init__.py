"""One witness per declaration or operation, even when multiple rules report there."""

from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'aggregate_split': ('ledger', 'pub struct Account(', ('005',), False),
    'aggregate_draft': ('ledger', 'pub struct Draft(', ('005',), True),
    'aggregate_instance': ('ledger', 'pub fn create_instance(', ('007',), True),
    'aggregate_open': ('ledger', 'pub struct Exposed(', ('005', '006', '011'), True),
    'aggregate_alias': ('operations', 'pub fn apply(', ('007',), False),
    'aggregate_flat': ('operations', 'pub fn preview(', ('007',), False),
    'aggregate_static': ('operations', 'pub fn unrelated_static(', ('007',), False),
    'aggregate_prefix': ('operations', 'pub fn prefix_only(', ('007',), True),
    'aggregate_wrap': ('operations', 'pub fn wrap(', ('007',), True),
    'aggregate_borrow': ('operations', 'pub fn borrow<', ('007',), True),
    'aggregate_forget': ('operations', 'pub fn forget(', ('007',), True),
    'aggregate_port': ('operations', 'fn post(&self, old: &Model<Scalar>, next: &Model<Scalar>) -> Decision {', ('007',), False),
    'aggregate_ack': ('operations', 'fn acknowledge(&self) -> bool {', ('007',), True),
    'aggregate_free': ('operations', 'pub fn apply_change(', ('007',), False),
    'aggregate_drop': ('operations', 'pub fn drop_change(', ('007',), True),
    'vo_rate': ('values', 'pub struct Rate(', ('015',), False),
    'vo_only_create': ('values', 'pub struct OnlyCreate(', ('015',), True),
    'vo_output': ('values', 'pub struct WrongOutput(', ('015',), True),
    'vo_unit': ('values', 'pub struct Unit;', ('015',), True),
    'vo_restricted': ('values', 'pub struct Restricted(', ('015',), True),
}


def inventory():
    modules = {case[0] for case in CASES.values()}
    if {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {'lib.rt', 'tests.rt', *(m + '.rt' for m in modules)}:
        raise ValueError('Missing or unregistered aggregate source')
    root = (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines()
    if 'mod tests;' not in root or not all('pub mod ' + m + ';' in root for m in modules):
        raise ValueError('Missing aggregate module')
    sources = {m: (SRC / (m + '.rt')).read_text(encoding='utf-8').splitlines() for m in modules}
    result = {}
    for key, (module, needle, gates, reject) in CASES.items():
        line, = [i for i, content in enumerate(sources[module], 1) if content.lstrip().startswith(needle)]
        result[key] = (gates, 'отказ' if reject else 'допуск', f'aggregates/{module}.rt#L{line}')
    if len({link for _, _, link in result.values()}) != len(result):
        raise ValueError('Duplicate aggregate client location')
    return result
