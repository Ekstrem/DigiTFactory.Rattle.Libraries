"""Compiled controls, then isolated syntax and cross-module substitutions."""

import tempfile
import unittest
from pathlib import Path

from parity import aggregates, factories
from . import domain, domain_types
from .syntax import Source
from .test_domain_types import DomainPackage, cli, scan


class Clients(DomainPackage):
    def test_exact_model_factories_and_declared_visibility(self):
        hits = self.check_package(factories, 25, 15)
        self.assertEqual([(d['id'], d['line'], d['column'], d['rule']) for _, d in hits], [
            ('QG012', 3, 12, 'AnemicModel'), ('QG012', 8, 10, 'DefaultAnemicModel'),
            ('QG012', 14, 14, 'AnemicModel'), ('QG012', 22, 16, 'DefaultAnemicModel'),
            ('QG020', 1, 10, 'Stage'), ('QG020', 15, 16, 'Entry'), ('QG020', 22, 14, 'Origin'),
            ('QG012', 3, 12, 'AnemicModel'), ('QG012', 8, 10, 'DefaultAnemicModel'),
            ('QG012', 14, 14, 'AnemicModel'), ('QG012', 3, 12, 'DefaultAnemicModel'),
            ('QG012', 6, 10, 'AnemicModel'), ('QG012', 13, 16, 'AnemicModel'),
            ('QG012', 21, 14, 'DefaultAnemicModel'), ('QG012', 28, 12, 'DefaultAnemicModel')])

    def test_exact_aggregate_constructors_returns_and_value_factories(self):
        hits = self.check_package(aggregates, 20, 13,
                                  ['Balance::apply', 'Balance::preview', 'Worker::post', 'apply_change', 'drop_change'])
        self.assertEqual([(d['id'], d['line'], d['column'], d['rule']) for _, d in hits], [
            ('QG005', 18, 12, 'Draft'), ('QG007', 21, 12, 'create_instance'), ('QG005', 35, 12, 'Exposed'),
            ('QG006', 35, 24, '0'), ('QG011', 35, 24, '0'), ('QG007', 17, 12, 'prefix_only'),
            ('QG007', 18, 12, 'wrap'), ('QG007', 19, 12, 'borrow'), ('QG007', 20, 12, 'forget'),
            ('QG007', 32, 8, 'acknowledge'), ('QG007', 39, 8, 'AggregateResult'),
            ('QG015', 13, 12, 'OnlyCreate'), ('QG015', 20, 12, 'WrongOutput'),
            ('QG015', 27, 12, 'Unit'), ('QG015', 34, 12, 'Restricted')])

    def test_deleting_journal_factory_is_a_domain_error_even_with_private_field(self):
        root = aggregates.SRC.parent / 'identity/BC-Journal/src/Journal.Domain'
        with tempfile.TemporaryDirectory() as work:
            for p in root.glob('*.rt'):
                (Path(work) / p.name).write_bytes(p.read_bytes().replace(b'pub fn create_instance(', b'pub fn new('))
            status, out, err = cli('--suite', 'domain', '--require-operations', work)
            self.assertEqual((status, err), (1, ''))
            self.assertIn('Amount.rt:4:12: error QG015: Amount:', out)
            self.assertEqual(out.count('error QG'), 1)


