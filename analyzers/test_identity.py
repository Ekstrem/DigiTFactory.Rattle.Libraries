import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from parity.identity import HERE, SRC, inventory
from . import identity
from .syntax import Source


def inspect(code, filename='', project=None):
    report = {'diagnostics': [], 'gaps': []}
    identity.inspect(Source(code.encode()), filename, project, report)
    return report


def cli(*args):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', '--json', *args],
                          cwd=HERE.parents[1], encoding='utf-8', capture_output=True)


def collect(report, key):
    return [entry for result in report.values() for entry in result.get(key, ())]


class Identity(unittest.TestCase):
    def test_registered_clients_cover_every_case_with_exact_diagnostics(self):
        cases = inventory()
        self.assertEqual(len(cases), 15)
        expected = {
            'context_controller': ('QG410', 4, 12, 'JournalController', 'expected CommandController'),
            'privacy_controller': ('QG410', 4, 12, 'PrivacyController', 'expected CommandController'),
            'wrong_folder': ('QG619', 3, 11, 'IJournal', 'BC=Catalog; expected IJournal in BC-Journal'),
            'wrong_marker': ('QG619', 4, 11, 'IPrivacy', 'BC=Journal; expected IJournal in BC-Journal'),
            'no_marker': ('QG002', 1, 1, 'BoundedContext', 'found 0'),
            'no_description': ('QG003', 1, 1, 'description', 'BoundedContext::description'),
        }
        controllers = {'context_controller': 'JournalController', 'privacy_controller': 'PrivacyController',
                       'internal': 'InternalJournalController', 'command_controller': 'CommandController',
                       'query_controller': 'QueryController', 'non_controller': 'CommandController'}
        markers = {'wrong_marker': 'IPrivacy', 'wrong_folder': 'IJournal', 'journal_context': 'IJournal',
                   'project_only': 'IJournal', 'no_description': 'IJournal'}
        for key, (gates, verdict, anchor) in cases.items():
            with self.subTest(key=key):
                path = HERE.parent / anchor.split('#')[0]
                args = ['--project', 'Journal.Domain'] if key == 'project_only' else []
                if key in ('no_marker', 'no_description'):
                    args.append('--require-context')
                if key == 'journal_context':
                    # The operation refers to a validator in an explicit sibling module.
                    path = path.parent
                    args.extend(['--require-context', '--require-operations'])
                result = cli(*args, path)
                self.assertEqual(result.returncode, int(key in expected), result.stderr + result.stdout)
                self.assertEqual(verdict, 'отказ' if key in expected else 'допуск')
                report = json.loads(result.stdout)
                self.assertEqual(collect(report, 'gaps'), [])
                for field, names in [('controllers', controllers), ('contexts', markers)]:
                    self.assertEqual([r['name'] for r in collect(report, field)], [names[key]] if key in names else [])
                diagnostics = collect(report, 'diagnostics')
                if key not in expected:
                    self.assertEqual(diagnostics, [])
                    continue
                [item] = diagnostics
                code, line, column, rule, reason = expected[key]
                self.assertIn(code[2:], gates)
                self.assertEqual((item['id'], item['severity'], item['line'], item['column'], item['rule']),
                                 (code, 'error', line, column, rule))
                self.assertIn(reason, item['message'])
                doc = {'QG410': '05-api', 'QG619': '07-crosscutting'}.get(code, '01-domain')
                self.assertEqual(item['help'], 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
                                 f'86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/{doc}.md#qg-{code[2:]}')

    def test_full_fixture_has_one_domain_and_two_controllers(self):
        result = cli('--require-context', '--require-controller', '--require-operations', SRC)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        rows = json.loads(result.stdout)
        self.assertEqual(set(rows), {p.as_posix() for p in SRC.rglob('*.rt')})
        self.assertEqual([i['name'] for i in collect(rows, 'controllers')], ['CommandController', 'QueryController'])
        [marker] = collect(rows, 'contexts')
        self.assertEqual((marker['name'], marker['project'], marker['folder']), ('IJournal', 'Journal.Domain', 'Journal'))
        # InternalContracts owns its read-model context without a dependency on Domain.
        self.assertEqual([(item['name'], item['traits']) for item in collect(rows, 'descriptions')],
                         [('Amount', ['BoundedContext', 'IJournal', 'ValueObject']), ('JournalContext', ['BoundedContext'])])
        [operation] = collect(rows, 'operations')
        self.assertEqual(operation['command'], ['crate::AdvanceValidator::AdvanceValidator'])
        self.assertEqual(operation['state'], ['positive'])

    def test_no_project_does_not_silently_count_as_checked(self):
        result = cli('--suite', 'identity', HERE / 'probes/project_only')
        self.assertEqual(result.returncode, 2)
        [gap] = collect(json.loads(result.stdout), 'gaps')
        self.assertIn('--project', gap['reason'])
        result = cli('--require-controller', HERE / 'probes/no_attribute')
        self.assertEqual(result.returncode, 2)
        self.assertIn('No recognized ApiController', result.stderr)

    def test_paths_and_identifiers_follow_different_case_rules(self):
        code = 'trait IJournal: dtf_seedworks::BoundedContext {}'
        for filename, project in [(r'C:\repo\BC-\bc-JOURNAL\src\Journal.Domain\a.rt', None),
                                  ('BC-Journal/lib.rt', None), ('', 'Journal.Domain'),
                                  ('src/Journal.Domain.Tests/src/marker.rt', None)]:
            row = inspect(code, filename, project)
            self.assertEqual((row['diagnostics'], row['gaps']), ([], []))
            self.assertEqual(row['contexts'][0]['expected'], 'Journal')
        for filename, project in [('BC-Catalog/BC-Journal/src/Journal.Domain/lib.rt', None),
                                  ('BC-Journal/src/Catalog.Domain/lib.rt', 'Journal.Domain'),
                                  ('BC-Journal/src/Journal.Domain/lib.rt', 'journal.Domain')]:
            [error] = inspect(code, filename, project)['diagnostics']
            self.assertEqual(error['id'], 'QG619')

    def test_transitive_supertraits_where_and_unrelated_bounds(self):
        report = inspect('''use dtf_seedworks::BoundedContext as Base;
            trait IChild: IParent {} trait IParent where Self: IJournal {}
            trait IJournal: Send + Base {} trait IGeneric<T: Base> where T: Base {}
            trait Cycle: Other {} trait Other: Cycle {}
            mod local { use dtf_seedworks::*; trait BoundedContext {} trait ILocal: BoundedContext {} }
            ''', 'BC-Journal/traits.rt')
        self.assertEqual([m['name'] for m in report['contexts']], ['IChild', 'IParent', 'IJournal'])
        self.assertEqual([d['rule'] for d in report['diagnostics']], ['IChild', 'IParent'])

    def test_local_alias_and_module_paths_use_actual_type(self):
        row = inspect('''mod web {
            use dtf_crosscutting::routing as routes;
            struct Bad<T>(T); type Alias<T> = Bad<T>;
            impl<T> routes::ApiController for Alias<T> {}
            impl routes::ApiController for super::QueryController {}
            } struct QueryController;
            mod other { use dtf_crosscutting::routing::*; trait ApiController {} impl ApiController for X {} }
            ''')
        self.assertEqual([c['name'] for c in row['controllers']], ['web::Bad', 'QueryController'])
        [diag] = row['diagnostics']
        self.assertEqual((diag['rule'], diag['line'], diag['column']), ('Bad', 3, 20))

    def test_original_controller_exceptions_are_case_sensitive(self):
        names = ('Internal', 'InternalWorker', 'Program', 'HostApplication', 'ApiExtensions',
                 'internalApiController', 'queryController', 'Journal')
        row = inspect(''.join(f'impl dtf_crosscutting::routing::ApiController for {n} {{}}' for n in names))
        self.assertEqual(len(row['controllers']), len(names))
        self.assertEqual([d['rule'] for d in row['diagnostics']], list(names[-3:]))

    def test_alias_cycles_and_unsupported_targets_are_gaps(self):
        report = inspect('''use dtf_crosscutting::routing::*;
            type A = B; type B = A; impl ApiController for A {} impl ApiController for (X,Y) {}''')
        self.assertEqual(len(report['gaps']), 2)
        self.assertNotIn('controllers', report)

    def test_generated_inputs_and_unrelated_descriptions_cannot_fill_project(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'IJournal.rt'
            code = ('use dtf_seedworks::*; pub trait IJournal: BoundedContext {} '
                    'impl BoundedContext for Other { fn description() -> Context { value() } }')
            for prefix, ids in [('', ['QG003']), ('// <auto-generated />\n', ['QG002', 'QG003']),
                                ('mod x { trait IJournal: dtf_seedworks::BoundedContext {} }', ['QG002'])]:
                path.write_text(prefix + code, encoding='utf-8')
                result = cli('--suite', 'identity', '--project', 'Journal.Domain', '--require-context', path)
                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertEqual([d['id'] for d in collect(json.loads(result.stdout), 'diagnostics')], ids)

    def test_flags_cannot_select_incompatible_checks(self):
        for args in [('--suite', 'identity', '--require-operations'), ('--suite', 'domain', '--require-controller'),
                     ('--suite', 'crosscutting', '--require-context'), ('--project', 'Journal..Domain')]:
            result = cli(*args, SRC)
            self.assertEqual(result.returncode, 2)
            self.assertIn('error:', result.stderr)
            self.assertNotIn('Traceback', result.stderr)


if __name__ == '__main__':
    unittest.main()
