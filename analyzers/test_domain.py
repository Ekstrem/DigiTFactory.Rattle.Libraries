import json
import subprocess
import sys
import unittest
from pathlib import Path

from parity.specifications import CASES, CLIENT, REJECT, inventory, location
from .domain import analyze
from .test_infrastructure import CRUD


PREFIX = '''use dtf_seedworks::{Rules as R, commit as save, ValueObject};
fn one() { }
fn two() { }
'''


def scan(s):
    return analyze((PREFIX + s).encode('utf-8'))


class Clients(unittest.TestCase):
    def test_all_clients_and_exact_matrices(self):
        result = analyze(CLIENT.read_bytes())
        self.assertEqual(set(inventory()), set(CASES))
        self.assertFalse(result['gaps'])
        expected = [(op, command, state, skipped) for op, (_, command, state, skipped) in CASES.items()
                    if command is not None]
        self.assertEqual([(r['operation'], r['command'], r['state'], r['skipped'])
                          for r in result['operations']], expected)
        self.assertEqual([d['operation'] for d in result['diagnostics']], list(REJECT))
        for item in result['diagnostics']:
            name = item['operation']
            gate = CASES[name][0]
            _, _, stage, rule, message = REJECT[name]
            self.assertEqual((item['line'], item['column']), location(name))
            self.assertEqual((item['id'], item['severity'], item['stage'], item['rule'], item['message']),
                             ('QG' + gate, 'error', stage, rule, message))
            self.assertTrue(item['help'].endswith('/01-domain.md#qg-' + gate))

    def test_public_cli_checks_compiling_clients_and_rejects_bad_inputs(self):
        def run(path):
            return subprocess.run([sys.executable, '-B', '-m', 'analyzers', '--suite', 'domain', '--json',
                                   '--require-operations', path],
                                  cwd=Path(__file__).resolve().parents[1], text=True, capture_output=True)
        clean = run('parity/compile/src/accepted.rt')
        self.assertEqual(clean.returncode, 0, clean.stderr)
        self.assertEqual([r['operation'] for r in next(iter(json.loads(clean.stdout).values()))['operations']],
                         ['both_stages', 'state_only', 'command_only', 'explicit_skip', 'captured_input',
                          'typed_rules', 'result_state', 'result_command', 'result_skip'])
        invalid = run(CLIENT)
        self.assertEqual(invalid.returncode, 1, invalid.stderr)
        self.assertEqual(next(iter(json.loads(invalid.stdout).values())), analyze(CLIENT.read_bytes()))
        self.assertEqual(run('seedworks/src/model.rt').returncode, 2)
        self.assertEqual(run('not-a-source-file.rt').returncode, 2)


