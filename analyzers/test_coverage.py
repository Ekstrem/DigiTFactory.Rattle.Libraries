"""Exercise the same domain and test sources used by the native Journal target."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from . import coverage


SRC = Path(__file__).resolve().parents[1] / 'parity/identity/BC-Journal/src'
HAPPY = 'record_when_positive_emits_journal_amount'
BLOCK = 'record_rejects_positive_when_amount_is_zero'
ORDER = 'record_when_rejected_between_writes_preserves_the_previous_version'
ADVANCE = 'record_rejects_advance_validator_when_version_does_not_increase'
CRATE = 'dtf_journal_domain_tests'
LOG = ''.join(f'ok      {CRATE}::tests::{name}\n' for name in (HAPPY, BLOCK, ORDER, ADVANCE))


class CoverageTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name) / 'Journal.Domain.Tests'
        self.root.mkdir()
        self.domain = self.root.with_name('Journal.Domain')
        self.domain.mkdir()
        self.typed = (SRC / self.domain.name / 'IJournal.rt').read_text(encoding='utf-8')
        # Also retain the original one-predicate controls, without the typed command.
        self.code = self.typed.replace('.validator(&Advance)', '.without_command_validation()')
        self.tests = (SRC / self.root.name / 'tests.rt').read_text(encoding='utf-8')
        self.only = self.tests[:self.tests.index('#[test]\nfn ' + ORDER)]

    def scan(self, tests=None, code=None, log=None):
        (self.domain / 'IJournal.rt').write_text(self.code if code is None else code, encoding='utf-8')
        (self.root / 'tests.rt').write_text(self.tests if tests is None else tests, encoding='utf-8')
        return coverage.analyze(self.root, 'journal_domain', CRATE if log is not None else None, log)

    def missing(self, expected, *args, **kwargs):
        [issue] = self.scan(*args, **kwargs)['diagnostics']
        self.assertEqual(issue['id'], 'QG702')
        self.assertEqual(issue['severity'], 'error')
        self.assertNotIn('line', issue)
        self.assertEqual(issue['missing'], expected)
        self.assertIn('#qg-702', issue['help_uri'])

    def test_journal_inventory_and_all_executed_checks(self):
        result = coverage.analyze(SRC / self.root.name, 'journal_domain', CRATE, LOG + 'ok dtf_other::tests::extra\n')
        self.assertTrue(result['executed'])
        self.assertFalse(result['diagnostics'])
        self.assertEqual(result['operations']['record']['invariants'], ['advance_validator', 'positive'])
        self.assertEqual({w['invariant']: [d['test'] for d in w['checks']] for w in result['witnesses']},
                         {None: [HAPPY, ORDER], 'positive': [BLOCK], 'advance_validator': [ADVANCE]})
        self.assertFalse(self.scan()['executed'])

    def test_standalone_validator_roles_are_not_business_coverage_obligations(self):
        extra = '''mod checks { use dtf_seedworks::*;
            struct LimitValidator; impl ResultValidator<C,V,R> for LimitValidator {}
            struct LimitAssertion; impl ResultAssertion<C,V,R> for LimitAssertion {}
            struct RowValidator; impl EntityValidator<C,V> for RowValidator {}
            struct PostValidator; impl OperationValidator<C,V> for PostValidator {}
        }'''
        report = self.scan(code=self.code + extra)
        self.assertFalse(report['diagnostics'])
        self.assertEqual(report['operations']['record']['invariants'], ['positive'])

    def test_typed_rule_requires_its_real_reason_and_one_matching_executed_test(self):
        target = self.domain / 'AdvanceValidator.rt'
        src = (SRC / self.domain.name / target.name).read_text(encoding='utf-8')
        target.write_text(src, encoding='utf-8')
        self.assertEqual(self.scan(code=self.typed, log=LOG)['diagnostics'], [])
        with self.assertRaises(ValueError):
            self.scan(code=self.typed, log=LOG.replace(ADVANCE, 'another_case'))
        for change in (self.tests.replace(ADVANCE, 'record_rejects_advance_when_same'),
                       self.tests.replace('version must advance', 'wrong'), self.only):
            self.missing(['record:verify_invariants(advance_validator)'], change, self.typed)
        self.missing(['unregistered specification: AdvanceValidator.rt:crate::AdvanceValidator::AdvanceValidator'])
        for new in ('"other".into()', 'format!("version must advance")'):
            target.write_text(src.replace('"version must advance".to_string()', new), encoding='utf-8')
            self.missing(['record:verify_invariants(advance_validator)'], code=self.typed)
        target.write_text(src.replace('::Exception(', '::WithWarnings('), encoding='utf-8')
        self.missing(['record:verify_invariants(advance_validator)'], code=self.typed)

    def test_typed_and_function_names_and_reasons_cannot_hide_each_other(self):
        target = self.domain / 'AdvanceValidator.rt'
        src = (SRC / self.domain.name / target.name).read_text(encoding='utf-8')
        target.write_text(src, encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'ambiguous predicate names'):
            self.scan(code=self.typed.replace('fn positive(', 'fn advance_validator(').replace('&positive', '&advance_validator'))
        self.missing(['record:verify_invariants(advance_validator)', 'record:verify_invariants(positive)'],
                     code=self.typed.replace('positive amount required', 'version must advance'))

    def test_missing_operation_or_invariant_is_not_a_name_match(self):
        i = self.only.index('#[test]\nfn ' + BLOCK)
        self.missing(['record:verify_invariants(positive)'], self.only[:i])
        self.missing(['record:verify'], self.only.replace(HAPPY, 'unrecord_when_positive_emits_journal_amount'))
        self.missing(['record:verify_invariants(positive)'], self.only.replace('rejects_positive', 'rejects_nonpositive'))
        self.missing(['record:verify', 'record:verify_invariants(positive)'], self.only.replace('#[test]', ''))

    def test_return_substitution_cannot_remove_an_operation_from_coverage(self):
        (self.domain / 'types.rt').write_text('pub type Response = dtf_seedworks::AggregateResult<crate::Field>;',
                                              encoding='utf-8')
        code = self.code.replace('mod Amount;', 'mod Amount; mod types;').replace('-> AggregateResult<Field>', '-> types::Response')
        self.assertEqual(self.scan(code=code)['operations']['record']['invariants'], ['positive'])
        self.missing(['record:verify'], self.only.replace(HAPPY, 'other_when_ok'), code=code)
        for bad in (code.replace('-> types::Response', '-> bool').replace('.finish()', '.finish().event().is_some()'),
                    code.replace('AggregateOperation::commit(old, &next)', 'other(old, &next)')):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'fix domain diagnostics'):
                self.scan(code=bad)

    def test_legacy_execution_cannot_hide_behind_a_green_operation_or_reexport(self):
        facade = self.domain / 'compatibility.rt'
        exports = 'pub use dtf_seedworks::legacy::{NamedAggregate as Routes, validate_command as check};'
        code = self.code + 'mod compatibility; use compatibility::{Routes, check};'
        for extra in ('fn helper() -> Result<AggregateResult<Field>, E> { check(old,next,rules) }',
                      'pub fn dispatch() { let r = Routes::create_instance(m,s); r.get(name).unwrap().handle(m,c,s); }'):
            with self.subTest(extra=extra):
                facade.write_text(exports, encoding='utf-8')
                with self.assertRaisesRegex(ValueError, 'fix domain diagnostics'):
                    self.scan(code=code + extra, log=LOG)
                facade.write_text(exports.replace('dtf_seedworks', 'other'), encoding='utf-8')
                self.assertEqual(self.scan(code=code + extra, log=LOG)['diagnostics'], [])
        for replacement in ('dtf_seedworks::legacy::validate_command(a,b,rules).unwrap()',
                            'route.get("record").unwrap().handle(a,b,c)'):
            self.missing(['record:verify'], self.only.replace('record(&Model::empty([2; 16]), metadata(), 15)', replacement))

    def test_split_sources_and_explicit_aliases_are_supported(self):
        i = self.only.index('#[test]\nfn ' + BLOCK)
        imports = self.only.split('#[test]')[0]
        (self.root / 'extra.rt').write_text((imports + self.only[i:]).replace('AggregateCoverage,', 'AggregateCoverage as Gate,')
            .replace('AggregateCoverage::', 'Gate::').replace('Field, record', 'Field, record as change')
            .replace('= record(', '= change('), encoding='utf-8')
        self.assertEqual(self.scan(self.only[:i])['diagnostics'], [])

    def test_ignored_result_dead_or_shadowed_call_is_not_evidence(self):
        check = 'AggregateCoverage::verify(&result).unwrap();'
        for bad in ['let _ = AggregateCoverage::verify(&result);', 'if false { ' + check + ' }',
                    'return; ' + check, 'let _ = || ' + check, '/* ' + check + ' */',
                    'struct AggregateCoverage; ' + check, 'let result = other(); ' + check,
                    'let result = other(); dtf_testing::AggregateCoverage::verify(&result).unwrap();',
                    '#[cfg(any())] ' + check, 'let name = "AggregateCoverage::verify";']:
            with self.subTest(bad=bad):
                self.missing(['record:verify'], self.only.replace(check, bad))
        self.missing(['record:verify'], self.only.replace('= record(&Model', '= other::record(&Model'))
        self.missing(['record:verify'], self.only.replace('let result = record(&Model', 'let mut result = record(&Model'))

    def test_unrelated_or_ambiguous_block_reason_is_not_evidence(self):
        self.missing(['record:verify_invariants(positive)'], self.only.replace('positive amount required', 'wrong'))
        extra = 'fn second(_: &Model<Field>, _: &Model<Field>) -> Check { Check::Block("positive amount required".into()) }'
        changed = self.code.replace('.finish()', '.validate_state(&second).finish()') + extra
        self.missing(['record:verify_invariants(positive)', 'record:verify_invariants(second)'], code=changed)
        self.missing(['record:verify_invariants(positive)'], code=self.code.replace('Check::Block', 'Check::Warn'))

    def test_explicit_local_imports_are_not_external_gates_or_operations(self):
        for prefix in ('crate', 'self', 'super'):
            for crate in ('journal_domain', 'dtf_testing'):
                changed = self.only.replace('use ' + crate, 'use ' + prefix + '::' + crate)
                with self.subTest(prefix=prefix, crate=crate):
                    self.assertNotEqual(changed, self.only)
                    self.missing(['record:verify', 'record:verify_invariants(positive)'], changed)

    def test_adding_a_business_method_or_check_cannot_silently_pass(self):
        method = self.code[self.code.index('pub fn record'):].replace('record(', 'reverse(')
        self.missing(['reverse:verify', 'reverse:verify_invariants(positive)'], code=self.code + method)
        extra = 'fn forgotten(_: &Model<Field>, _: &Model<Field>) -> Check { Check::Pass }'
        self.missing(['unregistered Check: IJournal.rt:forgotten'], code=self.code + extra)
        self.missing(['record:verify_invariants(forgotten)'],
                     code=self.code.replace('.finish()', '.validate_state(&forgotten).finish()') + extra)
        self.missing(['record:verify_invariants(positive)'], code=self.code.replace('positive amount required', 'different'))

    def test_unknown_registrations_empty_inventory_and_ambiguous_operations_stop_analysis(self):
        for code in ['', 'fn private() {}', self.code.replace('&positive', '&other'),
                     self.code.replace('&positive', '&|_, _| Check::Pass'), self.code + self.code, 'fn broken(']:
            with self.subTest(code=code), self.assertRaises(ValueError):
                self.scan(code=code)
        with self.assertRaises(ValueError):
            self.scan(self.tests + self.tests)

    def test_only_complete_unambiguous_native_results_count(self):
        for log in ['', LOG + LOG, LOG.replace('ok', 'ignored', 1), LOG.replace(ORDER, 'another_case'),
                    LOG.replace(CRATE, CRATE + 'x', 1), LOG.replace('::tests::', '::foreign::', 1),
                    LOG + 'FAILED ' + CRATE + '::tests::' + BLOCK, LOG.splitlines()[0], LOG.replace('ok', 'skip')]:
            with self.subTest(log=log), self.assertRaises(ValueError):
                self.scan(log=log)

    def test_wrong_project_nested_package_or_invalid_source_cannot_pass(self):
        for root in (self.domain, self.root.with_name('Journal.domain.tests'), self.root.with_name('x.IntegrationTests')):
            with self.assertRaisesRegex(ValueError, 'X.Domain.Tests'):
                coverage.analyze(root, 'journal_domain')
        with self.assertRaises(ValueError):
            self.scan('fn broken(')
        nested = self.root / 'nested'
        nested.mkdir()
        (nested / 'BUILD').touch()
        with self.assertRaisesRegex(ValueError, 'nested BUILD'):
            self.scan()

    def test_cli_separates_static_evidence_execution_and_failures(self):
        self.scan()
        def cli(*extra):
            output, error = io.StringIO(), io.StringIO()
            with redirect_stdout(output), redirect_stderr(error):
                code = coverage.main([str(self.root), '--domain-crate', 'journal_domain', *extra])
            return code, output.getvalue(), error.getvalue()
        native = self.root.parent / 'log'
        native.write_text(LOG, encoding='utf-8')
        self.assertEqual(cli('--log', str(native))[0], 2)
        self.assertEqual(cli('--test-crate', CRATE)[0], 2)
        self.assertIn('syntax only', cli()[1])
        self.assertIn('executed', cli('--log', str(native), '--test-crate', CRATE)[1])
        self.scan('// <auto-generated />\n' + self.tests)
        code, output, error = cli('--json')
        self.assertEqual((code, error), (1, ''))
        self.assertEqual(json.loads(output)['diagnostics'][0]['id'], 'QG702')
        self.assertIn('error QG702:', cli()[1])


if __name__ == '__main__':
    unittest.main()
