import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from . import rebuild


FILE = Path(__file__).resolve().parents[1] / 'postgres/src/live_flow.rt'
FLOW = FILE.read_text(encoding='utf-8')
ENTRY, PROJECTOR, VALUE = 'rebuild_view', 'SnapshotProjector', 'dtf_serialization::Scalar'
CALL = 'rebuild_full(source, ct, || open().map(SnapshotProjector))'
WRITE = 'self.0.upsert_if_newer(row, ct)'
ROW = 'Row { id: entry.id, version: entry.command.version, data: after.values().clone() }'


def hits(source):
    return rebuild.analyze(source.encode(), ENTRY, PROJECTOR, VALUE)


class Rebuild(unittest.TestCase):
    def mutations(self, code, substitutions):
        for before, after in substitutions:
            with self.subTest(after=after):
                self.assertEqual(FLOW.count(before), 1)
                changed = FLOW.replace(before, after)
                issue, = hits(changed)
                self.assertEqual(issue['id'], code)
                self.assertEqual(issue['severity'], 'warning' if code == 'QG308' else 'error')
                self.assertTrue(issue['help_uri'].endswith('04-storage.md#qg-' + code[2:]))
                self.assertIn(issue['help_uri'], issue['formatted'])
                self.assertGreater(issue['column'], 0)
                self.assertGreaterEqual(issue['line'], changed[:changed.index('pub(crate) struct SnapshotProjector')].count('\n') + 1)

    def test_registered_projector(self):
        self.assertEqual(hits(FLOW), [])
        alias = FLOW.replace('EventProjector, RebuildStats, rebuild_full};',
                             'EventProjector as Project, RebuildStats, rebuild_full as start};')
        alias = alias.replace('impl EventProjector<Scalar>', 'impl Project<Scalar>')
        alias = alias.replace('mut open: impl', 'mut fresh: impl').replace(CALL, 'start(source, ct, || fresh().map(SnapshotProjector))')
        self.assertNotEqual(alias, FLOW)
        self.assertEqual(hits(alias), [])
        self.assertEqual(hits(FLOW.replace(ROW, 'Row { version: entry.command /*id*/ .version, data: after.values().clone(), id: entry.id }')), [])
        self.assertEqual([d['id'] for d in rebuild.analyze(FLOW.encode(), ENTRY, PROJECTOR, 'other::Scalar')], ['QG307'])

    def test_source_and_cancellation(self):
        self.mutations('QG307', [(CALL, 'Ok(RebuildStats::default())'), (CALL, 'if false { ' + CALL + ' } else { todo!() }'),
                                 (CALL, CALL.replace('ct,', '&Cancellation::new(),')), (CALL, CALL.replace('source,', 'other,')),
                                 (CALL, 'other::' + CALL), ('impl EventProjector<Scalar>', 'impl foreign::EventProjector<Scalar>'),
                                 ('fn project_from_entry', 'fn project_from_bus'), (WRITE, 'let _ = ' + WRITE + '; Ok(true)')])

    def test_snapshot_and_recorded_version(self):
        self.mutations('QG312', [(ROW, ROW.replace('entry.command.version', value)) for value in (
            '_before.key().version', '_before.key().version + 1', 'event_count(entry.id) + 1', 'entry.command.version - 1')])
        self.mutations('QG308', [(ROW, ROW.replace('entry.id', 'other.id')),
                                 (ROW, ROW.replace('after.', '_before.')), (ROW, ROW.replace('after.values().clone()', 'Values::new()')),
                                 ('source: &mut FullEventStore<Serializer<ScalarCodec>>', 'source: &mut FullEventStore<Custom>')])

    def test_scope_and_write_result(self):
        self.mutations('QG313', [(CALL, CALL.replace('open()', 'cached()')), (CALL, CALL.replace('SnapshotProjector', 'Other')),
                                 (CALL, CALL.replace('|| open().map(SnapshotProjector)', '|| Ok(singleton.clone())')),
                                 (WRITE, 'self.0.upsert(row, ct)'), (WRITE, 'self.0.upsert_if_newer(row, &Cancellation::new())'),
                                 (WRITE, 'Ok(false)'), (WRITE, 'other.upsert_if_newer(row, ct)')])

    def test_cli_and_invalid_inputs(self):
        for text in ('fn broken(', FLOW + '\nuse other::*;', FLOW + '\nuse other as dtf_postgres;',
                     FLOW.replace('fn rebuild_view', '#[cfg(test)]\nfn rebuild_view'), FLOW + '\nfn rebuild_view() {}'):
            with self.subTest(tail=text[-22:]), self.assertRaises(ValueError):
                hits(text)
        with tempfile.TemporaryDirectory() as work:
            module = Path(work) / 'projection.rt'
            for variant, strict, expected in [(FLOW, True, 0), (FLOW.replace(WRITE, 'Ok(false)'), False, 1),
                                              (FLOW.replace(ROW, ROW.replace('after.', '_before.')), False, 0),
                                              (FLOW.replace(ROW, ROW.replace('after.', '_before.')), True, 1), ('', True, 2)]:
                module.write_text(variant, encoding='utf-8')
                args = [str(module), '--entry', ENTRY, '--projector', PROJECTOR, '--value', VALUE, '--json']
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    code = rebuild.main(args + (['--deny-warnings'] if strict else []))
                self.assertEqual(code, expected, err.getvalue())
                if code == 2:
                    self.assertTrue(err.getvalue())
                else:
                    self.assertEqual(json.loads(out.getvalue())['diagnostics'], hits(variant))
