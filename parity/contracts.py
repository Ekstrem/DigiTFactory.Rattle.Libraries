"""Compile external clients of the real Rattle libraries, including invalid clients."""

import re
import subprocess
import sys
from pathlib import Path

from native import ROOT
from analyzers.catalog import descriptor, diagnostic


SRC = Path(__file__).resolve().parent / 'compile/src'
ARITY = r'(?=.*\b4\b)(?=.*\b3\b).*argument'
EVENT = r'expected .*DomainEvent.*, found .*Option'
HIDDEN = r'^`AggregateResult<Scalar>` has no visible field `decision`$'
MANUAL = r'^`DomainEvent<Scalar>` has no visible field `changes`$'
REQUEST_BOUND = r'^a supertrait, or the bound of an associated type, needs an impl of `Request`$'
IMPL_SPANS = {
    'custom_result': ('6', 'impl AggregateResult<Scalar> for CustomAggregateResult {} // reject'),
    'command_without_request': ('1', 'impl CommandRequest for SaveCommand {} // reject'),
    'query_without_request': ('1', 'impl QueryRequest for FindQuery {} // reject'),
}


def unavailable(owner, method):
    return rf'(?=.*\b{owner}\b)(?=.*\b{method}\b).*(?:no method|not found|no .*member|no .*method|unknown method)'


def missing_trait(client, trait):
    return rf"^`{client}` doesn't implement `{trait}`$"


