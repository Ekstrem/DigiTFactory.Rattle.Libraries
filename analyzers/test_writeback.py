import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from parity.writeback import SRC, inventory
from . import writeback


PG = Path(__file__).resolve().parents[1] / 'postgres/src'
FLOW = (PG / 'live_flow.rt').read_text(encoding='utf-8')
PROGRAM = (PG / 'liveprogram.rt').read_text(encoding='utf-8')
CLIENTS = SRC.read_text(encoding='utf-8')


class Writeback(unittest.TestCase):
    def test_compiled_clients(self):
        cases = inventory()
        hits = writeback.analyze(CLIENTS.encode(), list(cases))
        expected = [(n, 'QG' + g, int(link.partition('#L')[2])) for n, (gates, kind, link) in cases.items()
                    if kind == 'отказ' for g in gates]
        self.assertEqual(len(cases), 20)
        self.assertEqual(len(expected), 20)
        self.assertEqual([(h['projector'], h['id'], h['line']) for h in hits], expected)
        for h in hits:
            self.assertEqual(h['severity'], 'error')
            self.assertEqual(h['column'], 8)
            self.assertTrue(h['help_uri'].endswith('/04-storage.md#qg-' + h['id'][2:]))
            self.assertTrue(h['formatted'].endswith(' | QG: ' + h['help_uri']))

    def test_live_projectors(self):
        self.assertEqual(writeback.analyze(FLOW.encode(), ['persist_delta']), [])
        for src in (PROGRAM, PROGRAM.replace('view|', 'target|').replace('view.get(event', 'target.get(event')
                    .replace('view.upsert', 'target.upsert'), PROGRAM.replace('version >=', 'version /*comment*/ >=')):
            self.assertEqual(writeback.analyze(src.encode(), handlers=['CountsEventHandler']), [])

    def test_columns_use_the_same_two_writeback_ports(self):
        # Syntax substitutions, not extra compiled examples. Preserve the two
        # actual control flows and vary only the declared store of the projection.
        for store, expected in [('dtf_postgres::columns::ColumnStore', []),
                                ('dtf_postgres::columns::ReadStore', ['QG305', 'QG306']),
                                ('dtf_postgres::read::ColumnStore', ['QG305', 'QG306']),
                                ('other::columns::ColumnStore', ['QG305', 'QG306'])]:
            with self.subTest(store=store):
                imported = f'use {store} as Rows;\n'
                direct = imported + FLOW.replace('target: &mut ReadStore<Snapshot>', 'target: &mut Rows<Snapshot>')
                scoped = imported + PROGRAM.replace('Result<ReadStore<Number>', 'Result<Rows<Number>')
                self.assertEqual([h['id'] for h in writeback.analyze(direct.encode(), ['persist_delta'])], expected)
                self.assertEqual([h['id'] for h in writeback.analyze(scoped.encode(), handlers=['CountsEventHandler'])], expected)

    def test_scoped_mutations(self):
        for before, after, required in [
                ('version >=', 'version >', '305'), ('version >=', 'version ==', '305'),
                ('version >=', '1 /*Version*/ >=', '305'), ('row.version', 'event.version()', '305'),
                ('return Ok(());', 'returnOk(());', '305'), ('return Ok(());', 'Ok(());', '305'),
                ('version != event.version()', 'version != event.command().version', '305'),
                ('version: event.command().version', 'version: event.version()', '305'),
                ('version != event.version()', 'version < event.version()', '305'),
                ('get(event.id()', 'get([3; 16]', '306'), ('view.upsert_if_newer', 'view.upsert', '305'),
                ('view.upsert_if_newer', 'other.upsert_if_newer', '306'),
                ('view.upsert_if_newer', 'let _ = view.upsert_if_newer', '306'),
                ('id: event.id()', 'id: [7; 16]', '306'),
                ('data }, &ct)', 'data }, &Cancellation::new())', '306'),
                ('let data = match', 'view.delete(event.id(), &ct)?; let data = match', '306'),
                ('let data = match', 'let view = other; let data = match', '306'),
                ('get(event.id(), &ct).map_err(backend)', 'get(event.id(), &ct).map_err(|e| backend(e))', '306'),
                ('open_view(&self.policy', 'other(&self.policy', '306'),
                ('::dtf_eventbus::with_scope', 'with_scope', '306')]:
            with self.subTest(before=before, after=after):
                self.assertEqual(PROGRAM.count(before), 1)
                src = PROGRAM.replace(before, after)
                hits = writeback.analyze(src.encode(), handlers=['CountsEventHandler'])
                self.assertIn('QG' + required, [h['id'] for h in hits])
                self.assertEqual(hits[0]['line'], PROGRAM[:PROGRAM.index('fn on_next')].count('\n') + 1)

    def test_delegation_is_not_a_name_test(self):
        call = '::dtf_seedworks::project_delta(target, event, ct, merge_snapshot)'
        for change in ['other::project_delta(target, event, ct, merge_snapshot)', 'Ok(false)',
                       call.replace('ct,', '&Cancellation::new(),'), call.replace('event,', 'another,'),
                       call.replace('merge_snapshot', '|a, b| merge_snapshot(a, b)'),
                       'if false { ' + call + ' } else { Ok(true) }', 'let _ = ' + call + '; Ok(true)']:
            with self.subTest(change=change):
                self.assertEqual(FLOW.count(call), 1)
                self.assertEqual([h['id'] for h in writeback.analyze(FLOW.replace(call, change).encode(),
                                 ['persist_delta'])], ['QG305', 'QG306'])
        for before, after in [('let mut data = previous.unwrap_or_else', 'x.save(other); let mut data = previous.unwrap_or_else'),
                              ('fn merge_snapshot', '#[cfg(test)]\nfn merge_snapshot'),
                              ('fn merge_snapshot', 'fn unexpected'),
                              ('target: &mut ReadStore<Snapshot>', 'target: &mut Another<Snapshot>')]:
            with self.subTest(after=after):
                self.assertTrue(writeback.analyze(FLOW.replace(before, after).encode(), ['persist_delta']))

    def test_fail_closed(self):
        for src, names in [(CLIENTS, []), (CLIENTS, ['missing']), (CLIENTS, ['writeback_alias'] * 2),
                           ('fn invalid(', ['invalid']), ('use foreign::*;\n' + CLIENTS, ['writeback_alias']),
                           (CLIENTS.replace('pub fn writeback_alias', '#[cfg(test)]\npub fn writeback_alias'), ['writeback_alias']),
                           (CLIENTS + '\nuse other as dtf_seedworks;', ['writeback_direct'])]:
            with self.subTest(names=names), self.assertRaises(ValueError):
                writeback.analyze(src.encode(), names)
        with self.assertRaises(ValueError):
            writeback.analyze(PROGRAM.encode(), handlers=['Missing'])

    def test_cli(self):
        for name, code in [('writeback_alias', 0), ('writeback_double', 1), ('absent', 2)]:
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(writeback.main([str(SRC), '--json', '--entry', name]), code)
            if code == 2:
                self.assertFalse(out.getvalue())
                self.assertIn('absent', err.getvalue())
            else:
                result = json.loads(out.getvalue())
                self.assertEqual(result['projectors'], [name])
                self.assertEqual(len(result['diagnostics']), code)
                self.assertFalse(err.getvalue())


if __name__ == '__main__':
    unittest.main()
