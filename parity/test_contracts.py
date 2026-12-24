import unittest

from contracts import correct_failure, help_link, inventory, location


class CompilerControls(unittest.TestCase):
    def test_require_named_source_and_marked_line(self):
        name = 'unchecked_local'
        line = location(name)
        log = (f'error: expected `&DomainEvent<Scalar>`, found `Option<&DomainEvent<Scalar>>`\n'
               f' --> parity/compile/src/{name}.rt:{line}:17\n')
        self.assertTrue(correct_failure(name, 1, log))
        self.assertFalse(correct_failure(name, 1, log.replace(name, 'unchecked_publish')))
        self.assertFalse(correct_failure(name, 1, log.replace(f':{line}:', ':1:')))
        self.assertFalse(correct_failure(name, 1, log.replace('Option', 'NotAnEvent')))
        self.assertFalse(correct_failure(name, 1, log + 'error: another error\n'))
        self.assertFalse(correct_failure(name, 0, log))
        self.assertFalse(correct_failure(name, 2, log))

    def test_missing_dependency_is_not_a_rejection(self):
        self.assertFalse(correct_failure('missing_state', 1, 'ERROR: target is missing'))
        self.assertFalse(correct_failure('direct_result', 1, 'error: private field `decision`'))

    def test_only_the_hidden_decision_of_the_real_result_counts(self):
        name = 'direct_result'
        log = ('error: `AggregateResult<Scalar>` has no visible field `decision`\n'
               f' --> parity/compile/src/{name}.rt:{location(name)}:23\n')
        self.assertTrue(correct_failure(name, 1, log))
        self.assertFalse(correct_failure(name, 1, log.replace('decision', 'outcome')))
        self.assertFalse(correct_failure(name, 1, log.replace('AggregateResult', 'OtherResult')))

    def test_each_gate_has_both_controls(self):
        controls = inventory()
        for gate in ('017', '018', '023', '112', '311'):
            self.assertEqual({kind for gates, kind, _ in controls.values() if gate in gates},
                             {'допуск', 'отказ'})

    def test_qg018_requires_specific_type_mismatch_and_help_section(self):
        name = 'success_for_rejection'
        log = (f'error: expected `Check`, found `Outcome`\n'
               f' --> parity/compile/src/{name}.rt:{location(name)}:5\n')
        self.assertTrue(correct_failure(name, 1, log))
        self.assertFalse(correct_failure(name, 1, log.replace('Outcome', 'bool')))
        self.assertTrue(help_link('018').endswith('/01-domain.md#qg-018'))


if __name__ == '__main__':
    unittest.main()
