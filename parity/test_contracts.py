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
        for gate in ('010', '011', '013', '016', '017', '018', '023', '105', '112', '201', '204', '212', '303', '304', '311', '705'):
            self.assertEqual({kind for gates, kind, _ in controls.values() if gate in gates},
                             {'допуск', 'отказ'})

    def test_context_controls_require_the_exact_missing_role_or_type(self):
        self.assertTrue(help_link('705').endswith('/07-crosscutting.md#qg-705'))
        for name, message, marker in [
                ('foreign_context_root', "`Total` doesn't implement `ContextRoot<Counts>`", 'Counts'),
                ('foreign_context_model', "`Snapshot` doesn't implement `ContextModel<Counts, u32, Total>`", 'Counts'),
                ('foreign_context_aggregate', "`Account` doesn't implement `ContextAggregate<Counts, u32, Total>`", 'ContextAggregate'),
                ('foreign_keyed_event', 'expected `KeyedEvent<Counts, u32, Total>`, found `KeyedEvent<Remote, u32, Total>`', 'Remote'),
                ('unchecked_keyed', 'expected `&DomainEvent<Total>`, found `Option<&DomainEvent<Total>>`', 'Option'),
                ('replace_aggregate_id', '`&mut KeyedEvent<Counts, u32, Total>` has no visible field `aggregate_id`', 'aggregate_id'),
                ('wrong_aggregate_id', 'expected `i64`, found `u32`', 'u32'),
                ('versioned_key_token', "`VersionedKey<u32, i64>` doesn't implement `HasCorrelationToken<[u8; 16]>`", '[u8; 16]')]:
            line = location(name)
            log = f'error: {message}\n --> parity/compile/src/{name}.rt:{line}:12\n'
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for bad in (log.replace(marker, 'Other'), log.replace(name, 'other'), log.replace(f':{line}:', ':2:'),
                            log + 'error: syntax\n'):
                    self.assertFalse(correct_failure(name, 1, bad))

    def test_legacy_rejections_require_exact_context_and_role(self):
        for name, client, port in [('legacy_foreign_scope', 'Foreign', 'BoundedContextScope<Counts, Total>'),
                                   ('legacy_no_role', 'Neither', 'BusinessOperationValidator<Scalar>'),
                                   ('legacy_wrong_role', 'CommandOnly', 'BusinessOperationAssertion<Scalar>')]:
            at = f'\n --> parity/compile/src/{name}.rt:{location(name)}:12\n'
            log = f"error: `{client}` doesn't implement `{port}`" + at
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for bad in (log.replace(port, 'OtherRole'), log.replace(client, 'Fake'), log.replace(name, 'other'),
                            log.replace(f':{location(name)}:', ':2:'), log + 'error: syntax\n'):
                    self.assertFalse(correct_failure(name, 1, bad))

    def test_crud_rejections_require_exact_model_context_and_port(self):
        writer = 'CommandRepository<Counts, Total, Model<Total>, i32>'
        for name, client, port in [('foreign_crud_write', 'Writer', writer), ('crud_query_as_writer', 'Lookup', writer),
                                   ('crud_as_view', 'Lookup', 'ReadRepository<i32, i32>')]:
            at = f'\n --> parity/compile/src/{name}.rt:{location(name)}:12\n'
            log = f"error: `{client}` doesn't implement `{port}`" + at
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for token in (client, port.split('<')[0], 'i32', 'Model<Total>', 'Counts', at):
                    if token in log:
                        self.assertFalse(correct_failure(name, 1, log.replace(token, 'other')))
                self.assertFalse(correct_failure(name, 1, log + 'error: another error\n'))

    def test_validation_controls_bind_roles_context_output_and_decision_boundary(self):
        failures = {
            'entity_as_operation': "`Existing` doesn't implement `OperationValidator<Counts, Total>`",
            'operation_as_entity': "`Start` doesn't implement `EntityValidator<Counts, Total>`",
            'foreign_operation': "`Start` doesn't implement `OperationValidator<Counts, Total>`",
            'typed_as_staged': "`Diagnostic` doesn't implement `BusinessOperationValidator<Total>`",
            'assertion_as_result': "`StateOnly` doesn't implement `ResultValidator<Counts, Total, i32>`",
            'result_as_assertion': "`CommandOnly` doesn't implement `ResultAssertion<Counts, Total, i32>`",
            'wrong_rule_output': "`CustomCode` doesn't implement `ResultValidator<Counts, Total, Outcome>`",
            'report_as_result': 'expected `AggregateResult<Total>`, found `ValidationReport<Counts, Total, Outcome>`',
        }
        for name, message in failures.items():
            at = f'\n --> parity/compile/src/{name}.rt:{location(name)}:12\n'
            log = 'error: ' + message + at
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for other in failures.values():
                    if message != other:
                        self.assertFalse(correct_failure(name, 1, 'error: ' + other + at))
                for token in ('Counts', 'Total', 'Outcome', 'i32', 'Validator', 'Assertion', 'Report'):
                    if token in message:
                        self.assertFalse(correct_failure(name, 1, log.replace(token, 'Different')))
                self.assertFalse(correct_failure(name, 1, log + 'error: imported wrong crate\n'))

    def test_storage_needs_exact_marker_context_and_observer(self):
        for name, owner, trait in [
                ('missing_read_marker', 'PlainReadModel', 'ReadModel<Counts>'),
                ('foreign_read_marker', 'RemoteReadModel', 'ReadModel<Counts>'),
                ('missing_handler_marker', 'ObserverOnly', 'DomainEventHandler<Counts>'),
                ('foreign_handler_marker', 'OtherHandler', 'DomainEventHandler<Counts>'),
                ('missing_projection_observer', 'MarkerOnly', 'EventObserver<Scalar, Error>')]:
            log = (f"error: `{owner}` doesn't implement `{trait}`\n"
                   f' --> parity/compile/src/{name}.rt:{location(name)}:12\n')
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for bad in (log.replace(owner, 'Different'), log.replace(trait, 'Other'),
                            log.replace('Counts', 'Remote').replace('Scalar', 'Field'), log + 'error: syntax\n'):
                    self.assertFalse(correct_failure(name, 1, bad))

    def test_request_refusals_do_not_substitute_the_type_role_or_response(self):
        bound = 'a supertrait, or the bound of an associated type, needs an impl of `Request`'
        impls = {'command_without_request': 'impl CommandRequest for SaveCommand {} // reject',
                 'query_without_request': 'impl QueryRequest for FindQuery {} // reject'}
        reasons = {
            'command_without_request': bound, 'query_without_request': bound,
            'request_without_command_role': "`PlainCommand` doesn't implement `CommandRequest`",
            'request_without_query_role': "`PlainQuery` doesn't implement `QueryRequest`",
            'query_as_command': "`FindQuery` doesn't implement `CommandRequest`",
            'command_as_query': "`SaveCommand` doesn't implement `QueryRequest`",
            'wrong_command_response': 'expected `i32`, found `bool`',
            'wrong_query_response': 'expected `bool`, found `i32`',
        }
        controls = {name: kind for name, (gates, kind, _) in inventory().items() if '201' in gates}
        self.assertEqual(controls, {'typed_command': 'допуск', 'typed_query': 'допуск',
                                    **dict.fromkeys(reasons, 'отказ')})
        self.assertTrue(help_link('201').endswith('/03-application.md#qg-201'))
        for name, reason in reasons.items():
            with self.subTest(name=name):
                at = f' --> parity/compile/src/{name}.rt:{location(name)}:12\n'
                if name in impls:
                    at = f' --> parity/compile/src/{name}.rt:5:1\n  |\n5 | {impls[name]}\n  | ^\n'
                    good = f'error: {bound}\n{at}'
                    self.assertTrue(correct_failure(name, 1, good * 2))
                    for bad in (good.replace(':5:1', ':5:2'), good.split('5 |')[0], good.replace('`Request`', '`Other`'),
                                good.replace(impls[name], 'impl QueryRequest for Other {} // reject'), good + good.split('5 |')[0]):
                        self.assertFalse(correct_failure(name, 1, bad))
                for other in reasons.values():
                    log = f'error: {other}\n{at}'
                    self.assertEqual(correct_failure(name, 1, log), reason == other, other)
                for bad in (reason.replace('`', ''), 'unexpected ' + reason, reason + ' elsewhere'):
                    self.assertFalse(correct_failure(name, 1, f'error: {bad}\n{at}'))

    def test_missing_listener_requires_a_three_argument_constructor(self):
        name = 'missing_observer'
        log = (f'error: expected 3 arguments, found 2\n'
               f' --> parity/compile/src/{name}.rt:{location(name)}:21\n')
        self.assertTrue(correct_failure(name, 1, log))
        for bad in (log.replace('3 arguments', '4 arguments'), log.replace('found 2', 'found 1'),
                    log.replace('arguments', 'parameters'), log.replace('missing_observer', 'missing_command')):
            self.assertFalse(correct_failure(name, 1, bad))

    def test_require_the_private_model_values_field_not_a_missing_method(self):
        name = 'mutate_model'
        log = ('error: `&mut Model<Scalar>` has no visible field `values`\n'
               f' --> parity/compile/src/{name}.rt:{location(name)}:11\n')
        self.assertTrue(correct_failure(name, 1, log))
        self.assertTrue(correct_failure(name, 1, log + log))
        for change in (log.replace('Model<', 'Other<'), log.replace('values', 'clear'),
                       log.replace('field', 'method'), log.replace('&mut ', ''), log.replace(':11', ':18')):
            self.assertFalse(correct_failure(name, 1, change))

    def test_custom_result_requires_the_actual_trait_position_and_source(self):
        log = ('error: expected a trait\n --> parity/compile/src/custom_result.rt:6:6\n  |\n'
               '6 | impl AggregateResult<Scalar> for CustomAggregateResult {} // reject\n'
               '  |      ^^^^^^^^^^^^^^^^^^^^^^^\n')
        self.assertTrue(correct_failure('custom_result', 1, log))
        self.assertTrue(correct_failure('custom_result', 1, log + log))
        for bad in (log.replace('a trait', 'a type'), log.replace('6:6', '6:34'),
                    log.replace('impl AggregateResult', 'impl Other'), log.split('6 |')[0]):
            self.assertFalse(correct_failure('custom_result', 1, bad))

    def test_discard_requires_both_the_correct_stage_and_the_forbidden_method(self):
        log = ('error: no method `without_validation` for `CommandChecks<Scalar>`\n'
               ' --> parity/compile/src/discard_command.rt:8:66\n')
        self.assertTrue(correct_failure('discard_command', 1, log))
        for bad in (log.replace('without_validation', 'finish'), log.replace('CommandChecks', 'StateChecks')):
            self.assertFalse(correct_failure('discard_command', 1, bad))

    def test_missing_stage_is_not_an_arity_error_or_a_different_terminal(self):
        for name, owner, method in [('state_before_command', 'AggregateOperation', 'validate_state'),
                                    ('finish_before_state', 'StateStart', 'finish')]:
            at = f' --> parity/compile/src/{name}.rt:{location(name)}:12\n'
            log = f'error: no method `{method}` for `{owner}<Scalar>`\n' + at
            self.assertTrue(correct_failure(name, 1, log))
            for bad in (log.replace(method + '`', 'other`'), log.replace(owner, 'StateChecks'),
                        'error: expected 4 arguments, found 3\n' + at, log.replace(at, at.replace('.rt:', '2.rt:'))):
                self.assertFalse(correct_failure(name, 1, bad))

    def test_qg018_requires_specific_type_mismatch_and_help_section(self):
        name = 'success_for_rejection'
        log = (f'error: expected `Check`, found `Outcome`\n'
               f' --> parity/compile/src/{name}.rt:{location(name)}:5\n')
        self.assertTrue(correct_failure(name, 1, log))
        self.assertFalse(correct_failure(name, 1, log.replace('Outcome', 'bool')))
        self.assertTrue(help_link('018').endswith('/01-domain.md#qg-018'))

    def test_check_alias_in_an_assertion_is_not_a_failure(self):
        name = 'pass_for_assertion_failure'
        line = location(name)
        log = (f'error: expected `SpecificationFailure`, found `Check`\n'
               f' --> parity/compile/src/{name}.rt:{line}:9\n')
        self.assertTrue(correct_failure(name, 1, log))
        for bad in (log.replace('Check', 'Outcome'), log.replace('SpecificationFailure', 'Outcome'),
                    log.replace(name, 'success_for_typed_failure'), log.replace(f':{line}:', ':9:')):
            self.assertFalse(correct_failure(name, 1, bad))

    def test_only_the_other_stage_or_failure_contract_can_explain_the_rejection(self):
        for name, message, wanted in [
                ('validator_as_assertion', "`CommandOnly` doesn't implement `BusinessOperationAssertion<Scalar>`", 'CommandOnly'),
                ('assertion_as_validator', "`StateOnly` doesn't implement `BusinessOperationValidator<Scalar>`", 'StateOnly'),
                ('success_for_typed_failure', 'expected `SpecificationFailure`, found `Outcome`', 'SpecificationFailure')]:
            log = f'error: {message}\n --> parity/compile/src/{name}.rt:{location(name)}:12\n'
            with self.subTest(name=name):
                self.assertTrue(correct_failure(name, 1, log))
                for bad in (log.replace(wanted, 'Other'), log.replace('BusinessOperation', 'Local').replace('Outcome', 'Check'),
                            log.replace('Scalar', 'Field').replace('expected', 'unexpected'),
                            log.replace(f':{location(name)}:', ':2:')):
                    self.assertFalse(correct_failure(name, 1, bad))


if __name__ == '__main__':
    unittest.main()
