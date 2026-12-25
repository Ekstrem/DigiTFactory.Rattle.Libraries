import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import Mock, patch
from xml.etree import ElementTree as ET

if __package__:
    from . import verify
else:
    import verify


def trx(rows, **overrides):
    root = ET.Element('TestRun', xmlns='http://microsoft.com/schemas/VisualStudio/TeamTest/2010')
    results = ET.SubElement(root, 'Results')
    for name, status in rows:
        ET.SubElement(results, 'UnitTestResult', testName=name, outcome=status)
    counts = dict(total='6', executed='6', passed='6')
    ET.SubElement(ET.SubElement(root, 'ResultSummary'), 'Counters', counts | overrides)
    return BytesIO(ET.tostring(root))


class CrossCuttingControls(unittest.TestCase):
    passed = [(name, 'Passed') for name in verify.TESTS]

    def test_exact_six_in_any_order(self):
        self.assertEqual(len(set(verify.TESTS)), 6)
        verify.check_trx(trx(reversed(self.passed)))

    def test_missing_duplicate_or_substituted_result(self):
        for i, row in enumerate(self.passed):
            rest = self.passed[:i] + self.passed[i + 1:]
            for bad in [rest, self.passed + [row], rest + [rest[0]]]:
                with self.subTest(row=row, bad=bad), self.assertRaises(ValueError):
                    verify.check_trx(trx(bad))

    def test_no_short_names_other_namespaces_or_suffixes(self):
        name = verify.TESTS[0]
        for other in [name.split('.')[-1], 'Other.' + name, name.replace('Tests.', 'Wrong.'), name + '()']:
            with self.subTest(other=other), self.assertRaises(ValueError):
                verify.check_trx(trx([(other, 'Passed'), *self.passed[1:]]))

    def test_nonpassing_result_even_with_green_summary(self):
        for status in ['NotExecuted', 'Skipped', 'Failed', 'Aborted', 'passed', '']:
            with self.subTest(status=status), self.assertRaises(ValueError):
                verify.check_trx(trx([(verify.TESTS[0], status), *self.passed[1:]]))

    def test_summary_cannot_report_unaccounted_cases(self):
        for counts in [dict(total='7'), dict(executed='5'), dict(passed='5')]:
            with self.subTest(counts=counts), self.assertRaisesRegex(ValueError, 'counters'):
                verify.check_trx(trx(self.passed, **counts))

    def test_summary_is_required_exactly_once(self):
        root = ET.parse(trx(self.passed)).getroot()
        summary = root.find('./{*}ResultSummary')
        root.remove(summary)
        for n in (0, 2):
            root.extend([summary] * n)
            with self.subTest(count=n), self.assertRaisesRegex(ValueError, 'counters'):
                verify.check_trx(BytesIO(ET.tostring(root)))

    def test_wrong_revision_stops_before_build(self):
        with patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION[:7]), \
                patch.object(verify.subprocess, 'run') as run:
            with self.assertRaisesRegex(ValueError, 'revision'):
                verify.main(Path('source-dotnet'))
            run.assert_not_called()

    def test_http_is_separate_from_deadline_and_both_fact_passes(self):
        facts = Mock(stdout='\n'.join('ok fact ' + t for t in verify.TESTS))
        outputs = [None, None, Mock(stdout=verify.HTTP_MARKER + '\n'), facts, facts]
        with patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION), \
                patch.object(verify.subprocess, 'run', side_effect=outputs) as run, patch('builtins.print') as log:
            verify.main(Path('source-dotnet'))
        build, deadline, http, first, second = run.call_args_list
        binary = Path(verify.__file__).resolve().parent / 'bin/Release/net10.0/Reference.dll'
        self.assertIn('-p:WarningsAsErrors=NU1603', build.args[0])
        self.assertEqual(deadline.args[0], ['dotnet', binary])
        self.assertEqual(http.args[0], ['dotnet', binary, '--http'])
        for call in first, second:
            self.assertEqual(call.args[0], ['dotnet', binary, '--facts'])
            self.assertEqual(call.kwargs['env']['DOTNET_ThreadPool_ForceMaxWorkerThreads'], '1')
        log.assert_any_call(verify.HTTP_MARKER)

    def test_http_marker_is_mandatory_in_default_run(self):
        marker = verify.HTTP_MARKER
        for bad in ['', marker + '\n' + marker, marker + ' ', marker.replace('503', '200'),
                    'ok fact ' + verify.TESTS[0], marker + '\nunexpected']:
            with self.subTest(output=bad), \
                    patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION), \
                    patch.object(verify.subprocess, 'run', return_value=Mock(stdout=bad)) as run, \
                    self.assertRaisesRegex(ValueError, 'HTTP control marker'):
                verify.main(Path('source-dotnet'))
            self.assertEqual([call.args[0][-1] for call in run.call_args_list].count('--http'), 1)

    def test_http_failure_or_timeout_is_not_retried(self):
        for error in [verify.subprocess.CalledProcessError(1, 'dotnet', output=verify.HTTP_MARKER),
                      verify.subprocess.TimeoutExpired('dotnet', 30)]:
            with self.subTest(error=error), patch.object(verify.subprocess, 'run', side_effect=error) as run, \
                    self.assertRaises(type(error)):
                verify.http('reference')
            run.assert_called_once_with(['dotnet', 'reference', '--http'], check=True, text=True,
                                        stdout=verify.subprocess.PIPE, timeout=30)

    def test_bad_first_or_second_run_is_never_retried_or_ignored(self):
        for fail_at in (1, 2):
            calls = []

            def execute(args, check, timeout, **kwargs):
                self.assertTrue(check)
                if args[-1] == '--http':
                    return Mock(stdout=verify.HTTP_MARKER + '\n')
                if args[-1] == '--facts':
                    self.assertEqual(kwargs['env']['DOTNET_ThreadPool_ForceMaxWorkerThreads'], '1')
                    calls.append(args)
                    return Mock(stdout='' if len(calls) == fail_at else '\n'.join('ok fact '+t for t in verify.TESTS))

            with patch.object(verify.subprocess, 'check_output', return_value=verify.REVISION), \
                    patch.object(verify.subprocess, 'run', side_effect=execute), \
                    patch('builtins.print'), self.assertRaisesRegex(ValueError, 'Missing'):
                verify.main(Path('source-dotnet'))
            self.assertEqual(len(calls), fail_at)

    def test_direct_markers_are_exact(self):
        good = ['ok fact ' + t for t in verify.TESTS]
        for i, marker in enumerate(good):
            rest = good[:i] + good[i+1:]
            for bad in [rest, good + [marker], rest + [rest[0]], rest + ['skip ' + marker]]:
                with patch.object(verify.subprocess, 'run', return_value=Mock(stdout='\n'.join(bad))), \
                        patch('builtins.print'), self.assertRaisesRegex(ValueError, 'Missing'):
                    verify.direct('reference')


if __name__ == '__main__':
    unittest.main()
