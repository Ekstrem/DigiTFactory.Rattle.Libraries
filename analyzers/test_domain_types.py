"""Diagnostics for compiled clients and separate parser-only edge cases."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from parity import markers, mutability
from . import domain, domain_types
from .__main__ import main
from .syntax import Source


def scan(code):
    return [(x['id'], x['rule']) for x in domain.analyze(code.encode())['diagnostics']]


def cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        result = main(list(map(str, args)))
    return result, out.getvalue(), err.getvalue()


class DomainPackage(unittest.TestCase):
    def check_package(self, package, count, rejected, operations=()):
        code, out, err = cli('--suite', 'domain', '--json', package.SRC)
        self.assertEqual((code, err), (1, ''))
        rows = json.loads(out)
        inventory = package.inventory()
        self.assertEqual(len(inventory), count)
        self.assertEqual(sum(kind == 'отказ' for _, kind, _ in inventory.values()), rejected)
        self.assertEqual(set(rows), {p.as_posix() for p in package.SRC.rglob('*.rt')})
        expected = sorted((link, 'QG' + gate) for gates, kind, link in inventory.values()
                          if kind == 'отказ' for gate in gates)
        found, issues = [], []
        self.assertEqual([op['operation'] for row in rows.values() for op in row['operations']], list(operations))
        for file, result in rows.items():
            self.assertFalse(result['gaps'])
            for d in result['diagnostics']:
                path = Path(file).relative_to(package.SRC.parent).as_posix()
                found.append((path + '#L' + str(d['line']), d['id']))
                self.assertEqual(d['severity'], 'error')
                for field in ('help', 'help_uri'):
                    self.assertTrue(d[field].endswith('/01-domain.md#qg-' + d['id'][2:]))
                self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])
                issues.append((Path(file).name, d))
        self.assertEqual(sorted(found), expected)
        return issues


class Clients(DomainPackage):
    def test_marker_clients_and_precise_type_names(self):
        hits = self.check_package(markers, 35, 12)
        self.assertEqual([(file, d['id'], d['line'], d['column'], d['rule']) for file, d in hits], [
            ('foreign.rt', 'QG010', 3, 11, 'ForeignAnemicModel'), ('foreign.rt', 'QG013', 4, 11, 'ForeignRoot'),
            ('foreign.rt', 'QG014', 7, 12, 'ForeignValue'), ('missing.rt', 'QG010', 3, 11, 'MissingAnemicModel'),
            ('missing.rt', 'QG010', 4, 11, 'DelegatedAnemicModel'), ('missing.rt', 'QG013', 6, 11, 'MissingRoot'),
            ('missing.rt', 'QG013', 7, 11, 'DelegatedRoot'), ('missing.rt', 'QG013', 8, 11, 'ValueOnlyRoot'),
            ('missing.rt', 'QG014', 11, 12, 'MissingValue'), ('missing.rt', 'QG014', 14, 10, 'MissingValueObject'),
            ('missing.rt', 'QG013', 16, 11, 'ContextValueOnlyRoot'),
            ('missing.rt', 'QG010', 17, 11, 'DelegatedContextAnemicModel')])
        for _, d in hits:
            name = {'QG010': 'AnemicModel', 'QG013': 'AggregateRoot', 'QG014': 'ValueObject'}[d['id']]
            self.assertEqual(d['required'], 'dtf_seedworks::' + name)
            self.assertIn(d['required'], d['message'])

    def test_mutation_clients_exact_member_location_and_cross_file_ownership(self):
        hits = self.check_package(mutability, 19, 10)
        self.assertEqual([(d['id'], d['line'], d['column'], d['owner'], d['rule']) for _, d in hits], [
            ('QG015', 6, 12, 'values::Amount', 'reset'), ('QG011', 10, 12, 'snapshot::Snapshot', 'set_current'),
            ('QG006', 14, 12, 'snapshot::Balance', 'replace_balance'),
            ('QG007', 14, 12, 'snapshot::Balance', 'replace_balance'),
            ('QG011', 14, 12, 'snapshot::Balance', 'replace_balance'),
            ('QG006', 8, 33, 'implementation::record::Counter', 'count'),
            ('QG006', 9, 33, 'implementation::record::Pair', '1'),
            ('QG006', 11, 12, 'implementation::record::Pair', 'replace_first'),
            ('QG006', 12, 12, 'implementation::record::Pair', 'second'),
            ('QG011', 34, 27, 'snapshot::Snapshot', 'current'), ('QG015', 17, 26, 'values::OpenPrice', '0'),
            ('QG015', 23, 26, 'values::HiddenPrice', 'cents')])
        self.assertEqual({d['exposure'] for _, d in hits if d['id'] != 'QG007'},
                         {'public &mut self method', 'public field', 'interior mutable cell'})

    def test_scope_and_text_cli_reject_incomplete_marker_input(self):
        single = markers.SRC / 'controls.rt'
        code, out, err = cli('--suite', 'domain', single)
        self.assertEqual((code, err), (1, ''))
        self.assertEqual(out.count('error QG014:'), 2)
        self.assertIn(':15:10: error QG014: SplitValue:', out)
        self.assertIn(':18:12: error QG014: SplitValueObject:', out)
        self.assertEqual(cli('--suite', 'domain', single, markers.SRC / 'lib.rt', markers.SRC / 'accepted.rt'),
                         (0, '', ''))
        self.assertEqual(cli('--suite', 'services', markers.SRC, mutability.SRC), (0, '', ''))

    def test_real_journal_and_substitution(self):
        folder = markers.SRC.parent / 'identity/BC-Journal/src/Journal.Domain'
        self.assertEqual(cli('--require-context', '--require-operations', folder)[0], 0)
        with tempfile.TemporaryDirectory() as work:
            file = Path(work) / 'Amount.rt'
            original = (folder / file.name).read_text(encoding='utf-8')
            for bad in (original.replace('Amount(i32)', 'Amount(pub i32)'),
                        original.replace('value(&self)', 'value(&mut self)')):
                file.write_text(bad, encoding='utf-8')
                code, out, err = cli('--json', '--project', 'Journal.Domain', file)
                self.assertEqual((code, err), (1, ''))
                report, = json.loads(out).values()
                issue, = report['diagnostics']
                self.assertEqual(issue['id'], 'QG015')


class Syntax(unittest.TestCase):
    def test_globs_aliases_shadowing_and_case(self):
        self.assertEqual(scan('''use dtf_seedworks::*;
            trait RowAnemicModel: Aggregate<K,V> {} trait RowRoot where Self: AggregateRoot {}
            enum RowValue {} impl ValueObject for RowValue {}
            trait Rowroot {} trait RowAnemicmodel {} struct Rowvalue {} struct NotValueObjectX {}
            mod bad { use dtf_seedworks::*; trait ValueObject {} struct BadValue; impl ValueObject for BadValue {} }
            mod other { use unrelated::Root as AggregateRoot; trait BadRoot: AggregateRoot {} }
            mod alias { use dtf_seedworks as sw; trait GoodRoot: sw::AggregateRoot {} }
            '''), [('QG014', 'BadValue'), ('QG013', 'BadRoot')])

    def test_same_spelling_different_modules_and_raw_identifiers(self):
        self.assertEqual(scan('''mod a { pub struct PriceValue(i32); impl PriceValue { pub fn create_instance() -> Self { Self(0) } } }
            mod b { pub struct PriceValue; }
            impl dtf_seedworks::ValueObject for a::PriceValue {}
            trait r#InternalRoot {} enum r#EmptyValueObject {}
            '''), [('QG014', 'PriceValue'), ('QG013', 'InternalRoot'), ('QG014', 'EmptyValueObject')])

    def test_impostor_reference_wrapper_and_generic_implementations(self):
        for source in ('impl dtf_seedworks::ValueObject for &ItemValue {}',
                       'impl dtf_seedworks::ValueObject for Wrapper<ItemValue> {}',
                       'impl<ItemValue> dtf_seedworks::ValueObject for ItemValue {}',
                       'impl crate::dtf_seedworks::ValueObject for ItemValue {}',
                       'type Borrowed = &ItemValue; impl dtf_seedworks::ValueObject for Borrowed {}'):
            with self.subTest(source=source):
                self.assertEqual(scan('struct ItemValue; ' + source), [('QG014', 'ItemValue')])

    def test_reference_to_self_and_parameter_bounds_do_not_count(self):
        self.assertEqual(scan('''trait GenericRoot<T: dtf_seedworks::AggregateRoot> {}
            trait ViewRoot where &Self: dtf_seedworks::AggregateRoot {}
            trait GoodRoot: Sized where Self: dtf_seedworks::AggregateRoot + Clone {}
            trait OtherRoot: Wrapper<dtf_seedworks::AggregateRoot> {}'''),
            [('QG013', 'GenericRoot'), ('QG013', 'ViewRoot'), ('QG013', 'OtherRoot')])

    def test_alias_cycles_and_trait_cycles_never_grant_a_marker(self):
        self.assertEqual(scan('''type First = Second; type Second = First; trait A: B {} trait B: A {}
            trait CyclicRoot: A {} struct EmptyValue; impl dtf_seedworks::ValueObject for First {}'''),
            [('QG013', 'CyclicRoot'), ('QG014', 'EmptyValue')])

    def test_explicit_self_and_consuming_receiver_are_different(self):
        self.assertEqual(scan('''struct Price(i32); impl dtf_seedworks::ValueObject for Price {}
            type Local = Price; impl Local {
              pub fn create_instance() -> Self { Self(0) }
              pub fn with(mut self) -> Self { self } pub fn get(&self) {} pub fn f(p: &mut Self) {}
              pub(crate) fn edit(&mut self) {} fn private(&mut self) {}
              pub fn edit_as(self: &mut Self) {} pub fn edit<'a>(&'a mut self) {}
            } impl dtf_seedworks::HasParent<i32> for Price { fn set_parent(&mut self, n: i32) {} }
            '''), [('QG015', 'edit_as'), ('QG015', 'edit')])

    def test_tuple_index_after_attributes_and_restricted_fields(self):
        self.assertEqual(scan('''struct Payload(#[cfg(unix)] i32, pub(crate) u32, pub /* not private */ i64);
            impl Payload { pub fn create_instance() -> Self { Self(0,0,0) } }
            impl dtf_seedworks::ValueObject for Payload {}'''), [('QG015', '2')])

    def test_interior_mutability_inside_an_enum_or_alias(self):
        self.assertEqual(scan('''use std::cell::RefCell as Cell; type Shared = Cell<i32>;
            enum Total { Zero, Units { n: std::rc::Rc<Shared> }, Token(core::cell::UnsafeCell<i32>) }
            impl dtf_seedworks::ValueObject for Total {}'''), [('QG015', 'n'), ('QG015', '0')])

    def test_domain_rules_not_bypassed_by_a_header_or_fake_source(self):
        self.assertEqual(scan('''// <auto-generated />
            // impl dtf_seedworks::ValueObject for CountValue {}
            const NOTE: &str = "trait FakeRoot {}"; struct CountValue;
            '''), [('QG014', 'CountValue')])

    def test_implementation_directories_not_file_or_namespace_substrings(self):
        data = b'mod other { pub struct Sample { pub value: i32 } }'
        for part in ('implementation', 'Implementation', 'Implementations', 'IMPLEMENTATION', 'Other'):
            file = Path('src') / part / 'dir/Implementation.rt'
            items = domain_types.scan({file: Source(data)})[file].diagnostics
            self.assertEqual([x['id'] for x in items], ['QG006'] if part in ('implementation', 'Implementation') else [])

    def test_reexported_supertrait_and_impl_in_nested_modules_only_within_one_crate(self):
        data = {'IContext.rt': 'mod model; mod other; pub use model::base::Marker as Base;',
                'model/mod.rt': 'pub mod base; pub struct CostValue(i32); pub trait PriceRoot: crate::Base {}',
                'model/base.rt': 'pub trait Marker: dtf_seedworks::AggregateRoot {}',
                'other.rt': '''use super::model::CostValue as Cost; impl dtf_seedworks::ValueObject for Cost {}
                               impl Cost { pub fn create_instance(cost: Cost) -> Self { cost } }''',
                'independent.rt': 'mod model { pub struct CostValue; }'}
        results = domain_types.scan({Path(name): Source(code.encode()) for name, code in data.items()})
        self.assertEqual([(file.name, d['rule']) for file, row in results.items() for d in row.diagnostics],
                         [('independent.rt', 'CostValue')])

    def test_ambiguous_modules_do_not_merge_or_silently_pass(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / 'lib.rt').write_text('mod a;', encoding='utf-8')
            (root / 'a.rt').write_text('struct PriceValue;', encoding='utf-8')
            (root / 'a').mkdir()
            (root / 'a/mod.rt').write_text('struct PriceValue;', encoding='utf-8')
            code, out, err = cli('--suite', 'domain', root)
            self.assertEqual((code, out), (2, ''))
            self.assertIn('Ambiguous module', err)

    def test_multiple_owners_or_cycles_cannot_supply_a_missing_marker(self):
        for data in ({'lib.rt': 'mod model;', 'extra.rt': 'mod model;', 'model.rt': 'struct PriceValue;'},
                     {'a.rt': 'mod b;', 'b.rt': 'mod a;'}):
            with self.subTest(data=data), self.assertRaises(ValueError):
                domain_types.scan({Path(name): Source(code.encode()) for name, code in data.items()})


if __name__ == '__main__':
    unittest.main()