class Syntax(unittest.TestCase):
    def test_guid_shadowing_and_generics_cannot_supply_a_factory(self):
        header = 'use dtf_seedworks::*; struct AnemicModel(Guid); '
        factory = 'impl AnemicModel { pub fn create(id: Guid) -> Self { Self(id) } }'
        self.assertEqual(scan(header + factory), [])
        self.assertEqual(scan(header + 'type Any<Guid> = Guid; ' + factory.replace('id: Guid', 'id: Any<bool>')),
                         [('QG012', 'AnemicModel')])
        for wrong in ('create<Guid>(id: Guid)', 'create(id: &Guid)', 'create(id: [u8; 16])',
                      'create(self: &Self, id: Guid)', 'create(id: Option<Guid>)'):
            with self.subTest(wrong=wrong):
                self.assertEqual(scan(header + factory.replace('create(id: Guid)', wrong)), [('QG012', 'AnemicModel')])
        for changed in ('async fn create', 'fn r#create_instance_async'):
            self.assertEqual(scan(header + factory.replace('fn create', changed)), [('QG012', 'AnemicModel')])

    def test_constructor_nonpublic_or_unrelated_owner_cannot_satisfy_an_aggregate(self):
        head = 'struct Ledger(i32); impl dtf_seedworks::Aggregate<K,V> for Ledger {} '
        good = 'impl Ledger { pub fn create() -> Self { Self(0) } }'
        self.assertEqual(scan(head + good), [])
        for bad in ('', good.replace('pub ', 'pub(crate) '), good.replace('impl Ledger', 'impl Other'),
                    good.replace('impl Ledger', 'impl Factory for Ledger'), good.replace('-> Self', '-> &Self'),
                    good.replace('pub fn', 'pub async fn'), good.replace('Self {', 'Result<Self, E> {')):
            with self.subTest(bad=bad):
                self.assertEqual(scan(head + bad), [('QG005', 'Ledger')])
        self.assertEqual(scan(head.replace('dtf_seedworks', 'other') + 'impl Ledger { pub fn read(&self) {} }'), [])

    def test_legacy_registry_factory_is_not_a_context_aggregate_factory(self):
        code = '''use dtf_seedworks::legacy::NamedAggregate as Registry;
            struct Ledger(i32); impl dtf_seedworks::Aggregate<K,V> for Ledger {}
            impl Ledger { pub fn create_instance(m: &Model<V>, s: &Scope) -> Registry<C,V> {
                Registry::create_instance(m,s)
            } }'''
        self.assertEqual(scan(code), [('QG005', 'Ledger')])
        self.assertEqual(scan(code + 'impl Ledger { pub fn create() -> Self { Ledger(0) } }'), [])

    def test_factory_return_and_marker_across_files_with_reexport(self):
        files = {'lib.rt': 'mod model; mod operations; pub use model::Item as Selected;',
                 'model.rt': 'pub struct Item(i32); impl dtf_seedworks::ValueObject for Item {}',
                 'operations.rt': 'use crate::Selected as Local; impl Local { pub fn create_instance() -> Local { make() } }'}
        def issues(data):
            rows = domain_types.scan({Path(name): Source(src.encode()) for name, src in data.items()})
            return [(p.name, d['id']) for p, r in rows.items() for d in r.diagnostics]
        self.assertEqual(issues(files), [])
        self.assertEqual(issues({**files, 'operations.rt': files['operations.rt'].replace('-> Local', '-> other::Item')}),
                         [('model.rt', 'QG015')])
        self.assertEqual(issues({**files, 'lib.rt': 'mod model;'}), [('model.rt', 'QG015')])

    def test_private_business_helpers_and_nonaggregate_ports_are_not_operations(self):
        self.assertEqual(scan('''use dtf_seedworks::*; struct A(i32); impl Aggregate<K,V> for A {}
            impl A { pub fn create() -> A { A(0) } fn hidden(&self) {} pub fn static_fn() {}
                     pub(crate) fn details(&self) -> bool { true } }
            impl AnemicModel<K,V> for A { fn values(&self) -> &Values<V> { &self.x } }
            impl CommandSubject for A { fn command_name(&self) -> &str { "" } }'''), [])

    def test_shadowed_borrowed_async_and_wrapped_decisions_fail(self):
        for fn in ('fn post<AggregateResult>(&self) -> AggregateResult', 'fn post(&self) -> Wrapped<AggregateResult<V>>',
                   'fn post(&self) -> other::AggregateResult<V>', 'fn post(&self) -> &AggregateResult<V>',
                   'async fn post(&self) -> AggregateResult<V>'):
            with self.subTest(fn=fn):
                data = ('use dtf_seedworks::*; impl LedgerAggregate for A { ' + fn +
                        ' { AggregateOperation::commit(a,b).without_validation() } }')
                self.assertEqual(scan(data), [('QG007', 'post')])

    def test_direct_commits_in_public_free_domain_operations_only(self):
        for change in ('', 'pub ', 'pub(crate) '):
            body = ('use dtf_seedworks::*; ' + change + 'fn post() -> bool { '
                    'let a=commit(x,y,Rules::skip(),Rules::skip()); '
                    'let b=commit(x,z,Rules::skip(),Rules::skip()); true }')
            self.assertEqual(scan(body), [])
            report = domain.inspect_source(Source(body.encode()), domain_project=True)
            self.assertEqual([d['id'] for d in report['diagnostics']], ['QG007'] if change == 'pub ' else [])
        body = b'use dtf_seedworks::*; pub fn run() { let f = || commit(x,y,Rules::skip(),Rules::skip()); }'
        self.assertEqual(domain.inspect_source(Source(body), domain_project=True)['diagnostics'], [])

    def test_namespace_components_and_multiple_independent_diagnostics(self):
        self.assertEqual(scan('''mod NotImplementation { pub struct A; }
            mod r#implementation { pub struct AnemicModel; impl dtf_seedworks::Aggregate<K,V> for AnemicModel {} }
            mod Implementation { pub(crate) enum Allowed {} pub trait Port {} }'''),
            [('QG005', 'AnemicModel'), ('QG012', 'AnemicModel'), ('QG020', 'AnemicModel')])

    def test_qualified_foreign_cell_does_not_inherit_the_last_component_import(self):
        self.assertEqual(scan('''use std::cell::Cell; struct Value(other::Cell<i32>);
            impl dtf_seedworks::ValueObject for Value {}
            impl Value { pub fn create_instance() -> Self { make() } }'''), [])


if __name__ == '__main__':
    unittest.main()
