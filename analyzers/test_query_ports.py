"""Compiled clients plus parser-only counterexamples for QG-204/212."""

from collections import Counter
from pathlib import Path
import unittest

from parity import query_ports as clients
from . import query_ports as ports
from .syntax import Source, field, path


JOURNAL = Path(__file__).resolve().parents[1] / 'parity/identity/BC-Journal/src/Journal.Application/handlers.rt'
PREAMBLE = 'use dtf_seedworks::{ReadRepository as View, Cancellation as Token, ModelRepository};\n'


def scan(code, query=True, name='entry'):
    source = Source(code.encode())
    return list(ports.diagnostics(source, source.functions[name], query))


def query(body='v.count(ct)', args='v: &mut dyn View<i32, E>, ct: &Token', prefix=PREAMBLE):
    return scan(prefix + f'pub fn entry<E>({args}) -> Answer {{ {body} }}')


def command(ty, prefix=PREAMBLE):
    return scan(prefix + f'pub fn entry<E>(v: {ty}) {{}}', False)


class Clients(unittest.TestCase):
    def test_exact_inventory_positions_and_unfiltered_diagnostics(self):
        source = Source(clients.SRC.read_bytes())
        inventory = clients.inventory()
        self.assertEqual(Counter((gates, kind) for gates, kind, _ in inventory.values()), {
            (('204',), 'допуск'): 16, (('204',), 'отказ'): 19,
            (('212',), 'допуск'): 5, (('212',), 'отказ'): 9})
        functions = {name: fn for name, fn in source.functions.items() if fn.parent == source.tree.root_node}
        self.assertEqual({'query_port_' + name for name in functions}, set(inventory))
        for key, ((number,), kind, link) in inventory.items():
            name = key.removeprefix('query_port_')
            fn = functions[name]
            with self.subTest(name=name):
                self.assertEqual(path(field(fn, 'name')), name)
                self.assertTrue(link.startswith('query_ports/lib.rt#L'))
                issues = list(ports.diagnostics(source, fn, number == '204'))
                if kind == 'допуск':
                    self.assertEqual(issues, [])
                    continue
                issue, = issues
                self.assertEqual((issue['id'], issue['severity'], issue['operation'], issue['rule']),
                                 ('QG' + number, 'error', name, 'query-read' if number == '204' else 'query-scope'))
                self.assertEqual((issue['line'], issue['column']), (int(link.split('#L')[1]), 8))
                self.assertTrue(issue['help'].endswith('/03-application.md#qg-' + number))
                self.assertEqual(issue['formatted'], issue['message'] + ' | QG: ' + issue['help_uri'])
                self.assertTrue(issue['reasons'])
                self.assertEqual(issue['reasons'], sorted(set(issue['reasons'])))

    def test_journal_command_and_projection_acceptance_and_inverted_roles(self):
        source = Source(JOURNAL.read_bytes())
        for name, role in (('query', True), ('record', False)):
            fn = source.functions[name]
            self.assertEqual(list(ports.diagnostics(source, fn, role)), [])
            issue, = ports.diagnostics(source, fn, not role)
            self.assertEqual(issue['id'], 'QG212' if role else 'QG204')

    def test_journal_filter_preserves_injected_receiver_and_token(self):
        code = JOURNAL.read_text(encoding='utf-8')
        for call, reason in (('unrelated.get(id, ct)', 'receiver'),
                             ('view.get(id, &Cancellation::new())', 'cancellation'),
                             ('injected(view, id, ct)', 'read-result')):
            with self.subTest(call=call):
                issue, = scan(code.replace('view.get(id, ct)', call), name='query')
                self.assertEqual(issue['id'], 'QG204')
                self.assertIn(reason, issue['reasons'])

    def test_identical_method_names_do_not_replace_the_injected_port(self):
        code = clients.SRC.read_text(encoding='utf-8')
        for name in clients.CASES['204', 'допуск']:
            with self.subTest(name=name):
                d, = scan(code.replace('dtf_seedworks', 'facsimile'), name=name)
                self.assertIn('read-port', d['reasons'])
        for name in clients.CASES['212', 'отказ']:
            with self.subTest(name=name):
                hits = scan(code.replace('dtf_seedworks', 'facsimile'), False, name)
                self.assertEqual(len(hits), int(name == 'command_old'))


