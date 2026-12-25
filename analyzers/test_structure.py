import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from . import structure


# Independent inventory from QG-618, not the analyzer's list of required layers.
LAYERS = ('Api', 'Application', 'Domain', 'DomainServices', 'InternalContracts',
          'Storage', 'Domain.Tests', 'IntegrationTests')
HELP = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/07-crosscutting.md#qg-618')


def project(root, name, build='BUILD.bazel', source='src/lib.rt'):
    directory = root / 'src' / name
    directory.mkdir(parents=True)
    if build:
        (directory / build).write_bytes(b'fail("not evaluated")\n')
    if source:
        path = directory / source
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    return directory


def complete(root, context='Journal', omit=()):
    for layer in LAYERS:
        if layer not in omit:
            project(root, f'{context}.{layer}')


def link_directory(link, target):
    if sys.platform == 'win32':
        # CPython's Windows junction helper works without the symlink privilege.
        import _winapi
        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def cli(*args):
    # No site-packages: checking a service tree must not require the source parser.
    return subprocess.run([sys.executable, '-B', '-S', '-X', 'utf8', '-m', 'analyzers.structure', *args],
                          cwd=Path(__file__).resolve().parents[1], encoding='utf-8', capture_output=True)


class Structure(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / 'service'
        self.root.mkdir()
        self.src = self.root / 'src'

    def test_project_name_preserves_dotted_layer_and_context_case(self):
        self.assertEqual(structure.project_name(Path('src/j_2.Domain.Tests')), ('j_2', 'Domain.Tests'))
        for invalid in ('Domain', 'Journal.', 'Journal..Tests', '_X.Api', '9X.Api', 'Bad-Name.Api'):
            with self.subTest(invalid=invalid):
                self.assertIsNone(structure.project_name(Path(invalid)))

    def test_complete_service_and_extra_layers(self):
        complete(self.root)
        project(self.root, 'Journal.Read.Api', build='BUILD', source='main.rt')
        (self.src / 'BUILD').touch()
        (self.src / 'nuget.config').touch()
        (self.src / 'tools').mkdir()
        (self.src / 'Catalog.Notes').mkdir()
        (self.src / 'Catalog.Notes' / 'README.md').touch()
        report = structure.analyze(self.root)
        self.assertEqual(report['diagnostics'], [])
        self.assertEqual(report['projects'], sorted('Journal.' + layer for layer in (*LAYERS, 'Read.Api')))

    def test_each_required_layer_is_mandatory(self):
        for layer in LAYERS:
            with self.subTest(layer=layer):
                root = self.root / layer
                complete(root, omit={layer})
                rows = structure.analyze(root)['diagnostics']
                self.assertEqual([(d['rule'], d['message']) for d in rows],
                                 [('required-layers', f'Missing required layer projects: Journal.{layer}')])

    def test_foreign_layer_cannot_complete_context(self):
        complete(self.root, omit={'Storage'})
        project(self.root, 'Catalog.Storage')
        rows = structure.analyze(self.root)['diagnostics']
        self.assertIn('Catalog, Journal', next(d['message'] for d in rows if d['rule'] == 'single-context'))
        self.assertIn('Missing required layer projects: Journal.Storage', [d['message'] for d in rows])

    def test_two_complete_contexts_cannot_opt_out(self):
        complete(self.root)
        complete(self.root, 'Catalog')
        schema = self.root / 'structure.yaml'
        schema.write_text('single_context: false\nrequired_layers: []\n', encoding='utf-8')
        rows = structure.analyze(self.root)['diagnostics']
        self.assertEqual([d['rule'] for d in rows], ['single-context'])
        self.assertEqual(cli(self.root, '--schema', schema).returncode, 2)

    def test_missing_src_and_no_projects(self):
        self.assertEqual([d['rule'] for d in structure.analyze(self.root)['diagnostics']], ['source-root'])
        self.src.mkdir()
        self.assertEqual([d['rule'] for d in structure.analyze(self.root)['diagnostics']], ['single-context'])

    def test_non_projects_do_not_count(self):
        complete(self.root, omit={'Domain', 'Domain.Tests'})
        (self.src / 'Journal.Domain').mkdir()
        (self.src / 'Journal.Domain.Tests').mkdir()
        (self.src / 'Journal.Domain.Tests' / 'README.md').touch()
        report = structure.analyze(self.root)
        self.assertEqual(len(report['projects']), 6)
        self.assertEqual([d['message'] for d in report['diagnostics']],
                         ['Missing required layer projects: Journal.Domain, Journal.Domain.Tests'])

    def test_project_requires_own_build_and_source(self):
        complete(self.root, omit={'Api', 'Storage'})
        api = project(self.root, 'Journal.Api', build=None)
        (api / 'BUILD').mkdir()
        (api / 'src' / 'BUILD.bazel').touch()
        (self.src / 'BUILD.bazel').touch()
        storage = project(self.root, 'Journal.Storage', source=None)
        (storage / 'not-a-file.rt').mkdir()
        report = structure.analyze(self.root)
        self.assertEqual(len(report['projects']), 6)
        self.assertEqual([(d['path'], d['rule']) for d in report['diagnostics']],
                         [('src/Journal.Api', 'project-build'), ('src/Journal.Storage', 'project-source')])

    def test_foreign_source_without_build_is_not_ignored(self):
        complete(self.root)
        project(self.root, 'Catalog.Extra', build=None, source='src/feature/lib.rt')
        rows = structure.analyze(self.root)['diagnostics']
        self.assertIn(('src/Catalog.Extra', 'project-build'), [(d['path'], d['rule']) for d in rows])
        self.assertIn('Catalog, Journal', next(d['message'] for d in rows if d['rule'] == 'single-context'))

    def test_unowned_sources_and_malformed_projects(self):
        complete(self.root)
        (self.src / 'extra.rt').touch()
        project(self.root, 'misc', build=None)
        project(self.root, '9Bad.Api')
        rows = structure.analyze(self.root)['diagnostics']
        self.assertEqual([(d['path'], d['rule']) for d in rows],
                         [('src/9Bad.Api', 'project-name'), ('src/extra.rt', 'unowned-source'),
                          ('src/misc', 'project-name')])

    def test_links_cannot_supply_a_project_or_source(self):
        complete(self.root, omit={'Api', 'Domain'})
        other = self.root / 'other'
        target = project(other, 'Journal.Api')
        domain = project(self.root, 'Journal.Domain', source=None)
        link_directory(self.src / 'Journal.Api', target)
        link_directory(domain / 'src', target / 'src')
        link_directory(self.src / 'cycle', self.src)
        (other / 'linked').mkdir()
        link_directory(other / 'linked/src', self.src)
        links = ['src/Journal.Api', 'src/Journal.Domain/src', 'src/cycle']
        if sys.platform != 'win32':
            (domain / 'lib.rt').symlink_to(target / 'src/lib.rt')
            (domain / 'BUILD').symlink_to(target / 'BUILD.bazel')
            links.extend(['src/Journal.Domain/lib.rt', 'src/Journal.Domain/BUILD'])
        report = structure.analyze(self.root)
        self.assertEqual(len(report['projects']), 6)
        self.assertEqual([d['path'] for d in report['diagnostics'] if d['rule'] == 'link'], sorted(links))
        rows = structure.analyze(other / 'linked')['diagnostics']
        self.assertEqual([(d['path'], d['rule']) for d in rows], [('src', 'link')])

    def test_cli_status_and_diagnostics(self):
        complete(self.root, omit={'Domain.Tests'})
        result = cli(self.root, '--json')
        self.assertEqual((result.returncode, result.stderr), (1, ''))
        report = json.loads(result.stdout)
        self.assertEqual(report['root'], self.root.as_posix())
        canonical = HELP.replace('86813b39ba50c00189b926cfbf6f0d57c764bc05', 'master')
        message = 'Missing required layer projects: Journal.Domain.Tests'
        self.assertEqual(report['diagnostics'], [{
            'path': 'src', 'id': 'QG618', 'severity': 'error', 'rule': 'required-layers',
            'message': message, 'help': HELP, 'help_uri': canonical, 'formatted': message + ' | QG: ' + canonical}])
        text = cli(self.root)
        self.assertEqual(text.returncode, 1)
        for value in (str(self.src), 'error QG618', 'Journal.Domain.Tests', HELP, message + ' | QG: ' + canonical):
            self.assertIn(value, text.stdout)
        project(self.root, 'Journal.Domain.Tests')
        ok = cli('--json', self.root)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertEqual(json.loads(ok.stdout)['diagnostics'], [])
        for invalid in (self.root / 'absent', self.src / 'Journal.Api/BUILD.bazel'):
            bad = cli(invalid)
            self.assertEqual((bad.returncode, bad.stdout), (2, ''))
            self.assertIn(str(invalid), bad.stderr)
            self.assertNotIn('Traceback', bad.stderr)

    def test_incomplete_scan_is_an_input_error(self):
        complete(self.root)
        stderr = StringIO()
        with patch.object(Path, 'iterdir', side_effect=PermissionError('unreadable')), redirect_stderr(stderr):
            self.assertEqual(structure.main([str(self.root)]), 2)
        self.assertIn('unreadable', stderr.getvalue())
