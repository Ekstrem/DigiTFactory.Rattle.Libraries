"""QG-301/302: compiled clients, real wiring and independent syntax mutations."""

from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import unittest

from parity import stores as clients
from . import infrastructure, stores
from .syntax import Source


LIVE = Path(__file__).resolve().parents[1] / 'postgres/src/liveprogram.rt'
POLICY = 'dtf_postgres::connect::ConnectPolicy'
EVENT = 'p.event_store(url, "Events", codec, token)'
READ = 'p.read_store(url, "MV", "Rows", "Data", Shape, token)'
COLUMNS = 'p.column_store(url, "MV", "Rows", Shape, token)'
DIRECT = 'Table::new(client, "MV", "Rows", Shape)'
IMPORTS = '''use dtf_postgres::connect::ConnectPolicy as Session;
use dtf_seedworks::{Cancellation, ReadRepository, EventWriter};
'''


def module(event=EVENT, read=READ, imports=IMPORTS):
    # These mutations are syntax controls, not additional compiled clients.
    return (imports + '''
fn write(p: &Session, url: &str, codec: Codec, token: &Cancellation) -> Output { ''' + event + ''' }
fn query(p: &Session, url: &str, token: &Cancellation) -> Output { ''' + read + ''' }
''').encode()


def issues(data):
    return [(x['id'], x['function']) for x in stores.analyze(data, ['write'], ['query'])['diagnostics']]


