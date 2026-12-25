"""Exercise the QG-108 graph independently of the actual Bazel query run in CI."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from parity.reachability import CASES, ENTRIES, SRC, inventory
from . import reachability as graph
from .test_dependencies import (_synthetic, _lines, _attr, ROOT, API, SERVICES, APPLICATION)


START = 'journal_api::Api::handle'
JOURNAL = ['journal_api::Program::Program::handle', 'journal_api::Program::Program::dispatch',
           'journal_api::CommandController::CommandController::post', 'journal_application::record',
           'journal_services::JournalProvider::record', 'journal_services::provider::submit']
CONSTRUCTOR = 'journal_services::JournalProvider::new'


def journal_rows():
    rows = _synthetic()
    _attr(rows, API)['stringListValue'].extend([APPLICATION, SERVICES])
    _attr(rows, APPLICATION)['stringListValue'].append(SERVICES)
    return rows


def clients():
    return graph.Graph([
        graph.Crate('reach_api', 'Api', SRC / 'api.rt', frozenset({'reach_application'})),
        graph.Crate('reach_application', 'Application', SRC / 'application.rt', frozenset({'reach_services'})),
        graph.Crate('reach_services', 'DomainServices', SRC / 'services.rt', frozenset()),
    ])


def changed(file, before, replacement):
    original = Path.read_bytes
    def read(src):
        data = original(src)
        if src.name == file:
            if data.count(before.encode()) != 1:
                raise AssertionError('Substitution no longer unique: ' + before)
            return data.replace(before.encode(), replacement.encode())
        return data
    return patch.object(Path, 'read_bytes', read)


class Reachability(unittest.TestCase):
    def journal(self, rows=None, entries=(START,)):
        return graph.analyze(ROOT, _lines(rows if rows is not None else journal_rows()), entries)

    def test_multifile_journal_reaches_provider_only_through_command_branch(self):
        report = self.journal()
        self.assertEqual(report, {'entries': JOURNAL[:1], 'paths': {JOURNAL[-1]: JOURNAL, JOURNAL[-2]: JOURNAL[:-1],
                          CONSTRUCTOR: JOURNAL[:3] + [CONSTRUCTOR]}, 'diagnostics': [], 'gaps': []})
        for name in ('journal_api::Api::new', 'journal_api::Read::post', 'journal_api::routes'):
            report = self.journal(entries=[name])
            self.assertEqual((report['paths'], report['gaps']), ({}, []))
            self.assertCountEqual([d['symbol'] for d in report['diagnostics']], [*JOURNAL[-2:], CONSTRUCTOR])
            issue, = (d for d in report['diagnostics'] if d['symbol'] == JOURNAL[-1])
            self.assertEqual((issue['id'], issue['severity'], issue['symbol'], issue['line'], issue['column']),
                             ('QG108', 'warning', JOURNAL[-1], 6, 8))
            self.assertIn('02-domainservices.md#qg-108', issue['help_uri'])
            self.assertEqual(issue['path'], 'src/Journal.DomainServices/provider.rt')

    def test_dead_cycles_unrelated_methods_cfg_test_and_indirect_edges(self):
        self.assertEqual(len(inventory()), 14)
        report = clients().report(SRC, ENTRIES)
        for kind, field in (('допуск', 'paths'), ('предупреждение', 'diagnostics'), ('не определено', 'gaps')):
            names = report[field] if field == 'paths' else [n['symbol'] for n in report[field]]
            self.assertCountEqual(names, ['reach_services::' + card for card in CASES[kind]])
        self.assertEqual(report['paths']['reach_services::inner::decorate'],
                         [ENTRIES[0], 'reach_api::Host::dispatch', 'reach_application::apply',
                          'reach_services::inner::submit', 'reach_services::inner::decorate'])
        self.assertTrue(all(gap['possible'][0] == ENTRIES[1] for gap in report['gaps']))
        self.assertFalse(clients().report(SRC, [ENTRIES[0]])['gaps'])

    def test_new_entry_adds_two_paths_not_a_path_to_the_other_forward(self):
        report = clients().report(SRC, [*ENTRIES, 'reach_api::secondary'])
        for name in ('shadowed', 'secondary_only'):
            self.assertEqual(report['paths']['reach_services::' + name][:2], ['reach_api::secondary', 'reach_application::audit'])
        self.assertNotIn('reach_services::Detached::forward', report['paths'])

    def test_mutated_journal_cannot_use_tests_or_the_other_post(self):
        for filename, before, after in (
                ('JournalProvider.rt', 'provider::submit(', 'someone_else::submit('),
                ('handlers.rt', 'pub fn record', '#[cfg(test)] pub fn record'),
                ('handlers.rt', 'pub fn record', '#[test] pub fn record'),
                ('Program.rt', 'Write.post(', 'Read.post('),
                ('Program.rt', 'match Write.post(', 'return Err(400); match Write.post(')):
            with self.subTest(after=after), changed(filename, before, after):
                report = self.journal()
                expected = ([JOURNAL[-1]] if filename == 'JournalProvider.rt' else JOURNAL[-2:]
                            if filename == 'handlers.rt' else [*JOURNAL[-2:], CONSTRUCTOR])
                self.assertCountEqual([d['symbol'] for d in report['diagnostics']], expected)
                self.assertFalse(report['gaps'])

    def test_macro_callback_closure_and_unknown_receiver_do_not_prove_a_path(self):
        for filename, before, after in (
                ('Program.rt', '::dtf_seedworks::handle_command(', 'deferred::handle_command('),
                ('Program.rt', '::dtf_seedworks::handle_command(', 'crate::dtf_seedworks::handle_command('),
                ('Program.rt', '::handle_command(input, |input| {', '::handle_command(input, |input| || {'),
                ('Program.rt', '::handle_command(input, |input| {', '::handle_command(input, async |input| {'),
                ('JournalProvider.rt', 'provider::submit(', 'call!(provider::submit, '),
                ('JournalProvider.rt', 'provider::submit(', '|| provider::submit('),
                ('Program.rt', 'Write.post(', 'unknown.post(')):
            with self.subTest(after=after), changed(filename, before, after):
                report = self.journal()
                expected = [JOURNAL[-1]] if filename == 'JournalProvider.rt' else [*JOURNAL[-2:], CONSTRUCTOR]
                self.assertCountEqual([d['symbol'] for d in report['gaps']], expected)
                self.assertFalse(report['diagnostics'])
                self.assertNotIn(JOURNAL[-1], report['paths'])

    def test_missing_dependency_wrong_root_or_empty_product_is_not_clean(self):
        rows = journal_rows()
        _attr(rows, APPLICATION)['stringListValue'].remove(SERVICES)
        with self.assertRaisesRegex(ValueError, 'direct Bazel dependency'):
            self.journal(rows)
        for root in ('../provider.rt', 'missing.rt', 'sub/provider.rt'):
            rows = journal_rows()
            _attr(rows, SERVICES, 'root')['stringValue'] = SERVICES.partition(':')[0] + ':' + root
            with self.subTest(root=root), self.assertRaises(ValueError):
                self.journal(rows)
        with changed('JournalProvider.rt', '#![dialect(Rust)]', '#![cfg(test)]'), self.assertRaisesRegex(ValueError, 'at least one'):
            self.journal()

    def test_test_only_and_private_or_duplicate_entries_are_rejected(self):
        for entries in ([], [START, JOURNAL[0]], ['journal_services::submit'], ['journal_api::Api::dispatch'],
                        ['dtf_journal_integration_tests::start'], ['journal_api::Api::missing']):
            with self.subTest(entries=entries), self.assertRaises(ValueError):
                self.journal(entries=entries)

    def test_cfg_path_generated_glob_and_nested_function_are_outside_profile(self):
        for filename, before, after in (
                ('lib.rt', 'mod Program;', '#[path="X.rt"] mod Program;'),
                ('Program.rt', 'fn dispatch(', '#[cfg(target_os="linux")] fn dispatch('),
                ('handlers.rt', 'use journal_domain::Field;', 'use journal_domain::*;'),
                ('handlers.rt', 'let pending = ', 'fn local() {} let pending = '),
                ('handlers.rt', '#![dialect(Rust)]', '// <auto-generated>')):
            with self.subTest(after=after), changed(filename, before, after), self.assertRaises(ValueError):
                self.journal()

    def test_cli_warnings_are_advisory_but_gaps_and_bad_inputs_fail(self):
        with TemporaryDirectory() as directory:
            query = Path(directory) / 'query.jsonl'
            query.write_text(''.join(_lines(journal_rows())), encoding='utf-8')
            def invoke(entry, *options):
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    rc = graph.main([str(ROOT), str(query), '--entry', entry, *options])
                return rc, out.getvalue(), err.getvalue()
            rc, out, err = invoke(START)
            self.assertEqual((rc, err), (0, ''))
            self.assertIn('QG108: ' + ' -> '.join(JOURNAL) + '\n', out)
            self.assertEqual(invoke(START, '--require', JOURNAL[-1])[0], 0)
            self.assertEqual(invoke(START, '--require', 'journal_services::old')[0], 2)
            self.assertEqual(invoke('journal_api::Read::post', '--require', JOURNAL[-1])[0], 2)
            rc, out, err = invoke('journal_api::Read::post')
            self.assertEqual((rc, err), (0, ''))
            self.assertIn('warning QG108:', out)
            self.assertIn(' | QG: ', out)
            self.assertEqual(invoke('journal_api::missing')[0], 2)
            with changed('Program.rt', 'Write.post(', 'unknown.post('):
                rc, out, err = invoke(START, '--json')
                self.assertEqual((rc, err), (2, ''))
                self.assertIn(JOURNAL[-1], [g['symbol'] for g in json.loads(out)['gaps']])
                self.assertIn('incomplete:', invoke(START)[2])


if __name__ == '__main__':
    unittest.main()
