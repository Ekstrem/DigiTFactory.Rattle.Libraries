"""Project-level QG-022 controls. Only the fixtures in parity are compiled by CI."""

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from parity import layout as clients
from . import layout
from .test_structure import link_directory


ROOT = Path(__file__).resolve().parents[1]
HELP = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/01-domain.md#qg-022'


def cli(root, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = layout.main([str(root), *args])
    return code, out.getvalue(), err.getvalue()


class Clients(unittest.TestCase):
    def test_exact_warning_locations_and_inventory(self):
        code, out, err = cli(clients.SRC, '--json')
        self.assertEqual((code, err), (0, ''))
        report = json.loads(out)
        self.assertEqual((report['project'], report['root']), ('Example.Domain', 'lib.rt'))
        self.assertEqual([(d['path'], d['line'], d['column'], d['rule']) for d in report['diagnostics']], [
            ('lib.rt', 21, 9, 'implementations'), ('lib.rt', 22, 9, 'specification'),
            ('lib.rt', 24, 9, 'SPECIFICATIONS'), ('lib.rt', 25, 5, 'queries'),
            ('lib.rt', 31, 9, 'Price'), ('lib.rt', 33, 9, 'Batch')])
        for d in report['diagnostics']:
            self.assertEqual((d['id'], d['severity'], d['help_uri']), ('QG022', 'warning', HELP))
            self.assertEqual(d['module'], 'crate::' + d['rule'])
            self.assertIn(d['module'], d['message'])
            self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + HELP)
            self.assertEqual(d['help'], HELP.replace('master', '86813b39ba50c00189b926cfbf6f0d57c764bc05'))
        kinds = {m['module']: m['kind'] for m in report['modules']}
        self.assertEqual(len(kinds), 15)
        self.assertEqual({name for name, kind in kinds.items() if kind == 'branch'}, {
            'crate::Abstraction', 'crate::Implementation', 'crate::Specifications',
            'crate::abstraction', 'crate::implementation', 'crate::specifications'})
        self.assertEqual(kinds['crate::implementation::totals'], 'nested')
        self.assertEqual(kinds['crate::queries::specifications'], 'nested')
        self.assertEqual(kinds['crate::Amount'], 'type-file')
        inventory = clients.inventory()
        self.assertTrue(all(k.startswith('layout_') for k in inventory))
        self.assertEqual(len(inventory), 15)
        self.assertEqual(sum(kind == 'допуск' for _, kind, _ in inventory.values()), 9)
        self.assertTrue(all(g == ('022',) and k in ('допуск', 'предупреждение') for g, k, _ in inventory.values()))
        self.assertEqual({link for _, kind, link in inventory.values() if kind == 'предупреждение'},
                         {f'layout/src/Example.Domain/{d["path"]}#L{d["line"]}' for d in report['diagnostics']})

    def test_text_cli_preserves_warnings_without_failing(self):
        process = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers.layout', clients.SRC],
                                 cwd=ROOT, encoding='utf-8', capture_output=True)
        self.assertEqual((process.returncode, process.stderr), (0, ''))
        self.assertEqual(process.stdout.splitlines(), [
            f'lib.rt:{d["line"]}:{d["column"]}: warning QG022: {d["formatted"]} ({d["help"]})'
            for d in layout.analyze(clients.SRC)['diagnostics']])

    def test_real_domain_projects_use_transparent_type_files(self):
        for suite, name, leaves in [('identity', 'Journal', ['Amount', 'AdvanceValidator']),
                                    ('transitions', 'Ledger', ['Status', 'FreshValidator', 'ClosingAssertion'])]:
            root = ROOT / f'parity/{suite}/BC-{name}/src/{name}.Domain'
            with self.subTest(name=name):
                result = layout.analyze(root)
                self.assertEqual((result['root'], result['diagnostics']), ('I' + name + '.rt', []))
                self.assertEqual([(m['module'], m['kind'], m['source']) for m in result['modules']],
                                 [('crate::' + leaf, 'type-file', leaf + '.rt') for leaf in leaves])
                self.assertEqual(cli(root), (0, f'{name}.Domain: QG022 passed ({len(leaves)} explicit modules)\n', ''))


