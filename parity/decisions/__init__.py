"""Frozen client locations and source correspondence for aggregate decisions."""

from pathlib import Path


CLIENT = Path(__file__).parent / 'src/lib.rt'
NEGATIVE = CLIENT.parents[2] / 'compile/src'
AGGREGATE = 'AggregateOperationAnalyzerTests'
DECORATOR = 'NotifierDecoratorScopeTests'
PUBLISH = 'PublishableAggregateResultAnalyzerTests'

# Real, type-correct clients. Each line is checked independently of Tree-sitter.
ACCEPT = {
    'staged_both': (('017', '023', '025'), 10, 'pub fn staged_both('),
    'staged_command': (('017', '023'), 17, 'pub fn staged_command('),
    'staged_state': (('017', '023'), 21, 'pub fn staged_state('),
    'staged_skip': (('017', '023'), 25, 'pub fn staged_skip('),
    'actual_aggregate': (('017', '023'), 39, 'impl ProbeAggregate for Actual'),
    'notifier_pass': (('017', '023', '103'), 49, 'impl<\'a> ProbeAggregate for Notifier'),
    'publish_success': (('112',), 120, 'pub fn publish_success('),
    'publish_warning': (('112',), 126, 'pub fn publish_warning('),
    'unrelated_event': (('112',), 161, 'pub fn unrelated_event('),
    'lookalike_bus': (('112',), 170, 'pub fn lookalike_bus('),
}
REJECT = {
    'chained_duplicate': (('025',), 31, 'validate_command(&command).validate_command'),
    'missing_port': (('103',), 60, 'pub struct Notifier;'),
    'missing_aggregate': (('103',), 71, 'pub struct Notifier<'),
    'finish_helper': (('023',), 78, 'builder.finish()'),
    'hidden_terminal': (('017', '023'), 84, 'finish_helper(AggregateOperation::commit'),
    'missing_commit': (('017', '023'), 91, 'self.0.take()'),
    'same_named_builder': (('017', '023'), 109, 'fake::AggregateOperation::commit'),
    'from_existing': (('023',), 116, 'result'),
    'force_event': (('112',), 133, 'bus.publish(result.event().unwrap())'),
    'force_local': (('112',), 138, 'bus.publish(publishable)'),
    'force_optional': (('112',), 143, 'bus.publish(publishable.unwrap())'),
    'indirect_type': (('112',), 148, 'bus.publish(property(result).unwrap())'),
    'indirect_instance': (('112',), 153, 'bus.publish(property().expect('),
    'force_durable': (('112',), 158, 'bus.publish_durable(result.event().unwrap())'),
}

# Also require independent QG diagnostics for these intentionally ill-typed clients.
# A compiler refusal by itself does not establish a QG025 matrix or decorator scope.
JOINT = {
    'validator_as_assertion': ('016',), 'assertion_as_validator': ('016',),
    'success_for_typed_failure': ('018',),
    'no_command_before_skip': ('017',), 'discard_command': ('017',),
    'state_before_command': ('017',), 'finish_before_state': ('017',),
    'discard_state': ('017',), 'duplicate_and_discard': ('017', '025'),
    'legacy_success': ('017', '023'), 'legacy_exception': ('017', '023'),
    'legacy_warning': ('017', '023'), 'custom_result': ('023',),
    'notifier_constructor': ('023',), 'aggregate_constructor': ('017', '023'),
}

TERMINALS = ('typed_rules', 'result_state', 'result_command', 'result_skip')

# Original class -> source line -> exact client. No aggregate mapping by count.
ORIGINS = {
    AGGREGATE: {
        48: 'analyze::staged_both', 49: 'analyze::staged_state', 50: 'analyze::staged_command', 51: 'analyze::staged_skip',
        62: 'joint::state_before_command', 64: 'joint::finish_before_state',
        63: 'joint::no_command_before_skip', 65: 'joint::discard_command',
        100: 'analyze::hidden_terminal', 126: 'analyze::missing_commit', 147: 'analyze::same_named_builder',
        179: 'joint::typed_rules', 180: 'joint::result_state', 181: 'joint::result_command', 182: 'joint::result_skip',
        193: 'joint::legacy_success', 194: 'joint::legacy_exception', 195: 'joint::legacy_warning',
        214: 'joint::custom_result', 230: 'analyze::from_existing', 300: 'joint::duplicate_and_discard',
    },
    DECORATOR: {24: 'analyze::notifier_pass', 34: 'joint::notifier_constructor', 50: 'joint::aggregate_constructor'},
    PUBLISH: {
        16: 'analyze::publish_success', 17: 'analyze::publish_warning', 46: 'compile::rejected_publish',
        88: 'analyze::force_event', 100: 'analyze::force_local', 115: 'analyze::force_optional',
        130: 'analyze::indirect_type', 131: 'analyze::indirect_instance', 149: 'compile::manual_local',
        150: 'compile::manual_event', 171: 'analyze::unrelated_event', 183: 'analyze::lookalike_bus',
    },
}


def inventory():
    lines = CLIENT.read_text(encoding='utf-8').splitlines()
    result = {}
    for group, kind in ((ACCEPT, 'допуск'), (REJECT, 'отказ')):
        for key, (gates, line, snippet) in group.items():
            if key in result or snippet not in lines[line - 1]:
                raise ValueError(f'Stale decision client: {key}')
            result[key] = (gates, kind, f'decisions/src/lib.rt#L{line}')
    return result