class QueryRead(unittest.TestCase):
    def test_queryable_capabilities_belong_to_the_actual_receiver(self):
        prefix = PREAMBLE + 'use dtf_seedworks::QueryableReadRepository as Search;'
        args = 'v: &mut dyn View<i32,E>, s: &mut dyn Search<i32,E>, ct: &Token'
        for body in ('s.get(id,ct)', 'View::count(s,ct)', 's.page(p,ct)', 's.count_matching(f,ct)',
                     'Search::select(s,q,ct)', 'let view = &mut *s; view.select(q,ct)'):
            with self.subTest(body=body):
                self.assertEqual(query(body, args, prefix), [])
        for body in ('v.count_matching(f,ct)', 'v.select(q,ct)', 'let view = v; view.select(q,ct)',
                     'Search::select(v,q,ct)', 'View::select(s,q,ct)', 'other::Search::select(s,q,ct)',
                     's.select(q,other)', 's.select(q)', 's.count_matching(f,ct,ct)'):
            with self.subTest(body=body):
                issue, = query(body, args, prefix)
                self.assertEqual(issue['id'], 'QG204')
        self.assertEqual(query('v.select(q,ct)', 'v:&mut dyn QueryableReadRepository<i32,E>,ct:&Cancellation',
                               'use dtf_seedworks::*;'), [])

    def test_live_query_preserves_the_port_and_both_tokens(self):
        code = (clients.SRC.parents[2] / 'postgres/src/live_query.rt').read_text(encoding='utf-8')
        self.assertEqual(scan(code, name='search'), [])
        for call in ('view.select(query, ct)', 'view.count_matching(&query.filter, ct)'):
            self.assertEqual(code.count(call), 1)
            for value, reason in ((call.replace('view.', 'other.'), 'receiver'),
                                  (call.replace(', ct)', ', other)'), 'cancellation')):
                with self.subTest(value=value):
                    issue, = scan(code.replace(call, value), name='search')
                    self.assertIn(reason, issue['reasons'])

    def test_ufcs_generic_bounds_and_local_aliases(self):
        for receiver in ('view.count(ct)', 'View::count(view, ct)', 'Read::count(view, ct)',
                         '<Read as View<i32, E>>::count(view, ct)',
                         'dtf_seedworks::ReadRepository::count(&mut *view, &*ct)'):
            code = (PREAMBLE + 'pub fn entry<E,Read>(view: &mut Read, ct:&Token) -> Output '
                    'where Read: Send, Read: View<i32, E> { ' + receiver + ' }')
            with self.subTest(receiver=receiver):
                self.assertEqual(scan(code), [])
        self.assertEqual(query('let rows = &mut *v; let again = rows; let token = &*ct; '
                               'let result = again.count(token); return result;'), [])
        self.assertEqual(query('<dyn View<i32,E>>::count(v,ct)'), [])
        self.assertEqual(query('v.count(ct)', 'v: &mut dyn ReadRepository<i32,E>, ct: &Cancellation',
                               'use dtf_seedworks::*;'), [])
        self.assertEqual(query(prefix='use dtf_seedworks as sw; use sw::{ReadRepository as View, Cancellation as Token};'), [])
        self.assertEqual(query(prefix='use dtf_seedworks as sw; use sw::*; type Token = sw::Cancellation; '
                                      'use ReadRepository as View;'), [])

    def test_both_columns_of_a_query_tuple_are_checked(self):
        self.assertEqual(query('Ok((v.get(id, ct)?, v.count(ct)?))'), [])
        for body, reason in (('Ok((v.get(id, ct)?, v.count(&Token::new())?))', 'cancellation'),
                             ('Ok((v.get(id, ct)?, other.count(ct)?))', 'receiver'),
                             ('Ok((v.get(id, ct)?, aggregate.submit()?))', 'other-call')):
            with self.subTest(body=body):
                self.assertIn(reason, query(body)[0]['reasons'])

    def test_no_result_from_a_closure_macro_nested_function_or_ignored_read(self):
        for body in ('let f = || v.count(ct); Ok(0)', 'read!(v.count(ct))', 'let f = async { v.count(ct) }; Ok(0)',
                     'fn helper() { v.count(ct); } Ok(0)', 'let _ = v.count(ct); Ok(2)',
                     'Ok(0)', 'v.count(ct);', 'return helper(v.count(ct));', 'if flag { v.count(ct) } else { Ok(0) }',
                     'let mut n = v.count(ct); n = Ok(0); n', 'v.count(ct, ct)', 'v.get(ct)', 'v.fetch(ct)'):
            with self.subTest(body=body):
                self.assertIn('read-result', query(body)[0]['reasons'])

    def test_read_cannot_mask_another_operation(self):
        for body in ('let _ = other.history(id, ct)?; v.count(ct)',
                     'let _ = dtf_seedworks::load(repo, id, version, ct)?; v.count(ct)',
                     'let _ = Aggregate::create(); v.count(ct)', 'other.save(e)?; v.count(ct)',
                     'fn unused() {} v.count(ct)', 'v.get(id, ct)?.filter(|r| check(r))',
                     'let _ = write!(); v.count(ct)', 'return Err(0); v.count(ct)', 'v.count(ct).map(adapt)',
                     'let _r = { return fallback; }; v.count(ct)', 'let _r = possible_error?; v.count(ct)'):
            with self.subTest(body=body):
                d, = query(body)
                self.assertEqual(d['id'], 'QG204')

    def test_direct_and_wrapped_write_model_and_legacy_ports(self):
        for typ, name in (('dyn ModelRepository<X,E>', 'ModelRepository'),
                          ('Option<&mut dyn dtf_seedworks::ReadModelStore<i32,E>>', 'ReadModelStore'),
                          ('impl dtf_seedworks::EventWriter<X,E>', 'EventWriter'),
                          ('dtf_seedworks::Model<X>', 'Model'), ('dtf_eventbus::CommandQueue<X,E>', 'CommandQueue'),
                          ('std::sync::Arc<dtf_eventbus::registry::Registry<X,E>>', 'Registry'),
                          ('dtf_eventbus::AggregateProvider<X,E>', 'AggregateProvider'),
                          ('dyn IOrderAggregate', 'IOrderAggregate'), ('model::IQueryRepository', 'IQueryRepository'),
                          ('IOrderQueryRepository', 'IOrderQueryRepository'), ('IEventStoreRepository', 'IEventStoreRepository'),
                          ('IAnemicModelRepository', 'IAnemicModelRepository')):
            with self.subTest(ty=typ):
                d, = query(args='v: &mut dyn View<i32,E>, ct: &Token, other: &' + typ)
                self.assertEqual([x.rpartition('::')[2] for x in d['reasons']], [name])

    def test_concrete_postgres_views_are_not_query_ports(self):
        for real in ('dtf_postgres::columns::ColumnStore', 'dtf_postgres::read::ReadStore', 'dtf_postgres::read::RetainedStore'):
            imports = PREAMBLE + f'use {real} as Table; type Wrapped = Option<Box<Table<C>>>;\n'
            for typ in (real + '<C>', 'Box<Table<C>>', 'Wrapped'):
                with self.subTest(real=real, typ=typ):
                    # A second, valid reader does not legitimize a writable dependency.
                    hit, = query(args='v: &mut dyn View<i32,E>, ct: &Token, extra: &' + typ, prefix=imports)
                    self.assertEqual((hit['id'], hit['reasons']), ('QG204', [real]))
                    hit, = command(typ, imports)
                    self.assertEqual((hit['id'], hit['reasons']), ('QG212', [real]))
            hit, = query(args='v: &mut Table<C>, ct: &Token', prefix=imports)
            self.assertIn('read-port', hit['reasons'])
            self.assertIn(real, hit['reasons'])
        for wrong in ('dtf_postgres::columns::ReadStore', 'dtf_postgres::read::ColumnStore',
                      'other::columns::ColumnStore', 'crate::dtf_postgres::columns::ColumnStore'):
            self.assertEqual(command(wrong + '<C>'), [])
            self.assertEqual(query(args=f'v: &mut dyn View<i32,E>, ct: &Token, other: &{wrong}<C>'), [])

    def test_fakes_do_not_become_real_ports_by_spelling_or_import(self):
        args = 'v: &mut dyn ReadRepository<i32,E>, ct: &dtf_seedworks::Cancellation'
        for prefix in ('trait ReadRepository {}', 'use dtf_seedworks::*; trait ReadRepository {}',
                       'use crate::dtf_seedworks::ReadRepository;', 'use fake::ReadRepository;',
                       'use fake as dtf_seedworks; use dtf_seedworks::ReadRepository;',
                       'mod dtf_seedworks { pub trait ReadRepository {} } use dtf_seedworks::ReadRepository;'):
            with self.subTest(prefix=prefix):
                self.assertIn('read-port', query(args=args, prefix=prefix)[0]['reasons'])
        self.assertIn('read-port', scan(PREAMBLE + 'fn entry<View>(v:&mut View, ct:&Token) { v.count(ct) }')[0]['reasons'])

    def test_alias_or_bound_must_resolve_to_the_original_parameter(self):
        for body, reason in (('let p = another; p.count(ct)', 'receiver'),
                             ('let v = fake; v.count(ct)', 'receiver'),
                             ('let ct = injected2; v.count(ct)', 'cancellation'),
                             ('let mut c = ct; v.count(c)', 'cancellation'),
                             ('let mut port = v; port.count(ct)', 'receiver')):
            with self.subTest(body=body):
                self.assertIn(reason, query(body)[0]['reasons'])
        self.assertIn('cancellation', query(args='v: &mut dyn View<i32,E>, ct:&Token, other:&Token')[0]['reasons'])


