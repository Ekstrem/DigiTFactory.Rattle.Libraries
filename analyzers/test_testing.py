import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from . import testing


NO_SUITE = 'struct ContractOrE2ETests;'
CHECKS = '''fn checks() {
    dtf_testing::ProjectionCheck::Rebuild.verify(a, b);
    dtf_testing::ProjectionCheck::Redelivery.verify_by(a, b, eq);
}'''
FACTORY = 'type Suite = dtf_testing::WebApplicationFactory<Program>;'


def write(root, code, name='src/lib.rt'):
    source = root / name
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_text(code, encoding='utf-8')
    return source


def cli(*args):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers.testing', *args],
                          cwd=Path(__file__).resolve().parents[1], encoding='utf-8', capture_output=True)


class Testing(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name) / '6-msa'
        self.owner = self.base / 'BC-Journal/src/Journal.IntegrationTests'

    def scan(self, code):
        write(self.owner, code)
        return testing.analyze(self.owner)

    def test_api_suite_presence(self):
        # Four ApiSuitePresenceAnalyzerTests; isolate QG706 by satisfying QG707.
        root = self.base / 'BC-Probe/src/Probe.IntegrationTests'
        write(root, CHECKS, 'checks.rt')
        for code in ('use dtf_testing::WebApplicationFactory; type Suite = WebApplicationFactory<Program>;',
                     'type Suite = ::dtf_testing::web::WebApplicationFactory<Program>;',
                     'use dtf_testing::WebApplicationFactory; struct Suite { host: WebApplicationFactory }'):
            with self.subTest(code=code):
                write(root, code)
                self.assertEqual(testing.analyze(root)['diagnostics'], [])
        write(root, 'fn happy_path() {}')
        rows = testing.analyze(root)['diagnostics']
        self.assertEqual([d['id'] for d in rows], ['QG706'])
        self.assertIn('Probe.IntegrationTests', rows[0]['message'])

    def test_consumer_pairs_contract_e2e_and_api_tests_are_not_owners(self):
        # Seven negative placements from ServiceLocalScopeTests, not a name allowlist.
        for relative in ('BC-Client/src/Client.ApiTests/ContractClientJournal.IntegrationTests',
                         'BC-Client/src/Client.ApiTests/E2E.IntegrationTests',
                         'BC-Analytics/src/AnalyticsPrivacy.IntegrationTests',
                         'BC-Catalog/src/Catalog.ApiTests/PartnersCatalog.IntegrationTests',
                         'BC-DailyMetrics/src/DailyMetrics.ApiTests/SomaticDaily.IntegrationTests',
                         'BC-Portability/src/Portability.ApiTests/PortabilityGateway.IntegrationTests',
                         'BC-Client/src/Client.ApiTests'):
            with self.subTest(path=relative):
                root = self.base / relative
                write(root, NO_SUITE)
                report = testing.analyze(root)
                self.assertEqual(report['project'], root.name)
                self.assertFalse(report['owner'])
                self.assertEqual(report['diagnostics'], [])

    def test_service_local_without_suite_and_projection_reports_both_rules(self):
        report = self.scan(NO_SUITE)
        self.assertTrue(report['owner'])
        self.assertEqual([d['id'] for d in report['diagnostics']], ['QG706', 'QG707'])
        for d in report['diagnostics']:
            self.assertEqual(d['severity'], 'error')
            self.assertIn('Journal.IntegrationTests', d['message'])
            self.assertTrue(d['help'].endswith('/07-crosscutting.md#qg-' + d['id'][2:]))

    def test_scope_is_ordinal_and_needs_one_matching_file(self):
        owner = testing.is_service_local_integration_tests
        for context in ('Journal', 'E2E', 'Журнал٢', '3X', 'j_2'):
            project = context + '.IntegrationTests'
            filename = f'BC-{context}/src/{project}/tests/x.rt'
            self.assertTrue(owner(project, ['', 'lib.rt', filename]))
            self.assertTrue(owner(project, ['C:\\work\\' + filename.replace('/', '\\')]))
            for other in (filename.lower(), 'not-' + filename, filename.replace('src', 'Src'),
                          filename.replace('Tests/', 'Tests.More/'), filename.replace('src/', 'src/nested/')):
                self.assertFalse(owner(project, [other]), other)
        # A non-BMP letter is a surrogate pair, not one .NET Char.IsLetterOrDigit.
        for context in ('', 'A.B', 'A-B', 'A²', '_X', '9_X', 'A\U00010400'):
            project = context + '.IntegrationTests'
            self.assertFalse(owner(project, [f'BC-{context}/src/{project}/lib.rt']))
        self.assertFalse(owner('Other.IntegrationTests', [self.owner / 'src/lib.rt']))

    def test_factory_in_type_positions_and_constructor_paths(self):
        for code in ('use dtf_testing::web::WebApplicationFactory as F; fn setup(host: &F<P>) {}',
                     'use dtf_testing::*; fn setup() -> WebApplicationFactory { make() }',
                     'use dtf_testing as kit; struct Suite(Option<kit::WebApplicationFactory>);',
                     'use dtf_testing::*; fn f(){ WebApplicationFactory::new(app); }',
                     'use dtf_testing::WebApplicationFactory as F; fn f(){ F::<P>::new(app); }',
                     'fn f(){ dtf_testing::web::WebApplicationFactory::new::<App>(app); }',
                     'fn f(){ setup::<dtf_testing::WebApplicationFactory<P>>(); }'):
            with self.subTest(code=code):
                self.assertTrue(self.scan(code)['api'])

    def test_recursive_evidence_is_project_wide_imports_are_not(self):
        write(self.owner, 'use dtf_testing::{WebApplicationFactory as W, ProjectionCheck as C};'
              'fn check(x: W){ C::Rebuild.verify_by::<T>(a, b, eq); }')
        write(self.owner, 'fn f(){ C::Redelivery.verify(a, b); }', 'src/nested/other.rt')
        write(self.owner, CHECKS, 'unrelated.rs')
        first = testing.analyze(self.owner)
        self.assertTrue(first['api'] and first['rebuild'])
        self.assertFalse(first['redelivery'])
        self.assertEqual([d['id'] for d in first['diagnostics']], ['QG707'])
        write(self.owner, 'use dtf_testing::*; fn f(){ ProjectionCheck::Redelivery.verify(a, b); }',
              'src/nested/other.rt')
        result = cli(self.owner, '--project', self.owner.name, '--json', '--require-owner')
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(json.loads(result.stdout), {'project': self.owner.name, 'owner': True,
                         'api': True, 'rebuild': True, 'redelivery': True, 'diagnostics': []})

    def test_projection_variant_alias_and_each_check_separately(self):
        for variant in ('Rebuild', 'Redelivery'):
            report = self.scan(FACTORY + f'use dtf_testing::ProjectionCheck::{variant} as V;'
                               'fn check(){ V.verify(a,b); V.verify_by(a,b,eq); }')
            self.assertEqual([d['id'] for d in report['diagnostics']], ['QG707'])
            self.assertEqual((report['rebuild'], report['redelivery']),
                             (variant == 'Rebuild', variant == 'Redelivery'))

    def test_module_aliases_resolve_in_imports_and_do_not_disguise_foreign_types(self):
        code = ('use kit::{WebApplicationFactory as F,ProjectionCheck as C};'
                'fn f(x:F){ C::Rebuild.verify(a,b); C::Redelivery.verify_by(a,b,eq); }')
        self.assertEqual(self.scan('use dtf_testing as kit;' + code)['diagnostics'], [])
        fake = self.scan('use other as dtf_testing; use dtf_testing as kit;' + code)
        self.assertFalse(fake['api'] or fake['rebuild'] or fake['redelivery'])

    def test_decoys_and_generated_headers_are_not_evidence(self):
        for code in ('use dtf_testing::{WebApplicationFactory, ProjectionCheck};',
                     'use dtf_testing::*; fn f(){ let _ = ProjectionCheck::Rebuild.verify;'
                     'ProjectionCheck::Redelivery.verify_later(a); }',
                     '// <auto-generated />\n' + FACTORY + CHECKS,
                     '/* ' + FACTORY + CHECKS + ' */ const TEXT:&str = r#"' + FACTORY + CHECKS + '"#;',
                     'use dtf_testing::*; type F = other::WebApplicationFactory<P>;'
                     'fn f(){ other::ProjectionCheck::Rebuild.verify(a); }',
                     'use other::{WebApplicationFactory, ProjectionCheck}; type F = WebApplicationFactory;'
                     'fn f(){ ProjectionCheck::Redelivery.verify(a); }',
                     'use dtf_testing::*; struct WebApplicationFactory; enum ProjectionCheck { Rebuild }'
                     'fn f(x: WebApplicationFactory){ ProjectionCheck::Rebuild.verify(a); }',
                     'use dtf_testing::{WebApplicationFactory as F,ProjectionCheck as C};'
                     'fn f(){ struct F; type C = Other; F::new(app); C::Redelivery.verify_by(a); }',
                     'use dtf_testing::*; fn f<WebApplicationFactory, ProjectionCheck>(x:WebApplicationFactory)'
                     '{ ProjectionCheck::Rebuild.verify(a); }',
                     'mod dtf_testing {}' + FACTORY + CHECKS,
                     'use dtf_testing::*; mod child { type F = WebApplicationFactory; }'):
            with self.subTest(code=code):
                report = self.scan(code)
                self.assertFalse(report['api'] or report['rebuild'] or report['redelivery'])
        code = 'use dtf_testing::*; fn x(){ struct WebApplicationFactory; } // <auto-generated />\n'
        self.assertTrue(self.scan(code + 'fn y(x:WebApplicationFactory) {}')['api'])

    def test_scope_precedes_parsing_and_explicit_name_cannot_opt_out(self):
        consumer = self.base / 'BC-Client/src/Client.ApiTests'
        write(consumer, 'fn malformed(')
        skipped = cli(consumer)
        self.assertEqual((skipped.returncode, skipped.stderr), (0, ''))
        self.assertIn('owner=false', skipped.stdout)
        required = cli('--require-owner', '--json', consumer)
        self.assertEqual(required.returncode, 2)
        self.assertFalse(json.loads(required.stdout)['owner'])
        self.assertIn('--require-owner', required.stderr)
        write(self.owner, NO_SUITE)
        bad = cli(self.owner, '--project', 'Other.IntegrationTests')
        self.assertEqual((bad.returncode, bad.stdout), (2, ''))
        self.assertIn(self.owner.name, bad.stderr)
        self.assertIn('Other.IntegrationTests', bad.stderr)
        failed = cli(self.owner)
        self.assertEqual((failed.returncode, failed.stderr), (1, ''))
        for rule in ('QG706', 'QG707'):
            self.assertIn('error ' + rule, failed.stdout)

    def test_invalid_input_including_late_parse_error_is_not_a_pass(self):
        self.owner.mkdir(parents=True)
        for args in ((self.owner,), (self.owner / 'missing',)):
            result = cli(*args)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
            self.assertIn(str(args[0]), result.stderr)
        source = write(self.owner, '  \n')
        self.assertEqual(cli(self.owner).returncode, 2)
        self.assertEqual(cli(source).returncode, 2)
        write(self.owner, FACTORY + CHECKS)
        self.assertEqual(cli(self.owner, '--project', 'Bad..Name').returncode, 2)
        for data in (b'fn malformed(', b'\xff'):
            (self.owner / 'z.rt').write_bytes(data)
            result = cli(self.owner, '--json')
            self.assertEqual((result.returncode, result.stdout), (2, ''))
            self.assertIn('z.rt', result.stderr)
            self.assertNotIn('Traceback', result.stderr)
        err = StringIO()
        with patch.object(Path, 'iterdir', side_effect=PermissionError('unreadable')), redirect_stderr(err):
            self.assertEqual(testing.main([str(self.owner)]), 2)
        self.assertIn('unreadable', err.getvalue())

    def test_one_project_cannot_borrow_another_packages_suite(self):
        write(self.owner, NO_SUITE)
        for root, project in [(self.owner.parent, None), (self.owner.parent, self.owner.name),
                              (self.owner / 'src', None)]:
            with self.assertRaisesRegex(ValueError, 'canonical project'):
                testing.analyze(root, project)
        write(self.owner, FACTORY + CHECKS, 'foreign/lib.rt')
        for marker in ('BUILD', 'BUILD.bazel'):
            write(self.owner, '', 'foreign/' + marker)
            with self.assertRaisesRegex(ValueError, 'nested BUILD'):
                testing.analyze(self.owner)
            (self.owner / 'foreign' / marker).unlink()