REJECT = {
    'legacy_foreign_scope': ('010', missing_trait('Foreign', 'BoundedContextScope<Counts, Total>')),
    'legacy_no_role': ('016', missing_trait('Neither', 'BusinessOperationValidator<Scalar>')),
    'legacy_wrong_role': ('016', missing_trait('CommandOnly', 'BusinessOperationAssertion<Scalar>')),
    'foreign_crud_write': ('010', missing_trait('Writer', 'CommandRepository<Counts, Total, Model<Total>, i32>')),
    'crud_as_view': ('204', missing_trait('Lookup', 'ReadRepository<i32, i32>')),
    'crud_query_as_writer': ('212', missing_trait('Lookup', 'CommandRepository<Counts, Total, Model<Total>, i32>')),
    'foreign_context_model': ('010', missing_trait('Snapshot', 'ContextModel<Counts, u32, Total>')),
    'foreign_context_aggregate': ('010', missing_trait('Account', 'ContextAggregate<Counts, u32, Total>')),
    'mutate_model': ('011', r'^`&mut Model<Scalar>` has no visible field `values`$'),
    'foreign_context_root': ('013', missing_trait('Total', 'ContextRoot<Counts>')),
    'validator_as_assertion': ('016', r"^`CommandOnly` doesn't implement `BusinessOperationAssertion<Scalar>`$"),
    'assertion_as_validator': ('016', r"^`StateOnly` doesn't implement `BusinessOperationValidator<Scalar>`$"),
    'operation_as_entity': ('016', missing_trait('Start', 'EntityValidator<Counts, Total>')),
    'entity_as_operation': ('016', missing_trait('Existing', 'OperationValidator<Counts, Total>')),
    'foreign_operation': ('016', missing_trait('Start', 'OperationValidator<Counts, Total>')),
    'result_as_assertion': ('016', missing_trait('CommandOnly', 'ResultAssertion<Counts, Total, i32>')),
    'assertion_as_result': ('016', missing_trait('StateOnly', 'ResultValidator<Counts, Total, i32>')),
    'wrong_rule_output': ('016', missing_trait('CustomCode', 'ResultValidator<Counts, Total, Outcome>')),
    'typed_as_staged': ('016', missing_trait('Diagnostic', 'BusinessOperationValidator<Total>')),
    'missing_command': ('017', ARITY),
    'missing_state': ('017', ARITY),
    'success_for_rejection': ('018', r'expected `Check`, found `Outcome`'),
    'success_for_typed_failure': ('018', r'^expected `SpecificationFailure`, found `Outcome`$'),
    'pass_for_assertion_failure': ('018', r'^expected `SpecificationFailure`, found `Check`$'),
    'no_command_before_skip': ('017', unavailable('AggregateOperation', 'without_state_assertions')),
    'state_before_command': ('017', unavailable('AggregateOperation', 'validate_state')),
    'finish_before_state': ('017', unavailable('StateStart', 'finish')),
    'discard_command': ('017', unavailable('CommandChecks', 'without_validation')),
    'duplicate_and_discard': ('017', unavailable('CommandChecks', 'without_validation')),
    'discard_state': ('017', unavailable('StateChecks', 'without_state_assertions')),
    'direct_result': ('023', HIDDEN),
    'report_as_result': ('023', r"^expected `AggregateResult<Total>`, found `ValidationReport<(?:'_?, )?Counts, Total, Outcome>`$"),
    'legacy_success': ('023', HIDDEN), 'legacy_exception': ('023', HIDDEN), 'legacy_warning': ('023', HIDDEN),
    'custom_result': ('023', r'^expected a trait$'),
    'notifier_constructor': ('023', HIDDEN), 'aggregate_constructor': ('023', HIDDEN),
    'missing_observer': ('105', r'(?=.*\b3\b)(?=.*\b2\b).*argument'),
    'unchecked_publish': ('112', EVENT),
    'unchecked_local': ('112', EVENT),
    'unchecked_durable': ('112', EVENT),
    'rejected_publish': ('112', r'expected .*DomainEvent.*, found .*\[String\]'),
    'manual_event': ('112', MANUAL), 'manual_local': ('112', MANUAL),
    'unchecked_keyed': ('112', r'^expected `&DomainEvent<Total>`, found `Option<&DomainEvent<Total>>`$'),
    'foreign_keyed_event': ('112', r"^expected `KeyedEvent<(?:'_?, )?Counts, u32, Total>`, found `KeyedEvent<(?:'_?, )?Remote, u32, Total>`$"),
    'command_without_request': ('201', REQUEST_BOUND),
    'query_without_request': ('201', REQUEST_BOUND),
    'request_without_command_role': ('201', missing_trait('PlainCommand', 'CommandRequest')),
    'request_without_query_role': ('201', missing_trait('PlainQuery', 'QueryRequest')),
    'query_as_command': ('201', missing_trait('FindQuery', 'CommandRequest')),
    'command_as_query': ('201', missing_trait('SaveCommand', 'QueryRequest')),
    'wrong_command_response': ('201', r'^expected `i32`, found `bool`$'),
    'wrong_query_response': ('201', r'^expected `bool`, found `i32`$'),
    'missing_read_marker': ('303', missing_trait('PlainReadModel', 'ReadModel<Counts>')),
    'foreign_read_marker': ('303', missing_trait('RemoteReadModel', 'ReadModel<Counts>')),
    'missing_handler_marker': ('304', missing_trait('ObserverOnly', 'DomainEventHandler<Counts>')),
    'foreign_handler_marker': ('304', missing_trait('OtherHandler', 'DomainEventHandler<Counts>')),
    'missing_projection_observer': ('304', missing_trait('MarkerOnly', 'EventObserver<Scalar, Error>')),
    'raw_changes': ('311', r'expected .*Json.*, found .*(?:BTreeMap|Values)'),
    'versioned_key_token': ('705', missing_trait('VersionedKey<u32, i64>', r'HasCorrelationToken<(?:Guid|\[u8; 16\])>')),
    'wrong_aggregate_id': ('705', r'^expected `i64`, found `u32`$'),
    'replace_aggregate_id': ('705', r"^`&mut KeyedEvent<(?:'_?, )?Counts, u32, Total>` has no visible field `aggregate_id`$"),
}
ACCEPT = {
    'legacy_context': ('010',), 'legacy_roles': ('016',),
    'crud_snapshots': ('010',), 'view_count': ('204',), 'staged_insert': ('212',),
    'typed_model': ('010',), 'typed_root': ('013',),
    'keyed_result': ('112', '705'), 'stream_revision': ('705',),
    'replace_amount': ('011',),
    'typed_rules': ('016', '018', '023'),
    'validation_codes': ('016',), 'validate_entity': ('016',), 'validate_start': ('016',),
    'result_state': ('023',), 'result_command': ('023',), 'result_skip': ('023',),
    'both_stages': ('017', '023'), 'state_only': ('017', '023'),
    'command_only': ('017', '023'), 'explicit_skip': ('017', '023'),
    'captured_input': ('017',), 'other_constructor': ('023',),
    'warning_validator': ('018',),
    'register_observer': ('105',),
    'typed_publish': ('112',), 'checked_publish': ('112',),
    'typed_command': ('201',), 'typed_query': ('201',),
    'typed_read_model': ('303',), 'typed_projection': ('304',),
    'typed_storage': ('311',),
}