class Analysis(unittest.TestCase):
    # Parser-only edge cases. They are distinct from the clients built by Rattle.
    def test_infrastructure_includes_crosscutting_and_the_monotonic_clock(self):
        for symbol in ('dtf_crosscutting::resilience::Pipeline', 'std::time::Instant'):
            report = scan(f'''use {symbol} as Adapter;
                fn rule() {{ let _ = Adapter::new(); }}
                fn run() {{ save(x, y, R::one(&rule), R::skip()); }}''')
            self.assertEqual([d['id'] for d in report['diagnostics']], ['QG024'])

    def test_queryable_repository_is_infrastructure_in_rules(self):
        for owner in ('dtf_seedworks', 'foreign'):
            with self.subTest(owner=owner):
                result = scan(f'''use {owner}::QueryableReadRepository as Search;
                    fn rule() {{ let _ = Search::select(view, query, ct); }}
                    fn run() {{ save(a, b, R::one(&rule), R::skip()); }}''')
                self.assertFalse(result['gaps'])
                expected = [('QG024', 'infrastructure dtf_seedworks::QueryableReadRepository')]
                self.assertEqual([(d['id'], d['message']) for d in result['diagnostics']],
                                 expected if owner == 'dtf_seedworks' else [])
        result = scan('''fn run(reader: &mut dyn dtf_seedworks::QueryableReadRepository<Row, E>) {
            let rule = |a,b| reader.count_matching(a, b);
            save(a, b, R::skip(), R::one(&rule));
        }''')
        self.assertFalse(result['gaps'])
        issue, = result['diagnostics']
        self.assertEqual((issue['id'], issue['message']), ('QG024',
            'infrastructure dtf_seedworks::QueryableReadRepository; state captures reader'))

    def test_crud_dependencies_in_typed_signatures_and_closures(self):
        for port, params in CRUD.items():
            with self.subTest(port=port):
                result = scan(f'''use dtf_seedworks as sw; use sw::{port} as Port;
                    struct Check; impl sw::BusinessOperationSpecification<V> for Check {{}}
                    impl Check {{ fn helper(&self, _: &mut dyn Port<{params}>) {{}} }}
                    fn run(db: &mut dyn Port<{params}>) {{
                        let rule = |a,b| db.inspect(a, b);
                        save(a,b,R::skip(),R::one(&rule));
                    }}''')
                self.assertFalse(result['gaps'])
                reason = 'infrastructure dtf_seedworks::' + port
                self.assertEqual([(i['id'], i['message']) for i in result['diagnostics']],
                                 [('QG024', reason), ('QG024', reason + '; state captures db')])

    def test_purity_resolves_trait_object_aliases_bounds_and_crud_adapter_owner(self):
        code = '''use dtf_seedworks as sw; use sw::*; use dtf_postgres as pg; use pg::crud::Crud as Session;
            type Tx<'a> = &'a mut dyn Transaction<E>;
            struct Check; impl BusinessOperationSpecification<V> for Check {}
            impl Check {
                fn rule<T: SqlProgrammability<E>, U>(&self, _: Tx<'_>, _: &mut T, _: U, _: &Session<C,D>)
                    where U: UnitOfWork<C,V,M,E> {}
            }'''
        issue, = scan(code)['diagnostics']
        self.assertEqual((issue['id'], issue['message']), ('QG024', 'infrastructure dtf_postgres; '
            'infrastructure dtf_seedworks::SqlProgrammability; infrastructure dtf_seedworks::Transaction; '
            'infrastructure dtf_seedworks::UnitOfWork'))
        local = code.replace('dtf_postgres as pg', 'crate::dtf_postgres as pg').replace(
            'use sw::*;', 'use sw::BusinessOperationSpecification; use other::{Transaction, SqlProgrammability, UnitOfWork};')
        self.assertEqual(scan(local)['diagnostics'], [])

    def test_transaction_ufcs_requires_a_real_port_not_a_method_name(self):
        for imports, spelling, real in (
                ('use dtf_seedworks as sw; use sw::*;', 'Transaction', True),
                ('', 'dtf_seedworks::Transaction', True),
                ('use dtf_seedworks::Transaction as Tx;', 'Tx', True),
                ('use dtf_seedworks::*; trait Transaction {}', 'Transaction', False),
                ('use dtf_seedworks::*; use other::Transaction;', 'Transaction', False),
                ('mod dtf_seedworks {}', 'dtf_seedworks::Transaction', False),
                ('use other as dtf_seedworks;', 'dtf_seedworks::Transaction', False),
                ('', 'crate::dtf_seedworks::Transaction', False),
                ('', 'dtf_seedworks::crud::Transaction', False)):
            with self.subTest(imports=imports, spelling=spelling):
                result = scan(imports + f'''fn rule() {{ {spelling}::commit(tx); other.rollback(); }}
                    fn run() {{ save(a, b, R::one(&rule), R::skip()); }}''')
                self.assertFalse(result['gaps'])
                self.assertEqual([(i['id'], i['message']) for i in result['diagnostics']],
                                 [('QG024', 'infrastructure dtf_seedworks::Transaction')] if real else [])

    def test_explicit_port_imports_in_predicates_are_not_local_bindings(self):
        for body, expected in (('use dtf_seedworks::{ReadRepository};', 'ReadRepository'),
                               ('use dtf_seedworks::{Transaction as Tx};', 'Transaction'),
                               ('use dtf_seedworks::*; use other::{Transaction as Tx};', ''),
                               ('use dtf_seedworks::*; let Transaction = 7; let _ = Transaction;', '')):
            with self.subTest(body=body):
                result = scan(f'fn rule() {{ {body} }} fn run() {{ save(a,b,R::one(&rule),R::skip()); }}')
                self.assertEqual([i['message'] for i in result['diagnostics']],
                                 ['infrastructure dtf_seedworks::' + expected] if expected else [])

    def test_report_second_occurrence_per_declaration_and_stage(self):
        report = scan('''impl Aggregate {
          fn handle() { let alias = one;
            let a = R::<Field>::one(&one).and(&two).and(&alias).and(&one).and(&two);
            save::<Field>(a, b, a, R::one(&one).and(&one)); }
        }''')
        self.assertFalse(report['gaps'])
        self.assertEqual(report['operations'][0]['operation'], 'Aggregate::handle')
        self.assertEqual([(d['stage'], d['rule']) for d in report['diagnostics']],
                         [('command', 'one'), ('command', 'two'), ('state', 'one')])
        self.assertIn('CommandSpecs = [one, two, one, one, two]', report['diagnostics'][0]['message'])

    def test_qualified_symbols_aliases_and_cross_stage_reuse(self):
        report = scan('''mod a { pub fn check() {} } mod b { pub fn check() {} }
            use a::check as same;
            fn run() { dtf_seedworks::commit(a, b, R::one(&same).and(&b::check), R::one(&a::check)); }
            fn again() { save(a, b, R::one(&a::check).and(&same), R::skip()); }''')
        self.assertFalse(report['gaps'])
        self.assertEqual([d['operation'] for d in report['diagnostics']], ['again'])
        self.assertEqual(report['operations'][0]['command'], ['a::check', 'b::check'])

    def test_unrelated_shadowed_and_textual_calls_are_not_operations(self):
        report = scan('''fn run() {
            let s = "save(old, next, R::one(&one), R::skip())";
            // save(a, b, R::one(&one).and(&one), R::skip());
            other::commit(a, b, R::one(&one).and(&one), R::skip());
            let save = unrelated; save(a, b, R::skip(), R::skip());
        }''')
        self.assertEqual(report, {'operations': [], 'diagnostics': [], 'gaps': []})

    def test_seedworks_glob_and_a_local_alias_do_not_hide_a_duplicate(self):
        report = analyze(b'''use dtf_seedworks::*; fn check() {}
            fn run() { let invoke = commit;
                invoke(x,y,Rules::one(&check).and(&check),Rules::skip()); }
            mod local { fn commit() {} fn run() { commit(); } }''')
        self.assertFalse(report['gaps'])
        self.assertEqual([d['rule'] for d in report['diagnostics']], ['check'])

    def test_literals_and_comments_cannot_fake_an_infrastructure_dependency(self):
        report = scan('''fn rule() { let note = "std::fs::read"; /* std::net::connect */ }
            fn run() { save(x, y, R::one(&rule), R::skip()); }''')
        self.assertEqual(len(report['operations']), 1)
        self.assertFalse(report['diagnostics'] or report['gaps'])

    def test_same_spelling_different_closures_and_immutable_closure_alias(self):
        report = scan('''fn run() {
            let check = |a,b| true; let alias = check;
            { let check = |a,b| true; save(x, y, R::one(&alias).and(&check), R::skip()); }
            save(x, y, R::one(&alias).and(&check), R::skip());
        }''')
        self.assertFalse(report['gaps'])
        self.assertEqual(len(report['diagnostics']), 1)
        self.assertEqual(report['diagnostics'][0]['line'], 7)

    def test_capture_is_checked_at_definition_not_where_registered(self):
        report = scan('''struct Pin(i32); impl ValueObject for Pin {}
            impl Pin { pub fn create_instance() -> Self { Self(0) } }
            fn run(pin: &Pin, other: &mut Pin) {
                let good = |a,b| pin.ok(a,b);
                let bad = |a,b| other.ok(a,b);
                save(a,b,R::one(&good).and(&bad), R::one(&good));
            }''')
        self.assertFalse(report['gaps'])
        self.assertEqual([d['message'] for d in report['diagnostics']],
                         ['state captures pin', 'mutable input other'])

    def test_one_purity_diagnostic_groups_infrastructure_and_state(self):
        report = scan('''use std::{fs as disk, cell::Cell};
            fn run(counter: &Cell<i32>) {
                let x = |a,b| { disk::read("a"); counter.set(1); };
                save(a,b,R::skip(),R::one(&x)); save(a,b,R::skip(),R::one(&x));
            }''')
        self.assertFalse(report['gaps'])
        self.assertEqual([d['message'] for d in report['diagnostics']],
                         ['infrastructure std::cell; infrastructure std::fs; state captures counter'])

    def test_unresolved_stage_or_predicate_does_not_count_as_checked(self):
        report = scan('fn run(callback: fn()) { save(a,b,make_rules(),R::one(&callback)); }')
        self.assertEqual(len(report['gaps']), 2)
        self.assertFalse(report['diagnostics'])
        with self.assertRaisesRegex(ValueError, 'Unsupported syntax'):
            scan('fn bad( {')


if __name__ == '__main__':
    unittest.main()