class LayoutTests(unittest.TestCase):
    def project(self, files):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name) / 'src/Example.Domain'
        root.mkdir(parents=True)
        (root / 'BUILD.bazel').write_bytes(b'fail("not evaluated")\xff')
        for name, data in files.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data if isinstance(data, bytes) else data.encode())
        return root

    def invalid(self, root, reason):
        code, out, err = cli(root, '--json')
        self.assertEqual((code, out), (2, ''))
        self.assertIn(reason, err)

    def test_root_only_and_ignored_non_module_text(self):
        root = self.project({'odd/Arbitrary.rt': '// mod bad;\nfn f() { assert!(true, "mod bad;"); }'})
        self.assertEqual(layout.analyze(root), {'project': 'Example.Domain', 'root': 'odd/Arbitrary.rt',
                                               'modules': [], 'diagnostics': []})

    def test_prefix_is_the_first_actual_segment_not_a_path_fragment(self):
        root = self.project({'other/Root.rt': 'mod r#implementation { mod child; } pub(crate) mod service;',
                             'other/implementation/child/mod.rt': 'mod service { mod outside {} }',
                             'other/service.rt': 'mod Specifications {}'})
        result = layout.analyze(root)
        self.assertEqual([d['rule'] for d in result['diagnostics']], ['service'])
        self.assertEqual(result['diagnostics'][0]['path'], 'other/Root.rt')
        modules = {m['module']: m['source'] for m in result['modules']}
        self.assertEqual(modules['crate::implementation::child::service::outside'], 'other/implementation/child/mod.rt')
        self.assertEqual(modules['crate::service::Specifications'], 'other/service.rt')

    def test_explicit_context_cannot_own_another_projects_root(self):
        for folder in ('BC-Example', 'bc-example', 'BC-ExampleExtra'):
            temp = tempfile.TemporaryDirectory()
            self.addCleanup(temp.cleanup)
            root = Path(temp.name) / folder / 'src/Example.Domain'
            root.mkdir(parents=True)
            (root / 'lib.rt').write_bytes(b'mod abstraction {}')
            issues = layout.analyze(root)['diagnostics']
            expected = [('QG022', 'context', 'crate')] if folder.endswith('Extra') else []
            self.assertEqual([(i['id'], i['rule'], i['module']) for i in issues], expected)

    def test_private_and_restricted_visibility_and_utf8_byte_columns(self):
        line = '/* сумма */ pub(super) mod wrong {}'
        root = self.project({'main.rt': 'mod wrong_one {}\n' + line + '\npub(crate) mod Wrong {}'})
        issues = layout.analyze(root)['diagnostics']
        self.assertEqual([(d['line'], d['column'], d['rule']) for d in issues],
                         [(1, 5, 'wrong_one'), (2, line.encode().index(b'wrong') + 1, 'wrong'), (3, 16, 'Wrong')])

    def test_leaf_accepts_one_named_type_and_methods_not_a_namespace(self):
        for code in ('struct T; impl T { fn make() -> Self { T } }', 'pub enum T { One, Two }',
                     'pub(crate) trait T { fn f(&self); }', 'union T { n: i32 }'):
            with self.subTest(code=code):
                result = layout.analyze(self.project({'lib.rt': 'mod T;', 'T.rt': code}))
                self.assertEqual(result['diagnostics'], [])
                self.assertEqual(result['modules'][0]['kind'], 'type-file')
        for code in ('struct T; enum Other {}', 'struct T; mod another {}', 'struct T; fn free() {}',
                     'struct Other;', 'struct t;', 'type T = u32;', 'pub use other::T;', 'impl T {}'):
            with self.subTest(code=code):
                result = layout.analyze(self.project({'lib.rt': 'mod T;', 'T.rt': code}))
                self.assertEqual([d['rule'] for d in result['diagnostics']], ['T'])
        for files in ({'lib.rt': 'mod T { struct T; }'}, {'lib.rt': 'mod T;', 'T/mod.rt': 'struct T;'}):
            self.assertEqual([d['rule'] for d in layout.analyze(self.project(files))['diagnostics']], ['T'])

    def test_missing_ambiguous_duplicate_disconnected_or_cyclic_input(self):
        for files, reason in [({'root.rt': 'mod bad {} mod specifications;'}, 'missing .rt source'),
                              ({'root.rt': 'mod implementation { mod absent; }'}, 'crate::implementation::absent'),
                              ({'root.rt': 'mod x;', 'x.rt': '', 'x/mod.rt': ''}, 'Ambiguous module'),
                              ({'root.rt': 'mod x {} mod r#x {}'}, 'duplicate module'),
                              ({'root.rt': 'mod x; mod x {}', 'x.rt': ''}, 'duplicate module'),
                              ({'root.rt': 'mod x; mod x;', 'x.rt': ''}, 'multiple trees'),
                              ({'root.rt': 'mod x {}', 'other.rt': 'struct B;'}, 'disconnected'),
                              ({'a.rt': 'mod b;', 'b.rt': 'mod a;'}, 'Cyclic module')]:
            with self.subTest(files=files):
                self.invalid(self.project(files), reason)

    def test_no_path_overrides_conditionals_local_modules_or_item_macros(self):
        for code, reason in [('#[path = "../X.rt"] mod specifications;', 'attribute path'),
                             ('#[cfg_attr(test, path="x.rt")]mod x;', 'attribute cfg_attr'),
                             ('mod implementation { #[cfg(test)] mod x {} }', 'attribute cfg'),
                             ('#![cfg(test)] pub mod specifications {}', 'attribute cfg'),
                             ('fn f() { mod nested {} }', 'block-local module'),
                             ('include!("../other.rt");', 'item macro'), ('mod abstraction { make!{} }', 'item macro')]:
            with self.subTest(code=code):
                self.invalid(self.project({'root.rt': code}), reason)

    def test_invalid_project_empty_input_syntax_and_nested_build(self):
        root = self.project({})
        for folder in ('Example.domain', 'Example.Domain.Tests', 'Example.Api', '9.Domain'):
            self.invalid(root.with_name(folder), 'src/X.Domain')
        self.invalid(root.parent.parent / 'Example.Domain', 'src/X.Domain')
        self.invalid(root, 'Expected .rt sources')
        self.invalid(self.project({'root.rt': '#![dialect(Rust)]\n// no items'}), 'Empty domain root')
        self.invalid(self.project({'root.rt': 'mod {'}), 'Unsupported syntax')
        self.invalid(self.project({'root.rt': b'\xff'}), 'utf-8')
        self.invalid(self.project({'root.rt': 'mod role;', 'role/BUILD': '', 'role/mod.rt': ''}), 'nested BUILD')

    def test_local_tree_does_not_follow_links(self):
        root = self.project({'lib.rt': 'mod x;'})
        other = root.parent.parent / 'other'
        other.mkdir()
        (other / 'mod.rt').write_bytes(b'struct X;')
        link_directory(root / 'x', other)
        self.invalid(root, 'found link')
        alias = root.with_name('Alias.Domain')
        link_directory(alias, other)
        self.invalid(alias, 'local project directory')
