"""Check the nine-project partition and substitutions without running .NET or a database."""

import json
import subprocess
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from compat.original import verify
from compat.postgres.verify import database_groups
import check  # parity/check.py, also used by the source verifier

SOURCE = check.ROOT.parent / 'DigiTFactory.Libraries'


def trx(names):
    root = ET.Element('TestRun')
    results = ET.SubElement(root, 'Results')
    for i, name in enumerate(names):
        ET.SubElement(results, 'UnitTestResult', executionId=str(i), testName=name, outcome='Passed')
    n = str(len(names))
    summary = ET.SubElement(root, 'ResultSummary', outcome='Completed')
    ET.SubElement(summary, 'Counters', total=n, executed=n, passed=n, failed='0')
    return ET.tostring(root)


class OriginalCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.suites = verify.inventory(SOURCE)
        cls.cases, cls.gates, cls.ids = check.inventory(SOURCE)
        cls.links = json.loads((check.HERE / 'evidence.json').read_text(encoding='utf-8'))['tests']

    def test_exact_partition_and_trx_names(self):
        self.assertEqual(len(self.suites), 9)
        self.assertEqual(len(self.cases), 152)
        self.assertEqual(sum(len(self.suites[p]) for p in verify.PROJECTS), 33)
        self.assertEqual(self.suites['CrossCutting.Tests'], list(verify.crosscutting.TESTS))
        self.assertEqual(sum(len(v) for p, v in self.suites.items() if p != 'CrossCutting.Tests'), 146)
        self.assertIn('DigiTFactory.Libraries.Employee.Tests.UnitTest1.Test1', self.suites['Hive.Employee.Tests'])
        for project, names in self.suites.items():
            self.assertTrue((SOURCE / 'Examples' / project / (verify.assembly(project) + '.csproj')).is_file())
            if project != 'CrossCutting.Tests':
                verify.roslyn.check_trx(BytesIO(trx(names[::-1])), names)

    def test_command_migrations_cannot_repeat_the_same_theory_row(self):
        groups = database_groups(self.suites)
        self.assertEqual(sorted(map(len, groups.values())), [1, 1, 1, 2])
        names = groups['CommandRepository.Postgres.Tests', 'EventStoreRegistrationTests']
        self.assertIn('(consumerAssembly: null, expectedAssembly: "DigiTFactory.Libraries.CommandRepository.Postgres")', names[0])
        self.assertIn('(consumerAssembly: "DigiTFactory.Libraries.CommandRepository.Postgres."···,', names[1])
        for name in names:
            for other in (name, name.partition('(')[0], 'Other.' + name):
                with self.assertRaisesRegex(ValueError, 'Missing'):
                    verify.roslyn.check_trx(BytesIO(trx([name, other])), names)

    def test_each_of_six_format_arguments_matters(self):
        names = self.suites['ValueObjectSerialization.Tests']
        self.assertEqual(sum('(format: ' in n for n in names), 6)
        for i, name in enumerate(names):
            if '(format: ' in name:
                for other in (name.partition('(')[0], name.replace('format:', 'other:'), names[(i + 1) % len(names)]):
                    with self.assertRaisesRegex(ValueError, 'Missing'):
                        verify.roslyn.check_trx(BytesIO(trx(names[:i] + [other] + names[i+1:])), names)

    def test_wrong_revision_or_changed_compiler_inputs_stop_before_build(self):
        for outputs in (['bad'], [check.REV, b'changed.cs'], [check.REV, b'', b'untracked.csproj']):
            with patch.object(subprocess, 'check_output', side_effect=outputs), patch.object(subprocess, 'run') as run:
                with self.assertRaises(ValueError):
                    verify.main(SOURCE)
                run.assert_not_called()

    def test_each_project_needs_an_unfiltered_fresh_report(self):
        visited = []

        def execute(args, check, timeout):
            self.assertTrue(check)
            self.assertGreater(timeout, 0)
            self.assertEqual(args[0], 'dotnet')
            project = args[2].parent.name
            visited.append((project, args[1]))
            if args[1] == 'build':
                self.assertIn('-p:WarningsAsErrors=NU1603', args)
                return
            self.assertNotIn('--filter', args)
            report = Path(args[args.index('--results-directory') + 1]) / 'original.trx'
            self.assertFalse(report.exists())
            if project != omit:
                report.write_bytes(trx(self.suites[project]))

        for omit in [None, *verify.PROJECTS]:
            visited.clear()
            with patch.object(verify, 'checked_source'), patch.object(verify, 'inventory', return_value=self.suites), \
                    patch.object(subprocess, 'run', side_effect=execute), patch('builtins.print') as output:
                if omit:
                    with self.assertRaises(FileNotFoundError):
                        verify.main(SOURCE)
                    self.assertEqual(visited[-1], (omit, 'test'))
                else:
                    verify.main(SOURCE)
                    self.assertEqual(visited, [(p, phase) for p in verify.PROJECTS for phase in ('build', 'test')])
                self.assertEqual(output.call_count, len(visited)//2 - int(bool(omit)))

    def test_no_shared_links_or_swapped_scenarios_even_if_counts_match(self):
        check.distinct_cases(self.cases, self.links)
        for key in self.links:
            second = next(k for k in self.links if k != key)
            with self.assertRaisesRegex(ValueError, 'Shared scenario'):
                check.distinct_cases(self.cases, self.links | {key: self.links[second]})
        with self.assertRaisesRegex(ValueError, 'Shared scenario'):
            check.distinct_cases(self.cases, self.links | {'Test1': 'compile::typed_rules'})
        for left, right in [('WhenWithoutCommandValidation', 'WhenWithoutStateAssertions'),
                            ('[JsonEnvelope]', '[MessagePack]'), ('Assembly[inline:15]', 'Assembly[inline:16]'),
                            ('Test1', 'Commit_returns_all')]:
            a, b = [next(k for k in self.links if word in k) for word in (left, right)]
            with self.assertRaisesRegex(ValueError, 'Wrong'):
                check.distinct_cases(self.cases, self.links | {a: self.links[b], b: self.links[a]})

    def test_stage_and_result_clients_are_not_interchangeable(self):
        path = check.HERE / 'evidence.json'
        read = Path.read_text
        for offset in range(4):
            data = json.loads(read(path, encoding='utf-8'))
            links = data['tests']
            a, b = [next(k for k in links if k.startswith(gate) and k.endswith(f'[inline:{line + offset}]'))
                    for gate, line in [('QG017', 48), ('QG023', 179)]]
            links[a], links[b] = links[b], links[a]
            with patch.object(Path, 'read_text', lambda p, **kw: json.dumps(data) if p == path else read(p, **kw)), \
                    self.assertRaisesRegex(ValueError, 'substituted decision'):
                check.report(self.cases, self.gates, self.ids)


if __name__ == '__main__':
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        SOURCE = Path(sys.argv.pop(1))
    unittest.main()
