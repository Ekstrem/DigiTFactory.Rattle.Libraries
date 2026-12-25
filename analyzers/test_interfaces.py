"""QG-608 compiled clients plus independent source-tree and CLI controls."""

import io
import json
import stat
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from parity import interfaces as clients
from . import interfaces
from .syntax import Source, children, field, path, text
from .test_infrastructure import CRUD


def scan(files, context='Counts'):
    with TemporaryDirectory() as directory:
        root = Path(directory)
        for name, code in files.items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(code, encoding='utf-8')
        return interfaces.analyze(root, context)


def cli(root, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = interfaces.main([str(root), *args])
    return status, out.getvalue(), err.getvalue()


class Clients(unittest.TestCase):
    def test_compiled_clients(self):
        cases = clients.inventory()
        self.assertEqual(Counter(kind for _, kind, _ in cases.values()), {'допуск': 6, 'предупреждение': 10})
        self.assertTrue(all(gates == ('608',) for gates, _, _ in cases.values()))
        clean = interfaces.analyze(clients.SRC / 'clean', 'Counts')
        self.assertEqual(clean['diagnostics'], [])
        self.assertEqual([port['role'] for port in clean['ports']],
                         ['provider', 'repository', 'read-repository', 'event-writer', 'read-model-store'])
        full = interfaces.analyze(clients.SRC, 'Counts')
        self.assertEqual(full['files'], ['clean/ports.rt', 'duplicates.rt'])
        self.assertEqual(full['excluded'], {})
        self.assertEqual(len(full['ports']), 15)
        issues = full['diagnostics']
        self.assertEqual([(i['name'], i['line'], i['column']) for i in issues], [
            ('ICountsAggregateProvider', 6, 11), ('CountsProvider', 12, 11),
            ('ICountsAggregateRepository', 17, 11), ('CountsCommandRepository', 22, 11),
            ('ICountsQueryRepository', 27, 11), ('ModelRepository', 33, 11), ('ReadRepository', 43, 11),
            ('EventWriter', 52, 11), ('ReadModelStore', 59, 11), ('EventBusProducer', 69, 11)])
        self.assertEqual([i['rule'] for i in issues], ['duplicate-port'] * 5 + ['platform-port'] * 5)
        self.assertEqual([i['first'] for i in issues[:5]], [full['ports'][n] for n in (0, 0, 1, 1, 2)])
        # Inventory links lead to real client functions, warnings to their trait declarations.
        preceding = 0
        for issue, (name, (_, _, link)) in zip(issues, list(cases.items())[6:], strict=True):
            file, line = link.split('#L')
            self.assertEqual(file, 'interfaces/src/' + issue['path'])
            lines = (clients.SRC / issue['path']).read_text(encoding='utf-8').splitlines()
            self.assertTrue(preceding < issue['line'] < int(line))
            self.assertTrue(lines[int(line) - 1].startswith('pub fn ' + name))
            self.assertIn('dyn ' + issue['name'], '\n'.join(lines[int(line)-1:int(line)+1]))
            self.assertEqual((issue['id'], issue['severity']), ('QG608', 'warning'))
            self.assertTrue(issue['help'].endswith('/07-crosscutting.md#qg-608'))
            self.assertEqual(issue['formatted'], issue['message'] + ' | QG: ' + issue['help_uri'])
            preceding = int(line)

    def test_platform_copies_still_match_real_traits(self):
        root = clients.SRC.parents[2] / 'seedworks/src'

        def declarations(file):
            source = Source(file.read_bytes())
            return {path(field(node, 'name')): text(node).replace('\r\n', '\n')
                    for node in children(source.tree.root_node) if node.type == 'trait_item'}

        original = declarations(root / 'lib.rt') | declarations(root / 'repository.rt') | declarations(root / 'query.rt')
        copies = declarations(clients.SRC / 'duplicates.rt')
        # A syntax-only control, not an additional compiled client.
        copies['QueryableReadRepository'] = '''pub trait QueryableReadRepository<R, E>: ReadRepository<R, E> {
    fn select(&mut self, query: &RowQuery, ct: &Cancellation) -> Result<Vec<Row<R>>, StoreError<E>>;
    fn count_matching(&mut self, filter: &RowFilter, ct: &Cancellation) -> Result<u64, StoreError<E>>;
}'''
        legacy = {'ModelRepository', 'EventWriter', 'ReadRepository', 'QueryableReadRepository',
                  'ReadModelStore', 'EventBusProducer'}
        for name in legacy:
            self.assertEqual(copies[name], original[name])
        # Use the actual five declarations as parser-only clones, not new compiled clients.
        crud = declarations(root / 'crud.rt')
        self.assertEqual(set(crud), set(CRUD))
        self.assertEqual(interfaces.PORTS, legacy | set(crud))
        copies.update(crud)
        for name in sorted(interfaces.PORTS):
            issue, = scan({'clone.rt': copies[name]})['diagnostics']
            self.assertEqual((issue['rule'], issue['platform']), ('platform-port', 'dtf_seedworks::' + name))

    def test_registered_function_must_exist_once(self):
        original = Path.read_text
        for replacement in ('pub fn wrong_name(', 'pub fn interface_read_port() {}\npub fn interface_read_port('):
            def change(file, *args, **kwargs):
                return original(file, *args, **kwargs).replace('pub fn interface_read_port(', replacement)
            with patch.object(Path, 'read_text', change), self.assertRaises(ValueError):
                clients.inventory()


class Interfaces(unittest.TestCase):
    def test_crud_platform_copies_do_not_establish_a_history_or_view_baseline(self):
        code = '''trait CommandRepository {} trait r#QueryRepository {}
            trait UnitOfWork {} trait SqlProgrammability {} trait Transaction {}
            trait CountsRepository {} trait CountsReadRepository {}
            use dtf_seedworks::QueryRepository as Models; type TransactionId = u64;
            trait CommandRepositoryExt {} trait MyUnitOfWork {} struct Crud;
            impl dtf_seedworks::Transaction<E> for Crud {}'''
        issues = scan({'ports.rt': code})['diagnostics']
        self.assertEqual([(i['id'], i['rule'], i['role']) for i in issues],
                         [('QG608', 'platform-port', role) for role in
                          ('crud-command', 'crud-query', 'unit-of-work', 'sql-programmability', 'transaction')])

    def test_tree_order_nested_modules_and_raw_identifiers(self):
        files = {'z/src/lib.rt': 'mod storage { pub(crate) trait CountsRepository<V> {} }',
                 'a/first.rt': '/* ё */ trait r#IRepository {}',
                 'b/sub/second.rt': 'trait ICountsAggregateRepository {}',
                 'b/BUILD.bazel': 'this is not executable input', 'a/ignored.rs': 'trait IRepository {}'}
        first = scan(files)
        self.assertEqual(first['ports'], scan(dict(reversed(list(files.items()))))['ports'])
        self.assertEqual([(issue['path'], issue['role']) for issue in first['diagnostics']],
                         [('b/sub/second.rt', 'repository'), ('z/src/lib.rt', 'repository')])
        for issue in first['diagnostics']:
            self.assertEqual(issue['first'], dict(name='IRepository', path='a/first.rt', role='repository',
                                                  line=1, column=len('/* ё */ trait '.encode()) + 1))

    def test_alternate_names_and_distinct_roles(self):
        aliases = [('provider', 'ICountsAggregateProvider', 'AggregateProviderWithCompletion'),
                   ('provider', 'CountsProvider', 'ICountsProviderWithCompletion'),
                   ('repository', 'IRepository', 'ICountsAggregateRepository'),
                   ('repository', 'CountsAnemicModelRepository', 'ICommandRepository'),
                   ('repository', 'CountsEventStoreRepository', 'CountsWriteRepository'),
                   ('read-repository', 'IReadRepository', 'CountsQueryRepository'),
                   ('read-repository', 'ICountsQueryableReadRepository', 'IReadRepository'),
                   ('read-repository', 'CountsReadRepository', 'IQueryableReadRepository'),
                   ('read-repository', 'ICountsReadModelRepository', 'IQueryRepository'),
                   ('event-writer', 'ICountsEventWriter', 'CountsEventStoreWriter'),
                   ('read-model-store', 'CountsReadModelStore', 'CountsProjectionStore'),
                   ('event-bus', 'ICountsEventBus', 'CountsEventBusProducer')]
        for role, first, second in aliases:
            with self.subTest(role=role, second=second):
                issue, = scan({'ports.rt': f'trait {first} {{}} trait {second} {{}}'})['diagnostics']
                self.assertEqual((issue['role'], issue['first']['name'], issue['name']), (role, first, second))
        admitted = '''trait ICountsAggregateProvider {} trait ICountsAggregateRepository {}
            trait ICountsReadRepository {} trait ICountsReadModelStore {}
            trait CountsEventWriter {} trait ICountsEventBus {}'''
        self.assertEqual(scan({'ports.rt': admitted})['diagnostics'], [])

    def test_context_is_explicit_and_not_a_substring(self):
        code = '''trait IInvoiceAggregateProvider {} trait InvoiceProvider {}
            trait IInvoicesAggregateProvider {} trait InvoiceProviderOptions {}
            trait AuditInvoiceProvider {} trait ClockProvider {} trait InvoiceTaxRepository {}
            trait IRepositoryDto {} trait IReportRepository {} trait ReadRepositoryExt {}'''
        self.assertEqual(scan({'src.rt': code})['ports'], [])
        report = scan({'src.rt': code}, context='Invoice')
        self.assertEqual([p['name'] for p in report['ports']], ['IInvoiceAggregateProvider', 'InvoiceProvider'])
        self.assertEqual(len(report['diagnostics']), 1)

    def test_impl_bounds_aliases_and_test_or_generated_evidence_are_not_ports(self):
        code = '''pub use dtf_seedworks::ReadRepository as ICountsReadRepository;
            use dtf_seedworks::QueryableReadRepository as Queryable;
            trait ReportQuery<R: Queryable<i32, ()>> {}
            type CountsRepository = Local;
            struct CountsProvider;
            impl dtf_seedworks::EventWriter<i32, ()> for CountsProvider {}
            trait Handler<R: dtf_seedworks::ReadRepository<i32, ()>>: Send {}
            trait ICountsAggregateProvider {}
            impl ICountsAggregateProvider for CountsProvider {}
            impl ICountsAggregateProvider for Other {}
            fn scope() { trait CountsProvider {} }
            #[cfg(test)] mod example { trait CountsProvider {} }
            #[test] fn check() { trait ModelRepository {} }
            // trait CountsProvider {}
            const NOTE: &str = "trait EventWriter {}";
            macro_rules! ports { () => { trait ReadRepository {} } }
            ports!();'''
        result = scan({'src/impl.rt': code, 'src/tests.rt': 'trait EventWriter {}',
                       'src/Counts.Domain.Tests/mock.rt': 'trait ReadRepository {}',
                       'src/Counts.IntegrationTests/lib.rt': 'trait CountsProvider {}',
                       'empty.rt': '// ignored', 'generated.rt': '// <auto-generated />\ntrait ReadRepository {}',
                       'test_only.rt': '#![cfg(test)]\ntrait ICountsAggregateProvider {}'})
        self.assertEqual(result['files'], ['src/impl.rt'])
        self.assertEqual(len(result['excluded']), 6)
        self.assertEqual([p['name'] for p in result['ports']], ['ICountsAggregateProvider'])
        self.assertEqual(result['diagnostics'], [])

    def test_no_ports_is_not_a_missing_provider_or_an_implementation_error(self):
        code = (clients.SRC.parents[1] / 'infrastructure/replacements.rt').read_text(encoding='utf-8')
        result = scan({'impl.rt': code})
        self.assertEqual(result['ports'], [])
        self.assertEqual(result['diagnostics'], [])

    def test_platform_warning_does_not_depend_on_file_order(self):
        for name in ('a.rt', 'z.rt'):
            issues = scan({name: 'trait ReadRepository {}', 'b.rt': 'trait CountsReadRepository {}'})['diagnostics']
            self.assertEqual([(i['path'], i['rule']) for i in issues], [(name, 'platform-port')])

    def test_warning_cli(self):
        base = ['--context', 'Counts']
        self.assertEqual(cli(clients.SRC / 'clean', *base, '--deny-warnings')[0], 0)
        for flags, status in [([], 0), (['--deny-warnings'], 1)]:
            code, out, err = cli(clients.SRC, *base, *flags, '--json')
            self.assertEqual((code, err), (status, ''))
            data = json.loads(out)
            self.assertEqual(data, interfaces.analyze(clients.SRC, 'Counts'))
            self.assertEqual({i['severity'] for i in data['diagnostics']}, {'warning'})
            code, out, err = cli(clients.SRC, *base, *flags)
            self.assertEqual((code, err), (status, ''))
            self.assertEqual(out.count('warning QG608:'), 10)
            self.assertIn('duplicates.rt:6:11:', out)
            self.assertIn('clean/ports.rt:5:11', out)

    def test_cli_fails_closed_on_invalid_or_incomplete_input(self):
        with self.assertRaises(SystemExit) as exc:
            cli(clients.SRC, '--json')
        self.assertEqual(exc.exception.code, 2)

        def invalid(root, context='Counts'):
            code, out, err = cli(root, '--context', context, '--json')
            self.assertEqual((code, out), (2, ''))
            self.assertTrue(err)

        for name in ('', '1', 'A.B', 'A|B', 'a*', '../Counts', 'Counts '):
            invalid(clients.SRC, name)
        with TemporaryDirectory() as directory:
            root = Path(directory)
            invalid(root)
            invalid(root / 'missing')
            source = root / 'source.rt'
            source.write_text('/* nothing */', encoding='utf-8')
            invalid(root)
            invalid(source)
            source.write_text('trait ReadRepository {}', encoding='utf-8')
            for content in (b'trait {', b'\xff'):
                (root / 'z.rt').write_bytes(content)
                invalid(root)

    def test_link_or_junction_is_not_silently_skipped(self):
        original = Path.lstat
        for target in (clients.SRC, clients.SRC / 'clean', clients.SRC / 'duplicates.rt'):
            def stat_link(file):
                return SimpleNamespace(st_mode=stat.S_IFLNK) if file == target else original(file)
            with patch.object(Path, 'lstat', stat_link), self.assertRaises(ValueError):
                interfaces.analyze(clients.SRC, 'Counts')


if __name__ == '__main__':
    unittest.main()