class Scope(unittest.TestCase):
    def test_nested_alias_bounds_and_supertrait_count_as_injection(self):
        for code in ('type A = dyn View<i32, ()>; type B = A; fn entry(_: &B) {}',
                     'fn entry<R>(_: &Mutex<R>) where R: ModelRepository<i32,E> + View<i32,E> {}',
                     'fn entry<R: View<i32,E>>(_: (R, i32)) {}',
                     'trait ReadSide: View<i32,E> {} fn entry(_: &dyn ReadSide) {}',
                     'trait ReadSide where Self: View<i32,E> {} fn entry(_: &dyn ReadSide) {}',
                     'fn entry(_: Box<dyn View<i32,E> + Send>) {}'):
            with self.subTest(code=code):
                d, = scan(PREAMBLE + code, False)
                self.assertEqual((d['id'], d['reasons']), ('QG212', [ports.READ]))

    def test_exact_old_name_but_not_model_history_or_foreign_port(self):
        for ty in ('&IQueryRepository', 'Box<old::IQueryRepository<X,Y>>', 'Option<&mut old::IQueryRepository>'):
            with self.subTest(ty=ty):
                self.assertEqual(command(ty)[0]['id'], 'QG212')
        for ty in ('&IReadRepository', '&IQueryRepositoryDto', '&IOrderQueryRepository', '&dyn ModelRepository<X,E>',
                   '&foreign::ReadRepository', '&dyn dtf_seedworks::ReadModelStore<i32,E>'):
            with self.subTest(ty=ty):
                self.assertEqual(command(ty), [])
        self.assertEqual(scan(PREAMBLE + 'fn entry<R: View<i32,E>>(_: i32) -> R { todo!() }', False), [])


if __name__ == '__main__':
    unittest.main()
