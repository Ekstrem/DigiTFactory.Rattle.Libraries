"""Parser edge cases and CLI/native controls for the QG701 fixture."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from parity.naming import verify
from parity.native import native_tests
from . import naming
from .syntax import Source, field, path, qualified


def cli(*args):
    return subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', *args],
                          cwd=verify.ROOT, capture_output=True, encoding='utf-8')


class Naming(unittest.TestCase):
    def test_all_registered_sources_match_the_native_inventory(self):
        by_file = {}
        for name, target in native_tests().items():
            file, line = target.rsplit('#L', 1)
            by_file.setdefault(file, set()).add((name.split('::')[-1], int(line)))
        for file, entries in by_file.items():
            source = Source((verify.ROOT / 'parity' / file).read_bytes())
            actual = [(path(field(t, 'name')), field(t, 'name').start_point.row + 1)
                      for t in naming.test_functions(source)]
            self.assertCountEqual(actual, entries, file)
            self.assertEqual([d['rule'] for d in naming.diagnostics(source)],
                             [name for name, _ in actual if name.count('_') < 2])

    def test_only_the_identifier_counts_with_one_based_utf8_byte_coordinates(self):
        prefix = '    /* имя */ pub fn '
        code = '''mod parent_with_underscores {
    #[test]
''' + prefix + '''short() {}
    #[test] fn one_gap() {}
    #[test] fn r#type() {}
    #[test] fn a_b_c() {}
    #[test] fn two__() {}
    #[test] fn _x_() {}
    #[test] fn longer_name_than_required() {}
}'''
        hits = list(naming.diagnostics(Source(code.encode())))
        self.assertEqual([(h['rule'], h['line'], h['column']) for h in hits], [
            ('short', 3, len(prefix.encode()) + 1), ('one_gap', 4, 16), ('type', 5, 16)])
        for hit in hits:
            self.assertEqual((hit['id'], hit['severity']), ('QG701', 'warning'))
            self.assertIn('Method_When_Should', hit['message'])
            self.assertTrue(hit['help'].endswith('/07-crosscutting.md#qg-701'))
            self.assertEqual(hit['formatted'], hit['message'] + ' | QG: ' + hit['help_uri'])

    def test_explicit_tests_in_source_order_even_if_the_runner_skips_them(self):
        source = Source(b'''#[test] fn first() {}
            #[cfg(test)] mod outer {
                #[allow(unused)] #[ /* before */ test /* after */ ]
                // still attached
                #[ignore] /* another */ pub fn ignored() {}
                mod inner {
                    #[test] #[test] fn just_once() {}
                    #[cfg(feature = "a")] #[test] fn alternative() {}
                    #[cfg(not(feature = "a"))] #[test] fn alternative() {}
                }
                #[test] #[cfg_attr(test, ignore)] fn last_one_here() {}
            }
            #[test] fn last() {}''')
        tests = list(naming.test_functions(source))
        self.assertTrue(all(node.type == 'function_item' for node in tests))
        self.assertEqual([qualified(node) for node in tests], [
            'first', 'outer::ignored', 'outer::inner::just_once', 'outer::inner::alternative',
            'outer::inner::alternative', 'outer::last_one_here', 'last'])
        self.assertEqual([hit['rule'] for hit in naming.diagnostics(source)],
                         ['first', 'ignored', 'just_once', 'alternative', 'alternative', 'last'])

    def test_attributes_cannot_cross_items_or_leak_into_other_scopes(self):
        source = Source(b'''#[test] mod suite { fn helper() {} }
            fn outside() {}
            #[test] mod external;
            fn ordinary() {}
            #[test] struct Owner;
            fn neighbor() {}
            impl Owner { #[test] fn associated() {} }
            trait T { #[test] fn method() {} }
            fn enclosing() { #[test] fn local() {} mod nested { #[test] fn inner() {} } }
            #[test] fn actual() {}
            fn after() {}''')
        self.assertEqual([qualified(node) for node in naming.test_functions(source)], ['actual'])

    def test_only_a_bare_outer_attribute_not_tokens_in_other_syntax(self):
        source = Source(b'''#![test]
            fn inner_attribute() {}
            // #[test]
            fn line() {}
            /* #[test] fn block() {} */
            const TEXT: &str = r#"#[test] fn literal() {}"#;
            macro_rules! decoy { () => { #[test] fn generated() {} } }
            invoke!(#[test] fn tokens() {});
            #[doc = "#[test]"] fn doc() {}
            #[cfg(test)] fn cfg_only() {}
            #[cfg_attr(test, test)] fn conditional() {}
            #[allow(test)] fn argument() {}
            #[test_case] fn similar() {}
            #[other::test] fn qualified() {}
            #[Test] fn capitalized() {}
            #[test()] fn arguments() {}
            #[test = "test"] fn value() {}''')
        self.assertEqual(list(naming.test_functions(source)), [])
        self.assertEqual(list(naming.diagnostics(source)), [])

    def test_fixture_warns_once_and_exits_successfully_in_both_suites(self):
        source = Source((verify.ROOT / verify.SOURCE).read_bytes())
        self.assertEqual([path(field(t, 'name')) for t in naming.test_functions(source)],
                         ['double_value', 'double_zero_returns_zero'])
        expected = verify.verify_source()  # --suite naming, JSON and the exact warning location
        result = cli(verify.SOURCE)  # default: all
        self.assertEqual((result.returncode, result.stderr), (0, ''))
        self.assertEqual(result.stdout.splitlines(), [
            f'{verify.SOURCE}:9:8: warning QG701: double_value: {expected["formatted"]} ({expected["help"]})'])

    def test_cli_excludes_generated_headers_and_rejects_bad_syntax(self):
        with tempfile.TemporaryDirectory() as directory:
            generated = Path(directory) / 'generated.rt'
            generated.write_text('// <auto-generated />\n#[test] fn short() {}', encoding='utf-8')
            result = cli('--suite', 'naming', '--json', generated)
            self.assertEqual((result.returncode, result.stderr), (0, ''))
            report = json.loads(result.stdout)[generated.as_posix()]
            self.assertEqual((report['excluded'], report['diagnostics']), (['naming: generated header'], []))
            invalid = Path(directory) / 'broken.rt'
            invalid.write_text('#[test] fn broken(', encoding='utf-8')
            result = cli('--suite', 'naming', '--json', directory)
            self.assertEqual((result.returncode, result.stdout), (2, ''))
            self.assertIn('Unsupported syntax', result.stderr)

    def test_native_control_requires_exactly_the_two_executed_tests(self):
        short = 'ok  dtf_naming::tests::double_value\n'
        valid = 'ok\tdtf_naming::tests::double_zero_returns_zero\n'
        verify.verify_log('INFO: tests\n' + valid + short + '2 passed, 0 failed\n')
        for log in (short, valid, short + short + valid, short + valid.replace('ok', 'FAILED'),
                    short + valid + 'ok dtf_other::tests::another_good_name\n',
                    short + valid + 'ok dtf_naming::tests::extra\n',
                    short + valid + 'ignored dtf_naming::tests::unused\n',
                    short.replace('dtf_naming', 'dtf_other') + valid):
            with self.subTest(log=log), self.assertRaises(ValueError):
                verify.verify_log(log)
