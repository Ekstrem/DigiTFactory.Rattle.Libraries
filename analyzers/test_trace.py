"""Independent substitutions on the real Journal sources. No altered sources are compiled."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from . import trace
from .test_dependencies import (_attr, _lines, API, APPLICATION, CONTRACTS, DOMAIN, INTEGRATION,
                                ROOT, SEED, SERVICES, STORAGE)
from .test_reachability import journal_rows


def rows():
    result = journal_rows()
    _attr(result, API)['stringListValue'].extend([DOMAIN, CONTRACTS, SEED])
    _attr(result, STORAGE)['stringListValue'].append('//testing:dtf_testing')
    _attr(result, INTEGRATION)['stringListValue'].extend(
        [API, APPLICATION, DOMAIN, SERVICES, CONTRACTS, STORAGE, SEED, '//testing:dtf_testing'])
    return result


def changed(*edits):
    read = Path.read_bytes

    def substitute(file):
        data = read(file)
        for name, old, new in edits:
            if file.name == name + '.rt':
                if data.count(old.encode()) != 1:
                    raise AssertionError(f'Expected unique {old} in {name}')
                data = data.replace(old.encode(), new.encode())
        return data
    return patch.object(Path, 'read_bytes', substitute)


class TraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.contract = (ROOT / 'trace.json').read_text(encoding='utf-8')
        tests = trace.Trace(ROOT).source('IntegrationTests', 'tests')
        cls.log = ''.join('ok dtf_journal_integration_tests::tests::' + trace.text(trace.field(fn, 'name')) + '\n'
                          for fn in trace.naming.test_functions(tests))

    def run_trace(self, *, graph=None, manifest=None, log=None):
        return trace.analyze(ROOT, _lines(rows() if graph is None else graph),
                             self.contract if manifest is None else manifest, self.log if log is None else log)

    def substitutes(self, cases):
        for rule, file, before, after in cases:
            with self.subTest(file=file, after=after), changed((file, before, after)):
                issue, = self.run_trace()['diagnostics']
                self.assertEqual((issue['id'], issue['severity'], issue['rule']), ('QG601', 'error', rule))
                self.assertTrue(issue['path'].endswith('.rt'))
                self.assertGreater(issue['line'], 0)
                self.assertIn('07-crosscutting.md#qg-601', issue['help_uri'])

    def test_journal_links(self):
        with changed(('IJournal', 'old.candidate', 'old /* not part of the call */ .candidate')):
            report = self.run_trace(graph=list(reversed(rows())))
        self.assertEqual(report['diagnostics'], [])
        self.assertEqual({k: v['values'] for k, v in report['links'].items()}, json.loads(self.contract))
        self.assertEqual(len(report['links']), 13)
        for site in [*report['links'].values(), report['native']]:
            self.assertTrue((ROOT / site['path']).is_file())
            self.assertGreater(site['line'], 0)
        self.assertEqual(report['paths']['journal_services::provider::submit'], trace.CHAIN)
        self.assertTrue(report['native']['test'].endswith('::tests::http_trace_record_delta_to_find_response'))

    def test_routes_and_responses(self):
        self.substitutes([
            ('contract', 'CommandController', '/commands/records/', '/commands/other/'),
            ('command', 'CommandController', 'Method::Post', 'Method::Get'),
            ('contract', 'CommandController', '"1.0.0"', '"1.0.1"'),
            ('contract', 'CommandController', 'Command("records")', 'Command("other")'),
            ('contract', 'QueryController', 'schema: "Filter"', 'schema: "Ignored"'),
            ('contract', 'QueryController', 'uri_name: "records"', 'uri_name: "record"'),
            ('contract', 'QueryController', '/queries/records/', '/commands/records/'),
            ('filter', 'Filter', 'minimum: i32', 'minimum: u32'),
            ('dispatch', 'Program', 'grant != operation', 'grant == operation'),
            ('response', 'Program', r'\"amount\":{}', r'\"count\":{}'),
            ('response', 'Program', r'\"amount\":{},\"version\":{}', r'\"amount\":{1},\"version\":{0}'),
            ('response', 'Program', r'{{\"version\":{}}}', r'{{\"stamp\":{}}}'),
        ])

    def test_typed_request_and_operation(self):
        self.substitutes([
            ('contract', 'Record', 'pub amount: i32', 'pub amount: i64'),
            ('contract', 'Recorded', 'pub version: i64', 'pub version: i32'),
            ('contract', 'Find', 'pub minimum: i32', 'pub minimum: i32, pub extra: i32'),
            ('handler', 'handlers', 'provider.record(input, metadata, ct)', 'provider.record(input, other, ct)'),
            ('port', 'JournalProvider', 'self.listener, input, metadata, ct', 'self.listener, input, other, ct'),
            ('arguments', 'provider', 'metadata, input.amount', 'metadata, input.minimum'),
            ('aggregate', 'IJournal', 'create_instance(amount)', 'create_instance(amount + 1)'),
            ('value-object', 'Amount', 'Self(value)', 'Self(0)'),
            ('value-object', 'Amount', 'self.0', 'self.0 + 1'),
            ('context', 'Amount', 'microservice_version: 1', 'microservice_version: 2'),
        ])

    def test_delta_and_view(self):
        self.substitutes([
            ('delta', 'projection', '"Amount"', '"Count"'),
            ('delta', 'projection', 'None => None', 'None => Some(0)'),
            ('delta', 'projection', 'return Err(FixtureError::InvalidDelta)', 'None'),
            ('delta', 'projection', 'Some(value.value())', 'Some(0)'),
            ('factory', 'projection', 'View::new(project)', 'View::new(ignore)'),
            ('projection', 'projection', 'previous.copied()', 'Some(0)'),
            ('contract', 'AmountDeltaEvent', 'Option<i32>', 'i32'),
            ('row', 'RecordReadModel', 'version: row.version', 'version: 0'),
            ('row', 'RecordReadModel', 'amount: row.data', 'amount: row.data + 1'),
            ('query-handler', 'handlers', 'row.data >= minimum', 'row.data > minimum'),
            ('contracts', 'Found', 'version: row.version', 'version: 0'),
        ])

    def test_consistent_rename_still_needs_contract_review(self):
        with changed(('IJournal', 'with("Amount"', 'with("Count"'), ('projection', '"Amount"', '"Count"'),
                     ('Amount', '"Journal"', '"Other"'), ('JournalContext', '"Journal"', '"Other"')):
            report = self.run_trace()
            self.assertEqual([i['section'] for i in report['diagnostics']], ['context', 'event'])
            self.assertEqual(report['links']['event']['values']['changedVO'], 'Count')

    def test_manifest(self):
        for value in ('{}', 'null', '[]', '{"x":{"y":1}}', '{"x":{"y":"a","y":"b"}}',
                      '{"a":{"b":"test"},"a":{"c":"test"}}', '{"x":{"k":NaN}}'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.run_trace(manifest=value)
        original = json.loads(self.contract)
        for name in original:
            with self.subTest(name=name):
                subset = dict(original)
                subset.pop(name)
                issue, = self.run_trace(manifest=json.dumps(subset))['diagnostics']
                self.assertEqual(issue['section'], name)
        extra, = self.run_trace(manifest=json.dumps(dict(original, extra={'name': 'Forget'})))['diagnostics']
        self.assertEqual(extra['section'], 'extra')

    def test_graph(self):
        for layer, dep in [(API, APPLICATION), (APPLICATION, SERVICES), (SERVICES, DOMAIN), (STORAGE, CONTRACTS),
                           (DOMAIN, SEED), (INTEGRATION, API), (INTEGRATION, STORAGE), (INTEGRATION, '//testing:dtf_testing')]:
            graph = rows()
            _attr(graph, layer)['stringListValue'].remove(dep)
            with self.subTest(layer=layer, dep=dep):
                issue, = self.run_trace(graph=graph)['diagnostics']
                self.assertEqual(issue['rule'], 'graph')
        graph = rows()
        for label in (STORAGE, STORAGE + '.tests'):
            _attr(graph, label, 'root')['stringValue'] = STORAGE.split(':')[0] + ':unused.rt'
        for graph in (graph, [], [*rows(), rows()[0]]):
            with self.assertRaises(ValueError):
                self.run_trace(graph=graph)

    def test_native_evidence(self):
        current, = [line + '\n' for line in self.log.splitlines() if trace.WITNESS in line]
        for log in ('', self.log + current, self.log.replace(current, ''), self.log + current.replace('ok ', 'failed '),
                    self.log.replace(current, current.replace('tests::', 'dummy::')), self.log.replace('ok ', 'skipped ')):
            with self.assertRaises(ValueError):
                self.run_trace(log=log)
        self.substitutes([
            ('witness', 'tests', 'assert_eq!(event, decision);', 'assert_eq!(event, event);'),
            ('witness', 'tests', 'assert_eq!(early.body, prior_body);', '// assert_eq!(early.body, prior_body);'),
            ('witness', 'tests', '(42, 50, 12, 17, None)', '(42, 50, 12, 18, Some(18))'),
            ('witness', 'tests', 'assert_eq!(found.body, prior_body);', 'assert_eq!(found.body, found.body);'),
            ('witness', 'tests', 'assert_eq!(live.inner.rows(), clean.rows());', 'assert!(true);'),
        ])
        with changed(('tests', 'fn ' + trace.WITNESS, '#[ignore] fn ' + trace.WITNESS)), self.assertRaises(ValueError):
            self.run_trace()

    def test_cli(self):
        with TemporaryDirectory() as tmp:
            query, manifest, log = [Path(tmp) / s for s in ('dump', 'manifest', 'log')]
            query.write_text(''.join(_lines(rows())), encoding='utf-8')
            log.write_text(self.log, encoding='utf-8')
            for expected, data in [(0, self.contract), (1, self.contract.replace('"POST"', '"GET"')), (2, '{}')]:
                manifest.write_text(data, encoding='utf-8')
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    status = trace.main([str(ROOT), str(query), '--contract', str(manifest), '--log', str(log), '--json'])
                self.assertEqual(status, expected)
                if expected == 2:
                    self.assertTrue(err.getvalue())
                    self.assertFalse(out.getvalue())
                else:
                    self.assertEqual(len(json.loads(out.getvalue())['diagnostics']), 2 * status)
                    self.assertFalse(err.getvalue())
