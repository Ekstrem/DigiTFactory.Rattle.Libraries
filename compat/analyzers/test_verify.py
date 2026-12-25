import subprocess
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

if __package__:
    from . import verify
else:
    import verify


def trx(names=verify.TESTS):
    run = ET.Element('TestRun', xmlns='http://microsoft.com/schemas/VisualStudio/TeamTest/2010')
    results = ET.SubElement(run, 'Results')
    for i, name in enumerate(names):
        ET.SubElement(results, 'UnitTestResult', testName=name, outcome='Passed', executionId=str(i))
    summary = ET.SubElement(run, 'ResultSummary', outcome='Completed')
    ET.SubElement(summary, 'Counters', total='20', executed='20', passed='20', failed='0', notExecuted='0')
    return run


def verify_run(run):
    verify.check_trx(BytesIO(ET.tostring(run)), verify.TESTS)


class AnalyzerControls(unittest.TestCase):
    def test_display_format_is_exact_for_long_text_and_bools(self):
        self.assertEqual(verify.display('a' * 50), '"' + 'a' * 50 + '"')
        self.assertEqual(verify.display('a' * 49 + '"'), '"' + 'a' * 49 + '\\"···')
        self.assertEqual(verify.display('x.GetProperty("Event")'), '"x.GetProperty(\\"Event\\")"')
        for value in (1, None, 'a\nb', '🦀'):
            with self.assertRaises(ValueError):
                verify.display(value)
        code = '[InlineData("тест, строка", false)]\npublic async Task Run(\n string text, bool flag) {}'
        self.assertEqual(verify.arguments(code, 1, 'Run'), '(text: "тест, строка", flag: False)')
        for source in (code.replace('false', '1'), code.replace('false', '"true"'),
                       code.replace(', false', ''), code.replace('Run(', 'Other(')):
            with self.assertRaises(ValueError):
                verify.arguments(source, 1, 'Run')

    def test_valid_twenty_cases_are_not_a_full_run(self):
        with self.assertRaisesRegex(ValueError, 'Missing'):
            verify.check_trx(BytesIO(ET.tostring(trx())), verify.TESTS + ('another.Test',))

    def test_exact_inventory_in_any_order(self):
        self.assertEqual(len(set(verify.TESTS)), 20)
        self.assertEqual(len(verify.FACTS), 14)
        self.assertEqual(len(verify.SOURCES), 6)
        self.assertEqual(sum(f'{verify.SUITE}.QG615_' in name for name in verify.TESTS), 11)
        verify_run(trx(reversed(verify.TESTS)))

    def test_each_missing_extra_or_substituted_result(self):
        names = verify.TESTS
        for i, name in enumerate(names):
            rest = names[:i] + names[i+1:]
            for bad in (rest, names + (name,), rest + (rest[-1],)):
                with self.subTest(case=name, count=len(bad)), self.assertRaisesRegex(ValueError, 'Missing'):
                    verify_run(trx(bad))

    def test_theory_arguments_are_compared_verbatim(self):
        for source in verify.SOURCES:
            expected = f'{verify.SUITE}.{verify.THEORY}(source: "{source}")'
            index = verify.TESTS.index(expected)
            for replacement in (expected.split('(')[0], expected.replace('source:', 'value:'),
                                expected.replace('JournalQuery', 'JournalQueryChanged'),
                                expected.removeprefix(verify.SUITE + '.'), 'Other.' + expected):
                run = trx()
                run.find('Results')[index].set('testName', replacement)
                with self.subTest(name=replacement), self.assertRaisesRegex(ValueError, 'Missing'):
                    verify_run(run)

    def test_nonpassing_rows_despite_green_totals(self):
        for i in range(len(verify.TESTS)):
            for status in ('Skipped', 'NotExecuted', 'Failed', 'passed', ''):
                run = trx()
                run.find('Results')[i].set('outcome', status)
                with self.subTest(i=i, status=status), self.assertRaisesRegex(ValueError, 'Missing'):
                    verify_run(run)

    def test_no_hidden_or_reused_executions(self):
        for kind in ('nested', 'extra', 'missing', 'reused'):
            run = trx()
            rows = run.find('Results')
            if kind == 'nested':
                ET.SubElement(ET.SubElement(rows[0], 'InnerResults'), 'UnitTestResult', outcome='Failed')
            elif kind == 'extra':
                ET.SubElement(rows, 'OtherResult')
            elif kind == 'missing':
                del rows[0].attrib['executionId']
            else:
                rows[0].set('executionId', rows[1].get('executionId'))
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                verify_run(run)

    def test_wrong_counter_incomplete_or_duplicate_summary(self):
        for key in ('total', 'executed', 'passed', 'failed', 'notExecuted'):
            run = trx()
            run.find('ResultSummary/Counters').set(key, '1')
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, 'counters'):
                verify_run(run)
        for mode in ('missing', 'duplicate', 'aborted'):
            run = trx()
            summary = run.find('ResultSummary')
            if mode == 'aborted':
                summary.set('outcome', 'Aborted')
            elif mode == 'missing':
                run.remove(summary)
            else:
                run.append(summary)
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                verify_run(run)

    def test_wrong_revision_aborts_before_build(self):
        with patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION[:7]), \
                patch.object(verify.subprocess, 'run') as command:
            with self.assertRaisesRegex(ValueError, 'revision'):
                verify.main(Path('source-dotnet'))
            command.assert_not_called()

    def test_storage_controls_require_original_contracts_and_propagate_failure(self):
        source, directory, work = Path('source-dotnet'), Path('bin'), Path('work')
        storage = ['dotnet', work / 'reader/Descriptors.dll', directory, '--storage', source]

        def execute(args, check, timeout):
            if '--storage' in args:
                self.assertEqual(args, storage)
                self.assertTrue(check)
                self.assertGreater(timeout, 0)
                raise subprocess.CalledProcessError(1, args)

        with patch.object(verify, 'source_archive'), \
                patch.object(verify, 'archived_inventory', return_value=({}, {}, {})), \
                patch.object(verify, 'verify_catalog'), patch.object(verify, 'compare_roslyn'), \
                patch.object(verify.subprocess, 'check_output', return_value=b'[]'), \
                patch.object(verify.subprocess, 'run', side_effect=execute) as run, patch('builtins.print') as output:
            with self.assertRaises(subprocess.CalledProcessError):
                verify.verify_descriptors(source, directory, work)
            self.assertEqual(sum(call.args[0] == storage for call in run.call_args_list), 1)
            output.assert_not_called()

    @patch.object(verify, 'all_cases', return_value=verify.TESTS)
    def test_build_and_test_failures_or_timeouts_are_never_retried(self, _inventory):
        for phase in ('build', 'test'):
            for failure in (subprocess.TimeoutExpired('dotnet', 180), subprocess.CalledProcessError(1, 'dotnet')):
                calls = [failure] if phase == 'build' else [None, failure]
                with patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION), \
                        patch.object(verify.subprocess, 'run', side_effect=calls) as run, \
                        patch('builtins.print') as output:
                    with self.assertRaises(type(failure)):
                        verify.main(Path('source-dotnet'))
                    self.assertEqual(run.call_count, len(calls))
                    output.assert_not_called()

    @patch.object(verify, 'all_cases', return_value=verify.TESTS)
    def test_unfiltered_project_requires_a_fresh_complete_report(self, _inventory):
        def execute(args, check, timeout):
            self.assertTrue(check)
            self.assertGreater(timeout, 0)
            if args[1] == 'build':
                self.assertIn('-p:WarningsAsErrors=NU1603', args)
                return
            self.assertEqual(args[:2], ['dotnet', 'test'])
            self.assertNotIn('--filter', args)
            output = Path(args[args.index('--results-directory') + 1]) / 'original.trx'
            self.assertFalse(output.exists())
            if mode != 'absent':
                output.write_bytes(ET.tostring(trx(verify.TESTS if mode == 'good' else verify.TESTS[:-1])))

        for mode in ('good', 'absent', 'partial'):
            with patch.object(verify, 'verify_descriptors') as metadata, \
                    patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION + '\n'), \
                    patch.object(verify.subprocess, 'run', side_effect=execute), patch('builtins.print') as marker:
                if mode == 'good':
                    verify.main(Path('source-dotnet'))
                    metadata.assert_called_once()
                    self.assertEqual(metadata.call_args.args[1], Path('source-dotnet/Examples/Analyzers.Tests/bin/Release/net10.0'))
                    marker.assert_called_once()
                else:
                    with self.assertRaises((ValueError, FileNotFoundError)):
                        verify.main(Path('source-dotnet'))
                    metadata.assert_not_called()
                    marker.assert_not_called()


if __name__ == '__main__':
    unittest.main()