def location(name):
    lines = (SRC / f'{name}.rt').read_text(encoding='utf-8').splitlines()
    marked = [n for n, line in enumerate(lines, 1) if line.endswith('// reject')]
    if len(marked) != 1:
        raise ValueError(f'Expected exactly one marked diagnostic line: {name}')
    return marked[0]


def inventory():
    if {p.stem for p in SRC.glob('*.rt')} != set(REJECT) | {'accepted'}:
        raise ValueError('Untracked or missing compiler probe')
    text = (SRC / 'accepted.rt').read_text(encoding='utf-8')
    functions = list(re.finditer(r'^pub fn (\w+)\(', text, re.M))
    if len(functions) != len(ACCEPT) or {m[1] for m in functions} != set(ACCEPT):
        raise ValueError('Untracked or missing positive compiler probe')
    probes = {}
    for m in functions:
        line = text.count('\n', 0, m.start()) + 1
        probes[m[1]] = (ACCEPT[m[1]], 'допуск', f'compile/src/accepted.rt#L{line}')
    for name, (gate, _) in REJECT.items():
        probes[name] = ((gate,), 'отказ', f'compile/src/{name}.rt#L{location(name)}')
    return probes


def correct_failure(name, code, output):
    # Bazel's own ERROR lines, crashes, missing imports and unrelated type errors
    # do not count. A diagnostic may repeat across compiler actions.
    diagnostics = re.findall(r'^error: (.+)\n[ \t]*--> (\S+\.rt):(\d+):(\d+)$', output, re.M)
    expected = f'parity/compile/src/{name}.rt'
    if name == 'mutate_model' and any(column != '11' for _, _, _, column in diagnostics):
        return False  # model.values, not the subsequent clear() call
    if name in IMPL_SPANS:
        # Rattle emits the type only in the source excerpt, not the reason.
        # Require the exact implementation and its diagnostic span, once per error.
        line = location(name)
        start, excerpt = IMPL_SPANS[name]
        if ((SRC / f'{name}.rt').read_text(encoding='utf-8').splitlines()[line - 1] != excerpt
                or any(column != start for _, _, _, column in diagnostics)
                or output.splitlines().count(f'{line} | {excerpt}') != len(diagnostics)):
            return False
    return (code == 1 and bool(diagnostics)
            and len(diagnostics) == len(re.findall(r'^error:', output, re.M))
            and all(path == expected and int(line) == location(name)
                    and re.search(REJECT[name][1], reason)
                    for reason, path, line, _ in diagnostics))


def help_link(gate):
    return descriptor('QG' + gate).pinned_uri


def run(bazel):
    inventory()
    args = [bazel, 'build', '--output_groups=code', '--color=no', '--curses=no', '--noshow_progress']
    subprocess.run([*args, '//parity/compile:accepted'], cwd=ROOT, check=True)
    print(f'Accepted {len(ACCEPT)} Rattle client functions', flush=True)
    failed = []
    for name, (gate, _) in REJECT.items():
        build = subprocess.run([*args, f'//parity/compile:{name}'], cwd=ROOT, text=True,
                               stderr=subprocess.STDOUT, stdout=subprocess.PIPE)
        if not correct_failure(name, build.returncode, build.stdout):
            item = diagnostic('QG' + gate, f'Unexpected result for {name} (exit {build.returncode})')
            print(f'{item["formatted"]} ({item["help"]}):\n{build.stdout}', flush=True)
            failed.append(name)
        else:
            print(f'QG-{gate}: rejected {name} at line {location(name)} as expected; {help_link(gate)}', flush=True)
    if failed:
        raise SystemExit(f'Compiler controls failed: {failed}')
    print(f'Compiler controls OK: {len(ACCEPT)} accepted, {len(REJECT)} rejected')


if __name__ == '__main__':
    run(sys.argv[1] if len(sys.argv) > 1 else 'bazel')
