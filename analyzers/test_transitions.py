"""Mutation controls for the same Ledger domain and test target as the native run."""

import io
import json
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from . import coverage


SRC = Path(__file__).resolve().parents[1] / 'parity/transitions/BC-Ledger/src'
LIFECYCLE = 'ledger_lifecycle_covers_every_pair'
TESTS = ['open_when_empty_records_active_status', 'open_rejects_fresh_validator_when_active',
         'close_when_active_records_closed_status', 'close_rejects_closing_assertion_when_empty', LIFECYCLE]
CRATE = 'dtf_ledger_domain_tests'
LOG = ''.join(f'ok     {CRATE}::tests::{name}\n' for name in TESTS)


class Transitions(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        copy = shutil.copytree(SRC, Path(work.name) / 'src')
        self.root = copy / 'Ledger.Domain.Tests'
        self.domain = copy / 'Ledger.Domain'
        self.contract = self.root / 'transitions.json'
        self.table = self.contract.read_text(encoding='utf-8')
        self.tests = (self.root / 'tests.rt').read_text(encoding='utf-8')
        i = self.tests.index('#[test]\nfn ' + LIFECYCLE)
        self.prefix, self.trace = self.tests[:i], self.tests[i:]

    def scan(self, *, code=None, table=None, log=None):
        if code is not None:
            (self.root / 'tests.rt').write_text(code, encoding='utf-8')
        if table is not None:
            self.contract.write_text(json.dumps(table), encoding='utf-8')
        return coverage.analyze(self.root, 'ledger_domain', CRATE if log is not None else None, log,
                                check_transitions=True)

    def issue(self, expected, **kwargs):
        [item] = self.scan(**kwargs)['diagnostics']
        self.assertEqual((item['id'], item['severity']), (expected, 'error'))
        self.assertTrue(item['missing'])
        self.assertTrue(item['help_uri'].endswith('#qg-' + expected[2:]))
        return item['missing']

    def test_six_distinct_pairs_two_stages_and_separate_invariant_tests(self):
        result = self.scan()
        self.assertFalse(result['executed'])
        self.assertFalse(result['diagnostics'])
        self.assertEqual(result['tests'], sorted(TESTS))
        self.assertEqual([w['checks'][0]['test'] for w in result['witnesses']], TESTS[2:4] + TESTS[:2])
        self.assertEqual(result['operations']['open']['stages'], [{'command': ['fresh_validator'], 'state': []}])
        self.assertEqual(result['operations']['close']['stages'], [{'command': [], 'state': ['closing_assertion']}])
        matrix = result['transitions']
        self.assertEqual((matrix['initial'], matrix['classifier']), ('empty', 'phase'))
        self.assertEqual(len(matrix['pairs']), 6)
        steps = matrix['traces'][LIFECYCLE]['steps']
        self.assertEqual([(s['from'], s['operation'], s.get('to'), s.get('reject')) for s in steps], [
            ('empty', 'close', None, 'closing_assertion'), ('empty', 'open', 'active', None),
            ('active', 'open', None, 'fresh_validator'), ('active', 'close', 'closed', None),
            ('closed', 'close', None, 'closing_assertion'), ('closed', 'open', None, 'fresh_validator')])
        # A bad command name or version could trigger the same guard for another reason.
        # Independent Ledger inputs: check the command and time, including on rejected steps.
        self.assertEqual(re.findall(r'(\w+)\(trace.current\(\), metadata\("(\w+)", (\d+)\)\);', self.trace),
                         [(s['operation'], s['operation'].title(), str(v))
                          for s, v in zip(steps, (12, 42, 57, 93, 121, 177))])
        self.assertTrue(self.scan(log=LOG)['executed'])

    def test_missing_and_additional_states_operations_and_edges_fail(self):
        for key in ('initial', 'remove_state', 'new_state', 'remove_op', 'new_op', 'target', 'no_success'):
            table = json.loads(self.table)
            ops = table['operations']
            edges = ops['open']['transitions']
            if key == 'initial': table['initial'] = 'other'
            if key == 'remove_state': table['states'].remove('active')
            if key == 'new_state': table['states'].append('other')
            if key == 'remove_op': del ops['open']
            if key == 'new_op': ops['undo'] = ops['open']
            if key == 'target': edges['empty']['to'] = 'absent'
            if key == 'no_success': edges['empty'] = edges['closed']
            with self.subTest(key=key): self.issue('QG019', table=table)
        for op in ('open', 'close'):
            for state in ('empty', 'active', 'closed'):
                table = json.loads(self.table)
                del table['operations'][op]['transitions'][state]
                self.assertIn(f'{state}/{op}: missing or unknown source state', self.issue('QG019', table=table))

    def test_guard_substitution_stage_movement_and_unowned_reasons_fail(self):
        for key in ('moved', 'removed', 'extra', 'wrong', 'cause', 'case'):
            table = json.loads(self.table)
            op = table['operations']['open']
            block = op['transitions']['active']
            if key == 'moved': op['state'] = op['command']; op['command'] = []
            if key == 'removed': op['command'] = []
            if key == 'extra': op['command'].append('other')
            if key == 'wrong': block['reject'] = 'closing_assertion'
            if key == 'cause': block['reason'] = 'active ledger required'
            if key == 'case': block['reason'] = 'Ledger already opened'
            with self.subTest(key=key): self.issue('QG019', table=table)

    def test_domain_reordering_and_branch_union_do_not_satisfy_the_expected_guard(self):
        file = self.domain / 'ILedger.rt'
        code = file.read_text(encoding='utf-8')
        start = code.index('    AggregateOperation::commit')
        end = code.index('\n}', start)
        commit = code[start:end]
        # Each arm is itself legal, but the merged set of guards is misleading.
        branch = 'if metadata.version > 20 {\n' + commit + '\n    } else {\n' + \
                 '        AggregateOperation::commit(old, &next).without_validation()\n    }'
        file.write_text(code[:start] + branch.replace('metadata.version', 'next.key().version') + code[end:], encoding='utf-8')
        self.issue('QG019')
        file.write_text(code.replace('validator(&Fresh)\n        .without_state_assertions()',
                                     'without_validation()'), encoding='utf-8')
        self.assertEqual([d['id'] for d in self.scan()['diagnostics']], ['QG702', 'QG019'])

    def test_guard_failure_literal_must_match_source_and_an_isolated_test(self):
        path = self.domain / 'ClosingAssertion.rt'
        code = path.read_text(encoding='utf-8')
        for changed in (code.replace('::Exception(', '::WithWarnings('), code.replace('active ledger', 'another ledger')):
            path.write_text(changed, encoding='utf-8')
            self.assertEqual([d['id'] for d in self.scan()['diagnostics']], ['QG702', 'QG019'])

    def test_neither_a_missing_nor_a_substituted_trace_can_pass(self):
        self.issue('QG605', code=self.prefix)
        for old, new in [('phase, "empty"', 'other, "empty"'), ('phase, "empty"', 'phase, "closed"'),
                         ('TransitionTrace::new', 'Other::new'), ('trace.current()', '&before'),
                         ('trace.current()', 'other.current()'), ('close(trace', 'foreign::close(trace'),
                         ('&reopened', '&duplicate'), ('&reopened', 'reopened'), ('&closed', '&opened'),
                         ('trace.accept', 'trace.reject'), ('trace.reject', 'other.reject'), ('let opened', 'let mut opened'),
                         ('"empty", "active"', '"empty", "closed"'), ('"active", "closed"', '"empty", "closed"'),
                         ('ledger already opened', 'active ledger required'), ('active ledger required', ''),
                         ('.unwrap();', ';'), ('#[test]', '#[should_panic]\n#[test]'), ('#[test]', '#[test]\n#[ignore]'),
                         ('let closed', 'return; let closed'), ('let opened', '#[cfg(test)] let opened'),
                         ('let opened', 'skip!(); let opened'), ('let duplicate', 'let opened')]:
            with self.subTest(old=old, new=new):
                changed = self.trace.replace(old, new, 1)
                self.assertNotEqual(changed, self.trace)
                self.issue('QG605', code=self.prefix + changed, log=LOG)

    def test_repeated_rejection_does_not_cover_a_different_pair(self):
        changed = self.trace.replace('let reopened = open(', 'let reopened = close(').replace(
            '&reopened, "closed", "ledger already opened"', '&reopened, "closed", "active ledger required"')
        self.assertEqual(self.issue('QG605', code=self.prefix + changed), ['closed/open: no lifecycle witness'])

    def test_no_lifecycle_credit_for_shadowed_local_modules_but_explicit_aliases_work(self):
        aliased = self.tests.replace('use dtf_testing::TransitionTrace;', 'use dtf_testing::TransitionTrace as T;')
        aliased = aliased.replace('TransitionTrace::new', 'T::new')
        self.assertFalse(self.scan(code=aliased)['diagnostics'])
        for wrong in ('other::', 'self::dtf_testing::', 'crate::dtf_testing::'):
            self.issue('QG605', code=aliased.replace('dtf_testing::TransitionTrace', wrong + 'TransitionTrace'))
        # A local dtf_testing masks *both* the coverage gates and the trace.
        issues = self.scan(code='mod dtf_testing {}\n' + aliased)['diagnostics']
        self.assertEqual([item['id'] for item in issues], ['QG702', 'QG605'])

    def test_lifecycle_does_not_replace_an_invariant_test_and_vice_versa(self):
        for name in TESTS[:-1]:
            self.issue('QG702', code=self.tests.replace('fn ' + name, '#[should_panic]\nfn ' + name))
        self.assertFalse(coverage.analyze(SRC / self.root.name, 'ledger_domain')['diagnostics'])
        table = json.loads(self.table)
        table['tests'] = []
        missing = self.issue('QG605', code=self.tests, table=table)
        self.assertEqual(len(missing), 6)

    def test_two_paths_start_at_initial_and_each_declared_test_is_required(self):
        table = json.loads(self.table)
        table['tests'].append('another_lifecycle_test')
        self.assertEqual(self.issue('QG605', table=table), ['another_lifecycle_test: missing lifecycle test'])
        stop = self.trace.index('    let opened')
        second = self.trace[:stop].replace(LIFECYCLE, 'another_lifecycle_test') + '}\n'
        first = self.trace[:self.trace.index('    let premature')] + self.trace[stop:]
        result = self.scan(code=self.prefix + first + second, log=LOG + f'ok {CRATE}::tests::another_lifecycle_test\n')
        self.assertFalse(result['diagnostics'])
        self.assertEqual(len(result['transitions']['traces']), 2)

    def test_malformed_contract_or_missing_native_evidence_is_an_input_error(self):
        for broken in ('{}', self.table[:-4], self.table.replace('"initial":', '"initial": "active", "initial":'),
                       self.table.replace('"active", "closed"', '"active", "active"'),
                       self.table.replace('"to":', '"else": false, "to":'), self.table.replace('"to": "closed"', '"to": 7'),
                       self.table.replace('"close": {', '"close": {"unexpected": false,'),
                       self.table.replace('"fresh_validator"', '[]'), self.table.replace('"ledger already opened"', '" "')):
            self.contract.write_text(broken, encoding='utf-8')
            with self.subTest(broken=broken), self.assertRaises(ValueError):
                self.scan()
        self.contract.write_text(self.table, encoding='utf-8')
        for log in ('', LOG + LOG, LOG.replace('ok', 'FAILED'), LOG.replace(LIFECYCLE, 'other'),
                    LOG.replace(CRATE, CRATE + 'x'), LOG[:LOG.rfind('ok')]):
            with self.subTest(log=log), self.assertRaisesRegex(ValueError, 'test'):
                self.scan(log=log)

    def test_cli_reports_syntax_execution_gate_failures_and_input_errors_separately(self):
        def cli(*extra):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                status = coverage.main([str(self.root), '--domain-crate', 'ledger_domain', '--transitions', *extra])
            return status, out.getvalue(), err.getvalue()
        self.assertIn('QG019/QG605 syntax only: 3 states, 6 pairs', cli()[1])
        log = self.root / 'run.log'
        log.write_text(LOG, encoding='utf-8')
        args = ('--test-crate', CRATE, '--log', str(log))
        self.assertIn('QG019/QG605 executed:', cli(*args)[1])
        self.assertTrue(json.loads(cli(*args, '--json')[1])['executed'])
        self.contract.write_text(self.table.replace('"to": "closed"', '"to": "absent"'), encoding='utf-8')
        status, out, err = cli(*args)
        self.assertEqual((status, err), (1, ''))
        self.assertIn('error QG019:', out)
        self.assertIn(' | QG: ', out)
        self.contract.write_text('[]', encoding='utf-8')
        self.assertEqual(cli()[:2], (2, ''))


if __name__ == '__main__':
    unittest.main()