def cli(file, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = stores.main([str(file), *args])
    return code, out.getvalue(), err.getvalue()


class Stores(unittest.TestCase):
    def test_compiled_clients(self):
        cases = clients.inventory()
        self.assertEqual(Counter((gate, kind) for (gate,), kind, _ in cases.values()), {
            ('301', 'допуск'): 8, ('301', 'отказ'): 9, ('302', 'допуск'): 6, ('302', 'отказ'): 9})
        groups = [[n for n, (g, _, _) in cases.items() if g == (gate,)] for gate in ('301', '302')]
        source = clients.SRC.read_bytes()
        report = stores.analyze(source, *groups)
        self.assertEqual(report['bindings'], {
            'store_event_open': POLICY + '::event_store', 'store_event_dispatch': POLICY + '::event_store',
            'store_event_full': 'dtf_postgres::event::FullEventStore::new',
            'store_event_fold': 'dtf_postgres::event::FullEventStore::with_rehydrator',
            'store_event_fold_write': 'dtf_postgres::event::FullEventStore::with_rehydrator',
            'store_event_state': 'dtf_postgres::strategy::StateStore::new',
            'store_event_snapshot': 'dtf_postgres::strategy::SnapshotStore::new',
            'store_event_once': 'dtf_postgres::once::OnceStore::new',
            'store_read_open': POLICY + '::read_store', 'store_read_get': POLICY + '::read_store',
            'store_read_direct': 'dtf_postgres::read::ReadStore::new',
            'store_read_retained': 'dtf_postgres::read::RetainedStore::new',
            'store_read_columns_open': POLICY + '::column_store',
            'store_read_columns_direct': 'dtf_postgres::columns::ColumnStore::new',
        })
        self.assertEqual(set(report['bindings']), {n for n, (_, kind, _) in cases.items() if kind == 'допуск'})
        self.assertEqual([(h['function'], h['id']) for h in report['diagnostics']],
                         [(n, 'QG' + gate) for n, ((gate,), kind, _) in cases.items() if kind == 'отказ'])
        for hit in report['diagnostics']:
            (gate,), _, link = cases[hit['function']]
            self.assertEqual((hit['rule'], hit['severity']), ('binding', 'error'))
            self.assertTrue(hit['help_uri'].endswith('/04-storage.md#qg-' + gate))
            self.assertTrue(hit['formatted'].endswith(' | QG: ' + hit['help_uri']))
            self.assertEqual(link, f"stores/src/lib.rt#L{hit['line']}")
            self.assertEqual(hit['column'], len('pub fn ') + 1)

    def test_custom_reader_needs_platform_factory_and_actual_writer(self):
        imports = IMPORTS + 'use dtf_postgres::event::FullEventStore as Log;\n'
        constructor = 'Log::with_rehydrator(log, encode, fold)'
        good = 'let mut repo = ' + constructor + '?; EventWriter::save(&mut repo, event)'
        self.assertEqual(issues(module(good, imports=imports)), [])
        for bad in (good.replace('Log::', 'Other::'), good.replace('encode, ', ''), good.replace('?', ''),
                    good.replace('&mut repo', '&mut foreign'), 'let other = ' + constructor + '?; ' + good):
            with self.subTest(bad=bad):
                self.assertEqual(issues(module(bad, imports=imports)), [('QG301', 'write')])

    def test_live_program(self):
        data = LIVE.read_bytes()
        report = stores.analyze(data, ['deliver'], ['open_view'])
        self.assertEqual(report['diagnostics'], [])
        self.assertEqual(report['bindings'], {'deliver': POLICY + '::event_store', 'open_view': POLICY + '::read_store'})
        for before, after, ids in (
                (b'&mut store, &mut handler', b'&mut other, &mut handler', ['QG301']),
                (b'&mut store, &mut handler', b'&mut handler, &mut store', ['QG301']),
                (b'::dtf_eventbus::publish_projected', b'::shadow::publish_projected', ['QG301']),
                (b'policy.read_store', b'fake.read_store', ['QG302']),
                (b'policy.read_store', b'return alternate(); policy.read_store', ['QG302']),
                (b'dtf_postgres::connect', b'foreign::connect', ['QG301', 'QG302'])):
            with self.subTest(before=before, after=after):
                self.assertIn(before, data)
                hits = stores.analyze(data.replace(before, after), ['deliver'], ['open_view'])['diagnostics']
                self.assertEqual([x['id'] for x in hits], ids)

    def test_platform_alias_and_value_preserving_paths(self):
        self.assertEqual(issues(module()), [])
        self.assertEqual(issues(module(f'let opened = {EVENT}?; return Ok(opened);',
                                       f'let mut mv = {READ}?; ReadRepository::get(&mut mv, id, token)')), [])
        self.assertEqual(issues(module('let mut log = ' + EVENT + '?; log.save(event)',
                                       'let mut mv = ' + READ + '?; mv.page(page, token).map_err(error)')), [])
        aliased = module(imports=IMPORTS.replace('dtf_postgres::connect::ConnectPolicy as Session',
                                                '::dtf_postgres::connect as pg')).replace(b'&Session', b'&pg::ConnectPolicy')
        self.assertEqual(issues(aliased), [])

    def test_queryable_operations_require_the_opened_store_and_extended_port(self):
        imports = IMPORTS + 'use dtf_seedworks::QueryableReadRepository as Search;\n'
        opening = f'let mut mv = {READ}?; '
        for method, arg in [('select', '&query'), ('count_matching', '&filter')]:
            call = f'mv.{method}({arg}, token)'
            for expr in (call, f'Search::{method}(&mut mv, {arg}, token)',
                         f'::dtf_seedworks::QueryableReadRepository::{method}(&mut mv, {arg}, token).map_err(error)'):
                with self.subTest(expr=expr):
                    result = stores.analyze(module(read=opening + expr, imports=imports), ['write'], ['query'])
                    self.assertEqual(result['diagnostics'], [])
                    self.assertEqual(result['bindings']['query'], POLICY + '::read_store')
            for expr, scope in ((call, IMPORTS), (call, imports.replace('dtf_seedworks::Queryable', 'other::Queryable')),
                                (f'ReadRepository::{method}(&mut mv, {arg}, token)', imports),
                                (f'Search::{method}(&mut other, {arg}, token)', imports),
                                (f'other.{method}({arg}, token)', imports), (f'mv.{method}(token)', imports),
                                (f'mv.{method}({arg}, extra, token)', imports), (f'let _ = {call}; other', imports)):
                with self.subTest(expr=expr, scope=scope):
                    self.assertEqual(issues(module(read=opening + expr, imports=scope)), [('QG302', 'query')])

    def test_crud_is_neither_a_view_nor_an_event_store(self):
        imports = IMPORTS + 'use dtf_postgres::crud::Crud as SessionDb;\n'
        factory = 'SessionDb::new(client, "App", "Models", codec)'
        self.assertEqual(issues(module(event=factory, read=factory, imports=imports)),
                         [('QG301', 'write'), ('QG302', 'query')])
        # A matching method name/arity on a different port is not a storage binding.
        aliases = IMPORTS.replace('ReadRepository, EventWriter',
                                 'QueryRepository as ReadRepository, UnitOfWork as EventWriter')
        for read in ('mv.count(token)', 'mv.get(None, token)', 'ReadRepository::count(&mut mv, token)'):
            with self.subTest(read=read):
                self.assertEqual(issues(module(f'let mut db = {EVENT}?; db.save(token)',
                                               f'let mut mv = {READ}?; {read}', aliases)),
                                 [('QG301', 'write'), ('QG302', 'query')])
        # Existing names are reserved separately by QG106, not the *ReadRepository rule.
        self.assertEqual(issues(module() + b'struct QueryRepository; struct CommandRepository; struct Crud;'), [])

    def test_column_operations_use_one_library_store(self):
        imports = (IMPORTS + 'use dtf_postgres::columns::ColumnStore as Table;\n'
                   'use dtf_seedworks::{ReadModelStore, QueryableReadRepository};\n')
        constructors = [(COLUMNS, POLICY + '::column_store'),
                        (COLUMNS.replace('p.column_store(', 'Session::column_store(p, '), POLICY + '::column_store'),
                        (DIRECT, 'dtf_postgres::columns::ColumnStore::new')]
        for opening, expected in constructors:
            bodies = [opening, 'let view = ' + opening + '?; Ok(view)']
            prefix = f'let mut mv = {opening}?; '
            for port, method, args in [('ReadRepository', 'get', 'id, token'), ('ReadRepository', 'page', 'page, token'),
                                       ('ReadRepository', 'count', 'token'), ('QueryableReadRepository', 'select', 'q, token'),
                                       ('QueryableReadRepository', 'count_matching', 'f, token'),
                                       ('ReadModelStore', 'upsert', 'row, token'),
                                       ('ReadModelStore', 'upsert_if_newer', 'row, token'), ('ReadModelStore', 'delete', 'id, token')]:
                bodies.extend([prefix + f'mv.{method}({args})', prefix + f'{port}::{method}(&mut mv, {args})'])
                for bad in [prefix + f'other.{method}({args})', prefix + f'{port}::{method}(&mut other, {args})',
                            prefix + f'mv.{method}({args}, extra)']:
                    with self.subTest(bad=bad):
                        self.assertEqual(issues(module(read=bad, imports=imports)), [('QG302', 'query')])
            for body in bodies:
                with self.subTest(body=body):
                    result = stores.analyze(module(read=body, imports=imports), ['write'], ['query'])
                    self.assertEqual(result['diagnostics'], [])
                    self.assertEqual(result['bindings']['query'], expected)

    def test_column_factories_reject_substitutions(self):
        imports = IMPORTS + 'use dtf_postgres::columns::ColumnStore as Table;\nuse dtf_seedworks::ReadModelStore;\n'
        for body in [COLUMNS.replace('p.', 'other.'), COLUMNS.replace('url', '"url"'),
                     COLUMNS.replace('token', 'replacement'), COLUMNS.replace('Shape, ', ''),
                     COLUMNS.replace('Shape', '"Field", Shape'), COLUMNS.replace('p.', 'other::'),
                     COLUMNS.replace('p.column_store(', 'Session::column_store(other, '),
                     COLUMNS.replace('column_store', 'read_store'), DIRECT.replace('"Rows", ', ''),
                     DIRECT.replace('Shape', '"Field", Shape'), DIRECT.replace('Table', 'dtf_postgres::columns::ReadStore'),
                     DIRECT.replace('Table', 'dtf_postgres::read::ColumnStore'),
                     f'let unused = {DIRECT}?; {COLUMNS}', f'let unused = {COLUMNS}?; {READ}',
                     f'let unused = {COLUMNS}?; Ok(other)', f'let mv = {COLUMNS}; mv.delete(id, token)',
                     f'let mut mv = {DIRECT}?; ReadRepository::delete(&mut mv, id, token)',
                     'let mut mv = dtf_postgres::read::RetainedStore::new(db, s, t, f, codec)?; mv.delete(id, token)']:
            with self.subTest(body=body):
                self.assertEqual(issues(module(read=body, imports=imports)), [('QG302', 'query')])
        for wrong in ('other::columns::ColumnStore', 'dtf_postgres::columns::ReadStore', 'dtf_postgres::read::ColumnStore'):
            self.assertEqual(issues(module(read=DIRECT, imports=imports.replace('dtf_postgres::columns::ColumnStore', wrong))),
                             [('QG302', 'query')])
        for body in (COLUMNS, DIRECT):
            self.assertEqual(issues(module(event=body, imports=imports)), [('QG301', 'write')])

    def test_generic_column_codec_must_not_shadow_the_library_or_be_replaced(self):
        source = clients.SRC.read_bytes()
        names = ['store_read_columns_open', 'store_read_columns_direct']
        for data in [source, source.replace(b'C: ColumnCodec', b'C: ::dtf_postgres::columns::ColumnCodec'),
                     source.replace(b'ColumnCodec, ColumnStore', b'ColumnCodec as Layout, ColumnStore')
                     .replace(b'C: ColumnCodec', b'C: Layout')]:
            self.assertEqual(stores.analyze(data, ['store_event_open'], names)['diagnostics'], [])
        for before, after in [(b'C: ColumnCodec', b'C: other::ColumnCodec'), (b'C: ColumnCodec', b'C'),
                              (b'C: ColumnCodec', b'C: ColumnCodec, T'), (b'codec: C,', b'codec: &C,'),
                              (b'"Details", codec', b'"Details", substitute(codec)')]:
            with self.subTest(change=after):
                hits = stores.analyze(source.replace(before, after), ['store_event_open'], names)['diagnostics']
                self.assertEqual([(h['id'], h['function']) for h in hits], [('QG302', name) for name in names])
        for shadow in (b'Columns', b'Policy', b'dtf_postgres'):
            altered = source.replace(b'C: ColumnCodec', shadow + b': ColumnCodec').replace(b'codec: C,', b'codec: ' + shadow + b',')
            self.assertEqual(len(stores.analyze(altered, ['store_event_open'], names)['diagnostics']), 2)
        # Fix only the policy owner and the delete receiver in the two negative clients.
        fixed = source.replace(b'policy: &Other', b'policy: &Policy').replace(b'delete(&mut other', b'delete(&mut _unused')
        fixed = fixed.replace(b'let _unused = Columns::new', b'let mut _unused = Columns::new')
        self.assertEqual(stores.analyze(fixed, ['store_event_open'],
                         ['store_read_columns_foreign', 'store_read_columns_substitute'])['diagnostics'], [])

    def test_wrong_owner_or_method_is_not_a_factory(self):
        for data in (module(imports=IMPORTS.replace('dtf_postgres', 'other')),
                     module(imports=IMPORTS.replace('dtf_postgres', 'crate::dtf_postgres')),
                     module(imports=IMPORTS.replace('use dtf_postgres::connect::ConnectPolicy as Session;', 'struct Session;')),
                     module(imports=IMPORTS.replace('dtf_seedworks', 'other')),
                     module().replace(b'url: &str', b'url: Custom'),
                     module().replace(b'p: &Session', b'p: &Foreign')):
            with self.subTest(module=data):
                self.assertEqual(issues(data), [('QG301', 'write'), ('QG302', 'query')])
        data = clients.SRC.read_bytes().replace(b'dtf_postgres::event::', b'other::event::')
        hits = stores.analyze(data, ['store_event_full'], ['store_read_open'])['diagnostics']
        self.assertEqual([h['id'] for h in hits], ['QG301'])
        self.assertEqual(issues(module(EVENT.replace(', token', ''), READ.replace('token', 'replacement'))),
                         [('QG301', 'write'), ('QG302', 'query')])

    def test_no_hidden_or_substituted_store(self):
        for body in (f'let discarded = {EVENT}; {EVENT}', f'let lazy = || {EVENT}; other',
                     f'Ok(p).{EVENT[2:]}', f'let x: &dyn Foreign = p; x.{EVENT[2:]}', f'fake.Ok({EVENT})',
                     f'let value = {EVENT}; value.save(event)', f'let value = {EVENT}?; value.map_err(f)',
                     f'if disabled {{return other;}} {EVENT}', f'let value = {EVENT}?; Ok(other)',
                     f'let mut log = {EVENT}?; log = other; Ok(log)', f'let log = {EVENT}?; send(log, other)',
                     f'{EVENT}.map(|_| other)', f'{EVENT}.or_else(|_| other)', f'{EVENT}.unwrap_or(other)',
                     f'let log = {EVENT}?; Ok(change(log))', f'let log = {EVENT}?; Ok({{ log }})',
                     f'let mut log = {EVENT}?; let previous = swap(&mut log); log.save(event)',
                     f'let mut log = {EVENT}?; other.save(&mut log)', f'/* {EVENT} */ other',
                     f'fake!({EVENT})', f'let Ok = change; Ok({EVENT}?)'):
            with self.subTest(body=body):
                self.assertEqual(issues(module(body)), [('QG301', 'write')])
        read = f'let mut mv = {READ}?; mv.get(id, token)'
        self.assertEqual(issues(module(read=read, imports=IMPORTS.replace('ReadRepository,', ''))), [('QG302', 'query')])

    def test_original_declaration_names_are_separate_from_qg106(self):
        data = module() + b'''struct CommandDbContext; struct OrderReadRepository; struct IReadRepository;
struct OrderCommandDbContext; struct CommandDbContextBase; struct OrderReadrepository;
struct Other; impl dtf_seedworks::EventWriter<Payload, Error> for Other {}'''
        report = stores.analyze(data, ['write'], ['query'])
        self.assertEqual([(d['id'], d['rule'], d['declaration']) for d in report['diagnostics']], [
            ('QG301', 'declaration', 'CommandDbContext'), ('QG302', 'declaration', 'OrderReadRepository'),
            ('QG302', 'declaration', 'IReadRepository')])
        self.assertEqual(len(report['bindings']), 2)
        infra = list(infrastructure.diagnostics(Source(data), Path('Storage.rt')))
        self.assertIn(('QG106', 'implementation', 'EventWriter'), [(d['id'], d['kind'], d['rule']) for d in infra])

    def test_ambiguous_or_incomplete_input_is_not_a_pass(self):
        for events, reads in [([], ['query']), (['write'], []), (['write'], ['write']), (['write', 'write'], ['query']),
                              (['missing'], ['query']), (['mod::write'], ['query']), ('write', ['query'])]:
            with self.subTest(events=events, reads=reads), self.assertRaises(ValueError):
                stores.analyze(module(), events, reads)
        for data in (b'\xff', b'fn broken {', b'// <auto-generated>\n' + module(), b'use other::*;\n' + module(),
                     b'mod dtf_postgres {}\n' + module(), b'use other as dtf_eventbus;\n' + module(),
                     module() + b'fn write() {}', module() + b'fn Ok() {}',
                     module().replace(b'fn query', b'#[cfg(test)] fn query')):
            with self.subTest(data=data), self.assertRaises(ValueError):
                stores.analyze(data, ['write'], ['query'])

    def test_cli(self):
        good = ('--event', 'deliver', '--read', 'open_view')
        status, out, err = cli(LIVE, *good, '--json')
        self.assertEqual((status, err), (0, ''))
        self.assertEqual(json.loads(out)['bindings']['deliver'], POLICY + '::event_store')
        status, out, err = cli(clients.SRC, '--event', 'store_event_open', '--event', 'store_event_shadow',
                               '--read', 'store_read_foreign', '--json')
        self.assertEqual((status, err), (1, ''))
        self.assertEqual([d['id'] for d in json.loads(out)['diagnostics']], ['QG301', 'QG302'])
        status, out, err = cli(LIVE, '--event', 'open_view', '--read', 'deliver')
        self.assertEqual((status, err), (1, ''))
        self.assertIn('error QG301:', out)
        self.assertIn('error QG302:', out)
        for name, args in [(LIVE, (*good, '--event', 'missing')), (LIVE, (*good, '--read', 'open_view')),
                           (LIVE.parent, good), (Path(__file__), good)]:
            with self.subTest(name=name, args=args):
                status, out, err = cli(name, *args, '--json')
                self.assertEqual((status, out), (2, ''))
                self.assertTrue(err)


if __name__ == '__main__':
    unittest.main()
