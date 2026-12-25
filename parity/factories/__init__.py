"""Compile-only model factory and implementation visibility controls, keyed by declaration."""

from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'model_create': ('models', 'pub struct DefaultAnemicModel {', ('012',), False),
    'model_create_instance': ('models', 'pub enum AnemicModel {', ('012',), False),
    'model_split_factory': ('lib', 'pub enum DefaultAnemicModel {', ('012',), False),
    'model_name_suffix': ('models', 'pub struct LedgerAnemicModel;', ('012',), False),
    'model_free_factory': ('signatures', 'pub struct DefaultAnemicModel;', ('012',), True),
    'model_private_factory': ('signatures', 'pub enum AnemicModel {', ('012',), True),
    'model_crate_factory': ('signatures', 'pub struct AnemicModel;', ('012',), True),
    'model_receiver': ('signatures', 'pub enum DefaultAnemicModel {', ('012',), True),
    'model_wrong_name': ('signatures', 'struct DefaultAnemicModel(', ('012',), True),
    'model_no_id': ('arguments', 'pub struct AnemicModel;', ('012',), True),
    'model_id_second': ('arguments', 'pub enum DefaultAnemicModel {', ('012',), True),
    'model_borrowed_id': ('arguments', 'pub enum AnemicModel {', ('012',), True),
    'model_foreign_id': ('arguments', 'pub struct DefaultAnemicModel;', ('012',), True),
    'model_borrowed_result': ('results', 'pub struct AnemicModel;', ('012',), True),
    'model_wrapped_result': ('results', 'pub enum DefaultAnemicModel {', ('012',), True),
    'model_foreign_result': ('results', 'pub enum AnemicModel {', ('012',), True),
    'implementation_public': ('lib', 'pub struct Entry;', ('020',), True),
    'implementation_nested': ('implementation/ledger', 'pub enum Stage {', ('020',), True),
    'implementation_private_parent': ('lib', 'pub enum Origin {', ('020',), True),
    'implementation_crate': ('implementation/ledger', 'pub(crate) struct Revision(', ('020',), False),
    'implementation_private': ('implementation/ledger', 'struct Snapshot {', ('020',), False),
    'implementation_trait': ('implementation/ledger', 'pub trait ReadState {', ('020',), False),
    'implementation_alias': ('implementation/ledger', 'pub type Version =', ('020',), False),
    'implementation_similar': ('lib', 'pub enum Format {', ('020',), False),
    'implementation_dto': ('lib', 'pub struct ReceiptDto {', ('020',), False),
}


def inventory():
    files = {f'{case[0]}.rt' for case in CASES.values()}
    if files != {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')}:
        raise ValueError('Unregistered or missing factory sources')
    sources = {f: (SRC / f).read_text(encoding='utf-8').splitlines() for f in files}
    root = sources['lib.rt']
    if not (all('pub mod ' + name + ';' in root for name in ('models', 'signatures', 'arguments', 'results'))
            and 'pub mod split {' in root and 'pub mod implementation {' in root and '    pub mod ledger;' in root
            and 'mod Implementation {' in root and 'pub mod implementations {' in root):
        raise ValueError('Missing factory module')
    result = {}
    for key, (module, needle, gates, reject) in CASES.items():
        path = module + '.rt'
        line, = [i for i, s in enumerate(sources[path], 1) if s.lstrip().startswith(needle)]
        result[key] = (gates, 'отказ' if reject else 'допуск', f'factories/{path}#L{line}')
    if len({link for _, _, link in result.values()}) != len(result):
        raise ValueError('Duplicate factory client location')
    return result
