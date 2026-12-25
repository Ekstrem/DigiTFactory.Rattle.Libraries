"""Parser-only controls. The compiler, not these gates, validates generic arguments."""

import unittest
from pathlib import Path

from . import domain, domain_types
from .syntax import Source
from .test_domain_types import scan
from .test_handler_logic import inspect as handler
from .test_query_ports import PREAMBLE, query
from .test_vo_serialization import scan as serialize


def locations(code):
    return [(d['id'], d['line'], d['column'], d['rule']) for d in domain.analyze(code.encode())['diagnostics']]


class ContextMarkers(unittest.TestCase):
    def test_context_model_and_aggregate_supertraits(self):
        code = '''use dtf_seedworks as sw; use sw::ContextAggregate as Combined;
trait LedgerAnemicModel: dtf_seedworks::ContextModel<C,K,V> {}
trait Intermediate: Combined<C,K,V> {}
trait InheritedAnemicModel where Self: Intermediate {}
trait WrongAnemicModel<T: sw::ContextModel<C,K,V>> {}
trait BorrowedAnemicModel where &Self: Combined<C,K,V> {}
trait WrappedAnemicModel: Wrapper<Combined<C,K,V>> {}
trait KeyAnemicModel: sw::HasComplexKey<K,T> {}'''
        self.assertEqual(locations(code), [
            ('QG010', 5, 7, 'WrongAnemicModel'), ('QG010', 6, 7, 'BorrowedAnemicModel'),
            ('QG010', 7, 7, 'WrappedAnemicModel'), ('QG010', 8, 7, 'KeyAnemicModel')])

    def test_context_root_is_not_context_value(self):
        code = '''use sw::*; use dtf_seedworks as sw;
trait LedgerRoot: ContextRoot<C> {}
trait InheritedRoot: LedgerRoot {}
trait ValueOnlyRoot: ContextValue<C> {}
trait OtherRoot<T: ContextRoot<C>> {}
trait ModelOnlyRoot: ContextAggregate<C,K,V> {}
trait ForeignRoot: other::ContextRoot<C> {}'''
        self.assertEqual(locations(code), [
            ('QG013', 4, 7, 'ValueOnlyRoot'), ('QG013', 5, 7, 'OtherRoot'),
            ('QG013', 6, 7, 'ModelOnlyRoot'), ('QG013', 7, 7, 'ForeignRoot')])

    def test_shadowed_and_foreign_markers_never_grant_contracts(self):
        body = 'trait XRoot: ContextRoot<C> {} trait XAnemicModel: ContextModel<C,K,V> {}'
        for prefix in ('use other::*;', 'use other as dtf_seedworks; use dtf_seedworks::*;',
                       'mod dtf_seedworks {} use dtf_seedworks::*;', 'use crate::dtf_seedworks::*;',
                       'use dtf_seedworks::*; use other::{ContextRoot, ContextModel};',
                       'use dtf_seedworks::*; struct ContextRoot; struct ContextModel;',
                       'use fake as sw; use sw::{ContextRoot, ContextModel};'):
            with self.subTest(prefix=prefix):
                self.assertEqual(scan(prefix + body), [('QG013', 'XRoot'), ('QG010', 'XAnemicModel')])
        self.assertEqual(scan('mod dtf_seedworks {} use ::dtf_seedworks as sw; use sw::*;' + body), [])

    def test_cross_file_reexports_and_key_marker_edges(self):
        data = {'lib.rt': 'mod ports; mod domain; pub use ports::Contract as Ledger;',
                'ports.rt': 'use dtf_seedworks as sw; use sw::*; pub trait Contract: ContextAggregate<C,K,V> {} '
                            'pub trait Key: HasComplexKey<K,T> {}',
                'domain.rt': 'pub trait PublicAnemicModel: crate::Ledger {}'}
        rows = domain_types.scan({Path(name): Source(code.encode()) for name, code in data.items()})
        self.assertFalse([d for info in rows.values() for d in info.diagnostics])
        index = rows[Path('lib.rt')].names
        self.assertEqual(index.ancestors('crate::ports::Key'), {
            'dtf_seedworks::HasComplexKey', 'dtf_seedworks::HasKey', 'dtf_seedworks::HasVersion'})
        self.assertEqual(index.ancestors('crate::ports::Contract'), {
            'dtf_seedworks::ContextAggregate', 'dtf_seedworks::Aggregate',
            'dtf_seedworks::ContextModel', 'dtf_seedworks::AnemicModel'})

    def test_context_value_requires_real_value_object(self):
        code = '''use dtf_seedworks as sw; use sw::*;
struct PriceValue(pub i32);
impl ContextValue<C> for PriceValue {}
struct CheckValidator(PriceValue);
impl BusinessOperationValidator<V> for CheckValidator {}'''
        for impl in ('', 'impl other::ValueObject for PriceValue {}', 'impl ValueObject for &PriceValue {}',
                     'impl ValueObject for Wrapper<PriceValue> {}', 'impl<PriceValue> ValueObject for PriceValue {}'):
            with self.subTest(impl=impl):
                self.assertEqual(locations(code + impl), [
                    ('QG014', 2, 8, 'PriceValue'), ('QG015', 2, 8, 'PriceValue'),
                    ('QG015', 2, 23, '0'), ('QG024', 4, 8, 'CheckValidator')])
        marked = code + ' use sw::ValueObject as VO; impl VO for PriceValue {}'
        self.assertEqual(locations(marked), [('QG015', 2, 8, 'PriceValue'), ('QG015', 2, 23, '0')])
        self.assertEqual(scan(marked.replace('pub i32', 'i32') +
                              'impl PriceValue { pub fn create_instance(n:i32) -> Self { Self(n) } }'), [])

    def test_context_aggregate_keeps_factory_and_model_checks(self):
        code = '''use dtf_seedworks as sw; use sw::*;
trait Port: ContextAggregate<C,K,V> {}
struct Snapshot(pub i32);
impl Port for Snapshot {}
impl Snapshot { pub fn overwrite(&mut self) {} }'''
        self.assertEqual(locations(code), [
            ('QG005', 3, 8, 'Snapshot'), ('QG006', 3, 21, '0'), ('QG011', 3, 21, '0'),
            ('QG006', 5, 24, 'overwrite'), ('QG007', 5, 24, 'overwrite'), ('QG011', 5, 24, 'overwrite')])
        self.assertEqual(locations(code.replace('ContextAggregate', 'ContextModel')),
                         [('QG011', 3, 21, '0'), ('QG011', 5, 24, 'overwrite')])
        self.assertEqual(scan(code.replace('dtf_seedworks', 'other')), [])

    def test_handler_recognizes_inherited_context_markers(self):
        code = '''use dtf_seedworks as sw; use sw::*;
trait Port: ContextModel<C,K,V> {}
trait Nested where Self: Port {}
struct Snapshot(i32); impl Nested for Snapshot {}
struct Builder; impl Builder { fn build(self) -> Snapshot { todo!() } }
fn entry<T: Nested>(b: Builder) {
    Snapshot(0); b.build(); T::create();
}'''
        for marker in ('ContextModel<C,K,V>', 'sw::ContextRoot<C>', 'dtf_seedworks::ContextAggregate<C,K,V>'):
            with self.subTest(marker=marker):
                source = code.replace('ContextModel<C,K,V>', marker)
                self.assertEqual([(d['id'], d['line'], d['column'], d['rule']) for d in handler(source)], [
                    ('QG213', 7, 5, 'Snapshot'), ('QG213', 7, 20, 'Builder::build'), ('QG213', 7, 32, 'Nested::create')])
                self.assertEqual(handler(source.replace('dtf_seedworks', 'other')), [])
        for marker in ('ContextValue<C>', 'HasComplexKey<K,T>', 'other::ContextModel<C,K,V>'):
            self.assertEqual(handler(code.replace('ContextModel<C,K,V>', marker)), [])

    def test_local_impl_is_scoped_to_its_own_type(self):
        code = '''fn entry() {
    use dtf_seedworks as sw; use sw::*; use dtf_serialization::json::stringify;
    struct Row(i32); impl ContextRoot<C> for Row {} impl ValueObject for Row {}
    let data: Row = Row(1);
    stringify(&map(data));
    { struct Row(bool); let flag: Row = Row(true); stringify(&map(flag)); }
}'''
        for marker in ('ContextRoot<C>', 'AggregateRoot'):
            source = code.replace('ContextRoot<C>', marker)
            self.assertEqual([(d['id'], d['line'], d['rule']) for d in handler(source)], [('QG213', 4, 'Row')])
            self.assertEqual([(d['id'], d['line']) for d in serialize(source)['diagnostics']], [('QG311', 5)])

    def test_query_rejects_context_write_ports_and_keyed_event(self):
        args = 'v: &mut dyn View<i32,E>, ct: &Token, extra: '
        prefix = PREAMBLE + 'use dtf_seedworks as sw; use sw::*; use sw::ContextModel as State; '
        prefix += 'trait Port where Self: State<C,K,V> {} type Borrowed = Option<KeyedEvent<\'static,C,K,V>>;'
        for ty, name in (('&dyn Port', 'ContextModel'), ('&impl ContextAggregate<C,K,V>', 'ContextAggregate'),
                         ('&Borrowed', 'KeyedEvent'), ('&dtf_seedworks::KeyedEvent<C,K,V>', 'KeyedEvent')):
            with self.subTest(ty=ty):
                issue, = query(args=args + ty, prefix=prefix + '\n')
                self.assertEqual((issue['id'], issue['line'], issue['column'], issue['reasons']),
                                 ('QG204', 3, 8, ['dtf_seedworks::' + name]))
        for ty in ('&other::ContextModel<C,K,V>', '&other::KeyedEvent<C,K,V>', '&sw::ContextValue<C>',
                   '&sw::VersionedKey<K,T>', '&sw::Interaction', '&sw::HasComplexKey<K,T>'):
            self.assertEqual(query(args=args + ty, prefix=prefix), [])

    def test_serialization_tracks_context_values_and_borrowed_event(self):
        code = '''use dtf_seedworks as sw; use sw::*; use sw::KeyedEvent as Borrowed;
use dtf_serialization::json::stringify;
trait Data: ContextValue<C> {}
fn save<T: Data>(x: &T, y: &impl sw::ContextRoot<C>, e: &Borrowed<C,K,V>, original: &sw::DomainEvent<V>) {
    stringify(&map(x));
    stringify(&map(y));
    stringify(&map(e.event().changes()));
    stringify(&map(KeyedEvent::bind(original, id)?.event().changes()));
    stringify(&map(e.aggregate_id()));
    stringify(&map(e.changes()));
    if let Some(view) = KeyedEvent::<C,K,V>::bind(original, id) {
        stringify(&map(view.event().changes()));
    }
}'''
        report = serialize(code)
        self.assertEqual(report['sinks'], 7)
        self.assertEqual([(d['id'], d['line'], d['column'], d['origin']) for d in report['diagnostics']], [
            ('QG311', 5, 5, 'ValueObject'), ('QG311', 6, 5, 'ValueObject'),
            ('QG311', 7, 5, 'DomainEvent::changes'), ('QG311', 8, 5, 'DomainEvent::changes'),
            ('QG311', 12, 9, 'DomainEvent::changes')])
        for foreign in ('other', 'crate::dtf_seedworks'):
            self.assertEqual(serialize(code.replace('dtf_seedworks', foreign))['diagnostics'], [])
