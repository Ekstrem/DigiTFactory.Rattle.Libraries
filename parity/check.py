"""Generate and verify traceability against immutable .NET sources (not test discovery)."""

import argparse
import io
import json
import re
import subprocess
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from contracts import inventory as compiler_probes
import actors
import adapters
import aggregates
import application
import completion
import decisions
import descriptors
import dto
import factories
import field_ports
import handler_logic
import identity
import infrastructure
import interfaces
import invariants
import layout
import markers
import mutability
import notifiers
import projections
import providers
import query_ports
import reachability
import read_models
import resilience
from live import live_tests
from native import ROOT, native_tests
from shape import ORIGINS, inventory as shape_probes
from specifications import inventory as analyzer_probes
import stores
import suites
import validators
import vo_serialization
import writeback


REV = '86813b39ba50c00189b926cfbf6f0d57c764bc05'
UPSTREAM = f'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/{REV}'
HERE = Path(__file__).resolve().parent
METHOD = re.compile(r'^[ \t]*\[(Fact|Theory)\]((?:\s*\[(?:MemberData|InlineData).*\])*)'
                    r'\s*public (?:async )?(?:void|Task) (\w+)\(', re.M)
ACCEPTED = {
    'QG615_NestedPrivateAndFileLocalTypes_AreAllowed',
    'QG615_PartialCompanion_HasSafeFileNameException',
    'QG615_GeneratedCode_IsNotAnalyzed',
    'QG616_ToListAtCallBoundary_IsAllowed',
    'QG616_LazySinglePassPipeline_IsAllowed',
    'QG616_IntentionalMutableCopy_IsAllowed',
    'QG616_SnapshotWithoutMaterializedCollectionUse_IsAllowed',
    'QG616_CustomSameNamedToList_IsNotConfusedWithLinq',
}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def source_archive(repo):
    # Never consult uncommitted changes, generated sources or stale .NET binaries.
    data = subprocess.check_output(['git', '-C', repo, 'archive', '--format=zip', REV,
                                    'Examples', 'Docs/qg', 'Analyzers.*'], timeout=60)
    return zipfile.ZipFile(io.BytesIO(data))


def inventory(repo):
    with source_archive(repo) as archive:
        return archived_inventory(archive)


def archived_inventory(archive):
    cases, gates, diagnostics = {}, {}, defaultdict(list)
    methods = Counter()
    for path in sorted(archive.namelist()):
        if not path.endswith(('.md', '.cs')):
            continue
        text = archive.read(path).decode('utf-8-sig').replace('\r\n', '\n')
        if path.startswith('Examples/') and path.endswith('.cs'):
            project = path.split('/')[1]
            found = list(METHOD.finditer(text))
            require(len(found) == len(re.findall(r'^\s*\[(?:Fact|Theory)\b', text, re.M)), path)
            for match in found:
                kind, rows, method = match.groups()
                methods[kind] += 1
                line = text.count('\n', 0, match.start(3)) + 1
                # Inline cases have a stable source line at the pinned revision.
                first = text.count('\n', 0, match.start(2)) + 1
                params = [('', line)] if kind == 'Fact' else [
                    (f'inline:{n}', n) for n, row in enumerate(rows.splitlines(), first)
                    if row.strip().startswith('[InlineData(')]
                if '[MemberData' in rows:
                    require('MemberData(nameof(Formats))' in rows and not params, path)
                    params = [(name, line) for name in re.findall(
                        r'new object\[\] \{ ValueObjectSerializationFormat\.(\w+) \}', text)]
                require(params, f'Unsupported theory: {method}')
                for param, origin in params:
                    key = f'{method}[{param}]' if param else method
                    require(key not in cases, f'Duplicate scenario: {key}')
                    cases[key] = (project, f'{path}#L{origin}')
        elif path.startswith('Docs/qg/0') and path.endswith('.md'):
            for row in text.splitlines():
                if not row.startswith('| <a id="qg-'):
                    continue
                _, anchor, rule, _, severity, _, _, _ = re.split(r'(?<!\\)\|', row)
                number = re.fullmatch(r'<a id="qg-(\d{3})"></a>QG-\1', anchor.strip())[1]
                require(number not in gates, f'Duplicate QG-{number}')
                gates[number] = (path, rule.strip(), severity.strip())
        elif path.startswith('Analyzers.') and '[DiagnosticAnalyzer(' in text:
            ids = re.findall(r'const string DiagnosticId\w* = "(QG\d{3}\w*)";', text)
            require(ids and len(ids) == text.count('RuleDescriptor.Create('), path)
            for code in ids:
                diagnostics[code[2:5]].append((code, path))

    require(methods == {'Fact': 103, 'Theory': 14} and len(cases) == 152, methods)
    require(Counter(p for p, _ in cases.values())['Analyzers.Tests'] == 105, 'Analyzer cases')
    require(len(gates) == 102 and set(diagnostics) <= set(gates), 'QG baseline mismatch')
    require(len(diagnostics) == 58 and sum(map(len, diagnostics.values())) == 59, 'Diagnostic IDs')
    return cases, gates, diagnostics


def distinct_cases(cases, mapped):
    require(set(mapped) == set(cases), f'Missing or unknown scenarios: {set(mapped) ^ set(cases)}')
    require(all(isinstance(name, str) and name for name in mapped.values()), 'Invalid scenario evidence')
    # A joint and a compile label for one function still point at the same client.
    counts = Counter(name.replace('joint::', 'compile::') for name in mapped.values())
    repeated = [name for name, count in counts.items() if count > 1]
    require(not repeated, f'Shared scenario evidence: {repeated}')
    # A transposition preserves every count. Pin the choices where the distinction is
    # a single stage, a theory argument, or dispatch through the legacy scope.
    for key, (project, origin) in cases.items():
        if project == 'Hive.Employee.Tests' and 'AggregateOperationTests.cs#' in origin:
            expected = {
                '19': 'typed_command_warning_with_valid_state_is_publishable',
                '33': 'typed_command_block_collects_other_command_errors_and_skips_assertions',
                '50': 'typed_state_failure_runs_all_assertions_and_suppresses_warnings',
                '63': 'typed_without_command_validation_runs_state_assertion_once',
                '75': 'typed_without_state_assertions_runs_command_validator_once',
                '86': 'typed_without_validation_returns_publishable_success',
                '108': 'typed_success_evaluates_validator_then_assertion_once',
                '148': 'typed_rejected_validator_input_stays_out_of_changes_and_event',
            }.get(origin.split('#L')[1])
            if expected:
                require(mapped[key] == 'seedworks::' + expected, f'Wrong aggregate check: {key}')
        if key == 'Test1':
            require(mapped[key] == 'testing::employee_scope_resolves_create_and_change_second_name', 'Wrong legacy scope')
        if 'EventStoreRegistrationTests.cs#' in origin:
            provider = {'15': 'default', '16': 'consumer'}[origin.split('#L')[1]]
            require(mapped[key] == f'postgres::{provider}_migration_provider', f'Wrong provider: {key}')
        if project == 'ValueObjectSerialization.Tests' and '[' in key:
            fmt = {'JsonEnvelope': 'json', 'Protobuf': 'protobuf', 'MessagePack': 'messagepack'}[key.split('[')[1][:-1]]
            case = 'multiple_vos_should_preserve_types' if 'MultipleVos' in key else 'empty_should_preserve_empty'
            require(mapped[key] == f'serialization::{fmt}_when_{case}', f'Wrong format or payload: {key}')


def context_controls(workflow, partial, probes, types):
    """The typed SeedWorks profile is additional evidence, not more xUnit cases."""
    require('analyzers.test_context_markers' in workflow.split(), 'Missing context marker test suite')
    for gate, accepted, rejected, markers_ok, markers_bad in [
            ('010', ['typed_model'], ['foreign_context_model', 'foreign_context_aggregate'],
             ['TypedAnemicModel', 'TypedAggregateAnemicModel'], ['DelegatedContextAnemicModel']),
            ('013', ['typed_root'], ['foreign_context_root'], ['TypedRoot', 'InheritedRoot'], ['ContextValueOnlyRoot']),
            ('112', ['keyed_result'], ['unchecked_keyed', 'foreign_keyed_event'], [], []),
            ('705', ['stream_revision', 'keyed_result'], ['versioned_key_token', 'wrong_aggregate_id', 'replace_aggregate_id'], [], [])]:
        for table, prefix, positive, negative in [(probes, 'compile', accepted, rejected),
                                                   (types, 'analyze', markers_ok, markers_bad)]:
            for kind, group in [('допуск', positive), ('отказ', negative)]:
                for key in group:
                    require(key in table and gate in table[key][0] and table[key][1] == kind and
                            partial.get(gate, [])[1:].count(f'{prefix}::{key}') == 1,
                            f'Missing typed QG-{gate} {prefix} witness: {key}')
    for path, required in {
        'analyzers/test_context_markers.py': ['def test_' + name + '(self):' for name in (
            'context_model_and_aggregate_supertraits', 'context_root_is_not_context_value',
            'context_value_requires_real_value_object', 'context_aggregate_keeps_factory_and_model_checks',
            'handler_recognizes_inherited_context_markers', 'query_rejects_context_write_ports_and_keyed_event',
            'serialization_tracks_context_values_and_borrowed_event')],
        'compat/results/dotnet/Program.cs': ['if (args is ["--keys"])', 'Keys.Print();'],
        'compat/results/dotnet/Keys.cs': ['IComplexKey<string, uint> key = new TenantKey(',
            'IAggregateRoot<Alpha> root = new Root(17);', 'IAnemicModel<Alpha, string> model = aggregate;',
            'IDomainEvent<Alpha, string> ev = new TenantEvent(model.Id, envelope, command,',
            'Enum.GetValues<InteractionOfBoundedContextsEnum>()'],
        'compat/results/src/main.rt': ['assert_eq!(mode, "--keys");', 'keys::print_keys();'],
        'compat/results/src/keys.rt': ['show_key(&key);', 'show_aggregate(&account);',
            'KeyedEvent::<Alpha, String, Units>::bind(event, account.id()).unwrap()',
            'VersionedKey::capture(&keyed)', 'Interaction::from_code(value).unwrap()'],
        'compat/results/verify.py': ["verify_keys(label, subprocess.check_output([*command, '--keys']",
            'zip_longest(rows, KEY_ROWS)', 'SeedWorks keys OK: .NET and Rattle; generic key, typed aggregate, distinct AggregateId, 8 interactions'],
        'compat/results/test_verify.py': ['def test_every_key_field_and_row_is_required(self):',
            'def test_event_id_and_version_cannot_replace_their_typed_or_command_counterparts(self):',
            'def test_main_requires_both_key_probes(self):'],
    }.items():
        text = (ROOT / path).read_text(encoding='utf-8')
        require(all(fragment in text for fragment in required), f'Missing SeedWorks context control: {path}')


def validation_controls(partial, probes, rules):
    groups = [
        (probes, 'compile', '016', ['validation_codes', 'validate_entity', 'validate_start'],
         ['operation_as_entity', 'entity_as_operation', 'foreign_operation', 'result_as_assertion',
          'assertion_as_result', 'wrong_rule_output', 'typed_as_staged']),
        (probes, 'compile', '023', [], ['report_as_result']),
        (rules, 'analyze', '016', ['result_validator', 'result_assertion', 'entity_validator', 'operation_validator'],
         ['unary_missing_role', 'result_missing_role', 'result_reversed_validator', 'result_reversed_assertion']),
        (rules, 'analyze', '024', ['result_input'], ['result_environment']),
    ]
    for table, prefix, gate, accepted, rejected in groups:
        for kind, keys in [('допуск', accepted), ('отказ', rejected)]:
            for key in keys:
                require(key in table and table[key][:2] == ((gate,), kind) and
                        partial.get(gate, [])[1:].count(f'{prefix}::{key}') == 1,
                        f'Missing standalone validation control: {key}')
    require({k: kind for k, (numbers, kind, _) in rules.items() if '018' in numbers} ==
            {'result_review': 'допуск', 'result_success': 'отказ'}, 'Wrong standalone Outcome controls')
    for path, required in {
        'compat/results/dotnet/Program.cs': ['if (args is ["--validation"])', 'Validation.Print(Old, Next);'],
        'compat/results/dotnet/Validation.cs': ['BusinessOperationValidator<ResultContext, Model, T>(data, rules)',
            'IBusinessOperationValidator<ResultContext, Model, int>', 'IBusinessOperationAssertion<ResultContext, Model, int>',
            'new Checks<int>(trace.Input, a, b, c)', 'var again = mixed.GetFailedValidatorsReasons();',
            'Rejection<ArgumentException>(() => new Checks<int>(trace.Input, a, a, b))',
            'Rejection<ArgumentException>(() => duplicate.GetFailedValidatorsReasons())',
            'Rejection<ArgumentNullException>(() => invalid.GetFailedValidatorsReasons())',
            'new Checks<DomainOperationResultEnum>(trace.Input, warning, stop)', 'string Test(IValidator<ResultContext> validator)',
            'IBusinessEntityValidator<ResultContext> entity = new Entity(next);'],
        'compat/results/src/main.rt': ['if mode == "--validation"', 'validation::print_validation();'],
        'compat/results/src/validation.rt': ['ValidationReport::evaluate(data, &[&first, &second, &third])',
            'let again = report.failed_reasons().unwrap();', 'ValidationReport::evaluate(data, &[&first, &first, &second])',
            'Err(ValidationError::DuplicateRule)', 'Err(ValidationError::DuplicateReason)', 'Err(ValidationError::MissingReason)',
            'OutcomeReport::evaluate(data,', 'test(&operation, &old)', 'test(&entity, &next)'],
        'compat/results/verify.py': ["verify_validation(label, subprocess.check_output([*command, '--validation']",
            'zip_longest(rows, VALIDATION_ROWS)', 'SeedWorks validation OK: .NET and Rattle; eager predicates, deferred reasons, duplicate rules and reasons, unary roles'],
        'compat/results/test_verify.py': ['def test_' + name + '(self):' for name in (
            'every_validation_field_and_row_is_required', 'validation_order_repeated_reads_and_unary_roles',
            'main_requires_both_validation_probes')],
        'analyzers/test_validators.py': ['def test_result_and_model_roles_follow_aliases_globs_and_supertraits(',
            'def test_standalone_checks_do_not_register_or_warn_in_the_business_pipeline('],
        'analyzers/test_handler_logic.py': ['def test_validation_report_evaluation_is_logic_not_model_construction('],
        'analyzers/test_invariants.py': ['def test_standalone_validation_is_a_domain_decision_outside_domain('],
    }.items():
        text = (ROOT / path).read_text(encoding='utf-8')
        require(all(fragment in text for fragment in required), f'Missing SeedWorks validation witness: {path}')


def legacy_controls(partial, probes, mapped):
    for gate, positive, negative in [('010', 'legacy_context', ['legacy_foreign_scope']),
                                     ('016', 'legacy_roles', ['legacy_no_role', 'legacy_wrong_role'])]:
        for key in [positive, *negative]:
            kind = 'допуск' if key == positive else 'отказ'
            require(key in probes and probes[key][:2] == ((gate,), kind)
                    and partial.get(gate, [])[1:].count('compile::' + key) == 1, 'Missing legacy control: ' + key)
    for case, witness in {
        'LegacyValidateCommand_WhenValidatorDeclaresException_ShouldReturnExceptionWithReason':
            'legacy_validate_command_keeps_reason_and_skips_assertions_on_block',
        'LegacyResultConstruction_WhenSpecificationsAreEmpty_ShouldThrow':
            'legacy_empty_specifications_reject_all_three_construction_paths',
        'AggregateBusinessOperation_WhenModelValidationFails_ShouldReturnExceptionWithReason':
            'legacy_failed_model_validation_preserves_validator_name_and_unchanged_model',
        'Test1': 'employee_scope_resolves_create_and_change_second_name',
    }.items():
        require(mapped.get(case) == 'testing::' + witness, 'Wrong legacy runtime witness: ' + case)
    for path, required in {
        'seedworks/src/lib.rt': ['pub mod legacy;'],
        'testing/src/tests.rt': ['let runtime = legacy::validate_command(', 'Err(legacy::EmptySpecifications)',
            'let runtime = legacy::ModelOperation::new(', 'legacy::NamedAggregate::create_instance(&original, &registry)',
            'same_decision(&scope.handle(name, model).unwrap(), &runtime)'],
        'compat/results/dotnet/Program.cs': ['if (args is ["--legacy"])', 'Legacy.Print(Old, Next);'],
        'compat/results/dotnet/Legacy.cs': ['data.ValidateCommand(rules)', 'data.ValidateCommand(a, null!)',
            'data.ValidateCommand((Spec[])null!)', 'data.ValidateCommand(a, neither)', 'data.ValidateCommand(dual)',
            'data.ValidateCommand(dual, neither)', 'trace.Calls == "zz"', 'Probe("repeat", c, a, a, c)',
            'Aggregate<ResultContext>.CreateInstance(old, scope)', 'ReferenceEquals(aggregate.Operations, operations)',
            'AggregateBusinessOperation<ValidatedOperation, ResultContext>', 'IAggregateBusinessOperation<ResultContext>',
            'var changed = aggregate.Operations["custom"].Handle(old, command, other);', 'DotNetOnly(data, trace);'],
        'compat/results/src/main.rt': ['if mode == "--legacy"', 'legacy::print_legacy();'],
        'compat/results/src/legacy.rt': ['validate_command(old, next, specs)', 'run("repeat", &[State(&c), Command(&a),',
            'NamedAggregate::create_instance(old, &scope)', 'std::ptr::eq(aggregate.operations(), scope.operations())',
            'op.handle(model, &unrelated, &other)', 'aggregate.get("custom").unwrap().handle(old, next.command(), &other)'],
        'compat/results/verify.py': ["verify_legacy(label, subprocess.check_output([*command, '--legacy']",
            'zip_longest(rows, LEGACY_ROWS)', 'SeedWorks legacy OK: .NET and Rattle; ValidateCommand roles, aggregate scope and operation dispatch'],
        'compat/results/test_verify.py': ['def test_' + name + '(self):' for name in (
            'every_legacy_field_and_row_is_required', 'legacy_roles_dispatch_delta_and_publication',
            'main_requires_both_legacy_probes')],
        'analyzers/test_construction.py': ['def test_legacy_is_not_a_terminal_or_a_specification_severity_error('],
        'analyzers/test_coverage.py': ['def test_legacy_execution_cannot_hide_behind_a_green_operation_or_reexport('],
        'analyzers/test_factories.py': ['def test_legacy_registry_factory_is_not_a_context_aggregate_factory('],
        'analyzers/test_handler_logic.py': ['def test_legacy_execution_requires_the_actual_module_or_operation_port(',
            'def test_compiled_legacy_probe_is_not_a_new_command_or_coverage_witness('],
        'analyzers/test_invariants.py': ['def test_legacy_only_at_execution_sites_in_non_domain_product_code('],
    }.items():
        text = (ROOT / path).read_text(encoding='utf-8')
        require(all(fragment in text for fragment in required), f'Missing legacy operation witness: {path}')


def repository_controls(partial, probes, postgres, readers):
    for gate, positive, negative in [('010', 'crud_snapshots', 'foreign_crud_write'),
                                     ('204', 'view_count', 'crud_as_view'),
                                     ('212', 'staged_insert', 'crud_query_as_writer')]:
        for kind, key in [('допуск', positive), ('отказ', negative)]:
            require(key in probes and probes[key][:2] == ((gate,), kind)
                    and partial.get(gate, [])[1:].count('compile::' + key) == 1, 'Missing repository control: ' + key)
    for gate, kind, key in [('204', 'отказ', 'crud_count'), ('204', 'отказ', 'injected_crud'),
                            ('212', 'допуск', 'command_crud_write'), ('212', 'отказ', 'command_crud_query')]:
        probe = 'query_port_' + key
        require(probe in readers and readers[probe][:2] == ((gate,), kind)
                and partial.get(gate, [])[1:].count('analyze::' + probe) == 1, 'Missing CRUD handler: ' + key)
    scenarios = ['postgres::crud_' + key for key in (
        'flushes_complete_models_and_orders_before_paging', 'failed_batches_roll_back_the_prefix_without_retry',
        'cancellation_preserves_unsubmitted_changes', 'commit_rollback_and_drop_use_the_same_session',
        'sql_binds_parameters_and_checks_transaction_isolation', 'sql_faults_require_rollback_even_after_a_flush',
        'validates_the_context_and_returned_data', 'uncertain_commit_is_not_replayed')]
    require({k for k, path in postgres.items() if '/live_crud.rt#' in path} == set(scenarios), 'Missing live CRUD clients')
    for path, required in {
        'compat/results/dotnet/Reference.csproj': ['Compile Include="$(DtfSource)/Dal/RepositoryReadSingleExtention.cs"'],
        'compat/results/dotnet/Program.cs': ['if (args is ["--repository"])', 'Repository.Print();'],
        'compat/results/dotnet/Repository.cs': ['Contracts();', 'typeof(ICommandRepository<,>)', 'typeof(IQueryRepository<,>)',
            'typeof(IUnitOfWork<,>)', 'typeof(ISqlProgrammability)', 'typeof(ITransaction)',
            'GenericParameterAttributes.Contravariant', 'using IsolationLevel = System.Transactions.IsolationLevel;',
            'Default: IsolationLevel.ReadCommitted', 'CheckEnum<SingleReadMode>("Single", "First", "Last");',
            'query.ToSingle(mode.Value) : query.ToSingle()', 'Read(mode, 23, 7, 93, 42)', 'Invalid(-1);', 'Invalid(3);',
            'error.ParamName == "mode" && Equals(error.ActualValue, mode)'],
        'compat/results/src/main.rt': ['if mode == "--repository"', 'repository::print_repository();'],
        'compat/results/src/repository.rt': ['match mode.select(input)', 'outcome(mode, vec![23, 7, 93, 42])',
            'emit("default", SingleReadMode::default())', 'SingleReadMode::from_code(code).is_none()'],
        'compat/results/verify.py': ["verify_repository(label, subprocess.check_output([*command, '--repository']",
            'zip_longest(rows, REPOSITORY_ROWS)', 'SeedWorks repository OK: .NET contract checks for 5 interfaces; '
            '.NET and Rattle SingleReadMode, default and invalid tags'],
        'compat/results/test_verify.py': ['def test_' + name + '(self):' for name in (
            'every_repository_field_and_row_is_required', 'repository_modes_default_order_and_invalid_tags',
            'main_requires_both_repository_probes')],
        'analyzers/test_domain.py': ['def test_crud_dependencies_in_typed_signatures_and_closures('],
        'analyzers/test_infrastructure.py': ['def test_copying_the_concrete_crud_adapter_into_a_service_replaces_all_five_ports('],
        'analyzers/test_interfaces.py': ['def test_crud_platform_copies_do_not_establish_a_history_or_view_baseline('],
        'analyzers/test_application.py': ['def test_crud_dependencies_in_application_entries('],
        'analyzers/test_query_ports.py': ['def test_crud_count_and_get_never_witness_a_projection_read('],
        'analyzers/test_stores.py': ['def test_crud_is_neither_a_view_nor_an_event_store('],
        'postgres/src/live_crud.rt': ['unit.command_repository().update(', 'unit.query_repository().count(',
            'unit.transaction_manager().commit(), Err(Error::Unknown)', 'unit.transaction_manager().rollback().unwrap()',
            'unit.save(&stopped), Err(StoreError::Cancelled)', 'sql.exec_stored_proc_list(', 'sql.exec_stored_proc_single(',
            'sql.exec_scalar_func(', 'sql.exec_table_func(', 'sql.exec_stored_proc(', 'Error::Server(*b"23505")',
            'record(2, 42).with("missing", None)', 'Error::Serialization(dtf_serialization::Error::NullValue)'],
    }.items():
        text = (ROOT / path).read_text(encoding='utf-8')
        require(all(fragment in text for fragment in required), f'Missing repository witness: {path}')
    return scenarios


def report(cases, gates, diagnostics):
    evidence = json.loads((HERE / 'evidence.json').read_text(encoding='utf-8'))
    mapped, partial = evidence['tests'], evidence['partial_gates']
    descriptors.verify_catalog(gates, diagnostics, REV)
    require(cases.get(descriptors.CASE) == descriptors.ORIGIN and
            mapped.get(descriptors.CASE) == descriptors.PROBE and list(mapped.values()).count(descriptors.PROBE) == 1,
            'Missing or substituted diagnostic help case')
    distinct_cases(cases, mapped)
    native = native_tests()
    postgres = live_tests()
    probes = compiler_probes()
    clients = analyzer_probes()
    delivery = completion.inventory()
    types, members = markers.inventory(), mutability.inventory()
    models, results = factories.inventory(), aggregates.inventory()
    rules, modules = validators.inventory(), layout.inventory()
    registration, ports = providers.inventory(), infrastructure.inventory()
    decorators, buses = notifiers.inventory(), adapters.inventory()
    fields, paths = field_ports.inventory(), reachability.inventory()
    handlers, logic, readers = application.inventory(), handler_logic.inventory(), query_ports.inventory()
    contracts, principals = dto.inventory(), actors.inventory()
    views, observers = read_models.inventory(), projections.inventory()
    outside, duplicates = invariants.inventory(), interfaces.inventory()
    bindings, writes, vo_json = stores.inventory(), writeback.inventory(), vo_serialization.inventory()
    typed = {key: kind for key, (numbers, kind, _) in probes.items() if '201' in numbers}
    require(Counter(typed.values()) == {'допуск': 2, 'отказ': 8}
            and all(partial.get('201', [])[1:].count('compile::' + key) == 1 for key in typed),
            'Missing request/response compiler controls')
    for group in (shape_probes(), identity.inventory(), suites.inventory(), decisions.inventory(),
                  resilience.inventory(), delivery, types, members, models, results, rules, modules, registration, ports,
                  decorators, buses, fields, paths, handlers, logic, readers, contracts, principals, views, observers,
                  outside, duplicates, bindings, writes, vo_json):
        require(not (clients.keys() & group.keys()), 'Duplicate analyzer clients')
        clients.update(group)
    identity_gates = {}
    testing_gates = {}
    decision_gates = {}
    typed_origins = set()
    joint = {}
    for probe, gates_for_client in decisions.JOINT.items():
        require(probe in probes and probes[probe][1] == 'отказ' and probes[probe][0][0] in gates_for_client,
                f'Missing independent compiler refusal: {probe}')
        joint[probe] = (gates_for_client, *probes[probe][1:])
    for probe in decisions.TERMINALS:
        require(probe in probes and probes[probe][1] == 'допуск' and '023' in probes[probe][0],
                f'Missing accepted result client: {probe}')
        joint[probe] = (('023',), *probes[probe][1:])
    mechanisms = {'compile': probes, 'analyze': clients, 'joint': joint}
    for key, (_, origin) in cases.items():
        source, line = origin.rsplit('#L', 1)
        suite = Path(source).stem
        typed = validators.ORIGINS.get(suite, {}).get(int(line))
        if typed:
            require(mapped.get(key) == typed and list(mapped.values()).count(typed) == 1,
                    f'Missing or substituted typed specification case: {key}')
            typed_origins.add(typed)
        decision = decisions.ORIGINS.get(suite, {}).get(int(line))
        if decision:
            require(mapped.get(key) == decision and list(mapped.values()).count(decision) == 1,
                    f'Missing or substituted decision case: {key}')
            mode, probe = decision.split('::', 1)
            related = mechanisms[mode][probe][0]
            if suite == decisions.DECORATOR:
                expected = {'023'} if int(line) == 34 else {'017', '023'}
                require(expected <= set(related), f'Wrong decorator checks: {key}')
            decision_gates[key] = '023' if suite == decisions.DECORATOR else key[2:5]
        if suite in (identity.MASTER, identity.NAMING):
            probe = identity.ORIGINS.get((suite, int(line)))
            require(probe and mapped.get(key) == 'analyze::' + probe and
                    list(mapped.values()).count(mapped[key]) == 1, f'Missing or substituted identity case: {key}')
            identity_gates[key] = '619' if suite == identity.MASTER else '410'
        elif suite in (suites.API, suites.SCOPE):
            probe = suites.ORIGINS.get((suite, int(line)))
            require(probe and mapped.get(key) == 'analyze::' + probe and
                    list(mapped.values()).count(mapped[key]) == 1, f'Missing or substituted testing case: {key}')
            expected = ('706',) if suite == suites.API else ('706', '707')
            require(clients[probe][0] == expected, f'Wrong test gates: {key}')
            testing_gates[key] = expected[0]
    require(len(identity_gates) == len(identity.ORIGINS) == 12, 'Identity probe count')
    require(len(testing_gates) == len(suites.ORIGINS) == 12, 'Testing probe count')
    require(len(decision_gates) == sum(map(len, decisions.ORIGINS.values())) == 36, 'Decision probe count')
    require({'joint::' + key for key in decisions.TERMINALS} <= set(mapped.values()), 'Missing result controls')
    require(len(typed_origins) == sum(map(len, validators.ORIGINS.values())) == 7, 'Typed specification probe count')
    expected_shape = {key: 'analyze::' + ORIGINS[int(origin.split('#L')[1])] for key, (_, origin) in cases.items()
                      if '/CodeShapeAnalyzerTests.cs#L' in origin}
    require(len(expected_shape) == len(ORIGINS) == 20 and all(mapped.get(k) == v for k, v in expected_shape.items()),
            'Missing or substituted CodeShape analyzer case')
    require(set(partial) <= set(gates), 'Unknown QG')
    require(not set(partial) & {'001', '018', '021', '107', '307', '308', '502', '604', '617', '618', '701'}, 'Cannot replace CI gates with case links')
    workflow = (ROOT / '.github/workflows/rattle.yml').read_text(encoding='utf-8')
    import bearer
    jwt = (ROOT / 'bearer/src/live.rt').read_text(encoding='utf-8')
    auth = {}
    for entry in ('configuration', 'authorization', 'health'):
        site = list(re.finditer(rf'^fn {entry}\(', jwt, re.M))
        require(len(site) == 1, f'Missing or duplicate bearer test: {entry}')
        line = jwt.count('\n', 0, site[0].start()) + 1
        auth['bearer::' + entry] = f'../bearer/src/live.rt#L{line}'
    require(Counter(partial.get('408', [])[1:]) == Counter(auth.keys()) and len(bearer.CASES) == 40
            and len(bearer.INVALID) == 33 and all(s in workflow for s in (
                'parity/test_bearer.py -v', 'analyzers.test_bearer', '../bazel build //bearer:live',
                '../bazel --batch build //bearer:live', 'python3 parity/bearer.py bazel-bin/bearer/live',
                '-m analyzers.bearer bearer/src/livehost.rt --issuer https://issuer.example --audience records '
                '--path /records --post records.write --get records.read --deny-warnings')),
            'Missing JWT host, authorization or readiness evidence')
    import https_peer
    https_src = (ROOT / 'http/src/live.rt').read_text(encoding='utf-8')
    http_targets = {'609': ('configuration', 'typed_exchange', 'methods_and_limits'),
                    '611': ('certificate_and_breaker', 'typed_exchange', 'retry_before_request',
                            'incomplete_and_timeout', 'cancel_after_submission')}
    http_controls = {}
    for gate, entries in http_targets.items():
        require(Counter(k for k in partial[gate][1:] if k.startswith('http::')) ==
                Counter('http::' + key for key in entries), 'Incomplete HTTPS evidence for ' + gate)
        for key in entries:
            sites = list(re.finditer(rf'^fn {key}\(', https_src, re.M))
            require(len(sites) == 1, 'Missing or duplicate HTTPS test: ' + key)
            line = https_src.count('\n', 0, sites[0].start()) + 1
            http_controls['http::' + key] = f'../http/src/live.rt#L{line}'
    wired_https = re.findall(r'^    (\w+)\(&\w+, &ca(?:, (?:signal|&origin))?\);\n    println!\("ok http::\1"\);$', https_src, re.M)
    require(len(http_controls) == len(https_peer.CASES) == len(set(wired_https)) == 7
            and tuple(wired_https) == https_peer.CASES and {'http::' + k for k in wired_https} == http_controls.keys()
            and len(https_peer.REQUESTS) == 14 and len(https_peer.RECOVERED) == 1
            and all(cmd in workflow for cmd in ('libcurl4-openssl-dev', 'python3 parity/test_https_peer.py -v',
                '../bazel build //http:live', '../bazel --batch build //http:live',
                '-m analyzers --suite resilience --json http/src/live.rt', 'python3 parity/https_peer.py bazel-bin/http/live',
                'python3 compat/crosscutting/verify.py ../source-dotnet', 'python3 compat/crosscutting/test_verify.py -v')),
            'Missing or reordered HTTPS scenarios or CI controls')
    net_http = 'CrossCutting HTTP OK: typed DI; loopback GET 503 once; POST 201; exact headers and bodies'
    for path, http_checks in [
            ('compat/crosscutting/Program.cs', ['if (args is ["--http"])', 'await HttpControls.Run();']),
            ('compat/crosscutting/HttpControls.cs', [net_http, 'services.AddResilientHttpClient<IProbe, Probe>(',
                'retryCount: 1', 'new TcpListener(IPAddress.Loopback, 0)', 'provider.GetRequiredService<IProbe>()',
                '"GET /health HTTP/1.1"', '"POST /echo?case=2 HTTP/1.1"', 'body.SequenceEqual(Payload)']),
            ('compat/crosscutting/verify.py', [net_http, "subprocess.run(['dotnet', binary, '--http']",
                'if result.stdout.splitlines() != [HTTP_MARKER]:', '\n    http(binary)\n']),
            ('http/curl.c', ['SET(CURLOPT_SSL_VERIFYPEER, 1L)', 'SET(CURLOPT_SSL_VERIFYHOST, 2L)',
                'SET(CURLOPT_FOLLOWLOCATION, 0L)', 'SET(CURLOPT_PROTOCOLS_STR, "https")', 'curl_multi_poll(']),
            ('parity/https_peer.py', ['verify(result.stdout, main, flaky)', 'peer.requests != expected',
                'peer.connections != len(expected) + rejected', 'main.before_retry != [1]', 'result.check_returncode()'])]:
        source_text = (ROOT / path).read_text(encoding='utf-8')
        require(all(fragment in source_text for fragment in http_checks), 'Missing HTTPS control in ' + path)
    for gate, rejected in [('303', 2), ('304', 3)]:
        compiled = {k: outcome for k, (numbers, outcome, _) in probes.items() if gate in numbers}
        require(Counter(compiled.values()) == {'допуск': 1, 'отказ': rejected}
                and all(partial.get(gate, [])[1:].count('compile::' + k) == 1 for k in compiled),
                f'Missing QG-{gate} compiler evidence')
    subscriptions = {k for k in native if k.startswith('eventbus::projection_subscription_')}
    scoped = {k for k, path in postgres.items() if '/live_projection.rt#' in path}
    subscribed = 'postgres::scoped_subscription_drops_each_session_and_skips_failed_write'
    cancel = 'postgres::rebuild_honors_cancellation_and_drops_each_scope'
    mixed = 'postgres::rebuild_reads_mixed_envelopes_and_advances_empty_delta'
    invalid = 'postgres::rebuild_rejects_bad_entries_before_projection'
    failed = 'postgres::rebuild_preserves_committed_prefix_on_sql_failure'
    fold = 'postgres::rebuild_uses_injected_fold_and_one_ordered_snapshot'
    replay = (ROOT / 'compat/postgres/Replay.cs').read_text(encoding='utf-8')
    bridge = (ROOT / 'compat/postgres/Composition.cs').read_text(encoding='utf-8')
    require({k for k, path in postgres.items() if '/live_rebuild.rt#' in path} == {cancel, mixed, invalid, failed}
            and {mixed, invalid} <= set(partial.get('309', [])[1:]) and {mixed, fold} <= set(partial.get('312', [])[1:])
            and 'postgres::composition_reads_committed_projection_without_writing_history' in partial.get('310', [])[1:]
            and (ROOT / 'postgres/src/rebuild.rt').is_file() and 'Replay.Register(' in bridge and 'await Replay.Check(' in bridge
            and all(name in replay for name in ('AddEventStoreRebuild<TestContext>', 'IEventProjector', 'RebuiltRattle',
                                                'RebuiltDotnet', 'await service.RebuildAsync(', 'await retry.RebuildAsync('))
            and 'rebuild_full(&mut full' in (ROOT / 'compat/postgres/src/main.rt').read_text(encoding='utf-8')
            and 'timeout 360s bash postgres/live.sh bazel-bin/postgres/live ../source-dotnet' in workflow,
            'Missing Full ES replay or mixed history controls')
    require(len(subscriptions) == 3 and len(scoped) == 2 and subscribed in scoped and
            all(all(partial.get(n, [])[1:].count(k) == 1 for k in subscriptions | {subscribed})
                for n in ('304', '406')) and
            Counter(partial.get('313', [])[1:]) == Counter(scoped | {cancel,
                'eventbus::projection_scopes_release_before_success_or_failure_and_skip_failed_open'}) and
            "'--storage', source" in (ROOT / 'compat/analyzers/verify.py').read_text(encoding='utf-8') and
            (ROOT / 'compat/analyzers/StorageControls.cs').is_file(), 'Missing storage or subscription evidence')
    actions = {'seedworks::command_request_consumes_input_once_and_preserves_a_failed_write',
               'seedworks::query_request_distinguishes_no_row_from_read_failure',
               'journal_integration_tests::http_actor_rejects_empty_identities_and_forged_body_claims_before_clock',
               'journal_integration_tests::http_record_and_find_enforce_grants_and_preserve_read_only_state'}
    projected = {k for k in native if k.startswith('eventbus::projected_publish_')}
    wired = {k for k, path in postgres.items() if '/live_composition.rt#' in path}
    inputs = 'postgres::composition_policy_rejects_bad_inputs_before_use'
    composition = projected | (wired - {inputs})
    registry = {name for name in native if name.startswith('eventbus::registry_')}
    suspended = 'eventbus::registry_keeps_one_snapshot_across_suspension_and_concurrent_replacement'
    ordered = 'eventbus::registry_orders_writes_then_observers_and_dual_once'
    bus_failure = 'eventbus::registry_propagates_durable_error_without_later_delivery'
    strict = 'eventbus::registry_required_checks_the_call_snapshot_before_notifying'
    awaited = {suspended, ordered, bus_failure, strict, 'eventbus::registry_cancelled_write_after_wake_skips_both_phases_remaining'}
    changes = {suspended, 'eventbus::registry_isolates_types_even_with_identical_descriptions',
               'eventbus::registry_unsubscribes_only_the_first_matching_registration',
               'eventbus::registry_concurrent_changes_preserve_each_registration'}
    require(registry == awaited | changes and Counter(k for k in partial['111'][1:] if k in registry) == Counter(awaited),
            'Missing native registry controls')
    require(len(projected) == 2 and len(wired) == 3 and inputs in wired and actions <= native.keys() and
            all(Counter(partial.get(n, [])[1:]) == Counter(keys) for n, keys in [
                ('403', actions), ('404', wired), ('405', composition | {strict}),
                ('406', composition | subscriptions | {subscribed} | changes)]),
            'Missing API dispatch or composition controls')
    witnesses = {'journal_integration_tests::' + name for name in (
        'http_trace_record_delta_to_find_response', 'query_response_preserves_the_public_columns_of_the_committed_view',
        'http_record_and_find_enforce_grants_and_preserve_read_only_state')}
    trace = json.loads((HERE / 'identity/BC-Journal/trace.json').read_text(encoding='utf-8'))
    require(len(trace) == 13 and trace['event']['changedVO'] == 'Amount' and trace['handled']['command'] == 'Record'
            and Counter(partial.get('601', [])[1:]) == Counter(witnesses) and witnesses <= native.keys()
            and 'analyzers.test_trace' in workflow and '-m analyzers.trace "$service" "$RUNNER_TEMP/journal.jsonl" '
            '--contract "$service/trace.json" --log "$RUNNER_TEMP/native.log"' in workflow,
            'Missing Journal trace contract, analyzer or native results')
    for analyzer, controls in [('trace', ['journal_links', 'routes_and_responses', 'delta_and_view', 'native_evidence']),
                               ('resilience', ['adapter_surface_and_shared_policy_wiring',
                                               'live_client_and_in_memory_mutations',
                                               'all_native_entry_points_in_application_code_are_errors',
                                               'ffi_imports_link_names_and_short_function_pointers',
                                               'only_concrete_blocking_http_in_async',
                                               'function_aliases_do_not_hide_raw_send_or_an_empty_pipeline']),
                               ('stores', ['compiled_clients', 'live_program', 'cli', 'custom_reader_needs_platform_factory_and_actual_writer',
                                           'queryable_operations_require_the_opened_store_and_extended_port',
                                           'column_operations_use_one_library_store', 'column_factories_reject_substitutions',
                                           'generic_column_codec_must_not_shadow_the_library_or_be_replaced']),
                               ('query_ports', ['queryable_capabilities_belong_to_the_actual_receiver',
                                                'live_query_preserves_the_port_and_both_tokens', 'concrete_postgres_views_are_not_query_ports']),
                               ('writeback', ['compiled_clients', 'live_projectors', 'scoped_mutations', 'delegation_is_not_a_name_test',
                                              'columns_use_the_same_two_writeback_ports']),
                               ('vo_serialization', ['compiled_clients', 'warning_free_cli', 'untrusted_call_is_not_an_envelope']),
                               ('invariants', ['compiled_clients', 'only_direct_domain_is_exempt', 'missing_command_is_not_a_pass']),
                               ('interfaces', ['compiled_clients', 'platform_copies_still_match_real_traits', 'warning_cli']),
                               ('bearer', ['strict_host_and_different_policy', 'registration', 'protected_dispatch', 'warning_cli']),
                               ('actions', ['journal_and_catalog', 'real_api_mutations', 'parser_boundaries_and_disguised_sites']),
                               ('composition', ['graph', 'store_bindings', 'bus_and_receipt', 'projection_and_connection',
                                                'shared_schema_cli', 'shared_schema_requires_connected_factories']),
                               ('rebuild', ['registered_projector', 'source_and_cancellation', 'snapshot_and_recorded_version',
                                            'scope_and_write_result', 'cli_and_invalid_inputs'])]:
        tests = (ROOT / f'analyzers/test_{analyzer}.py').read_text(encoding='utf-8')
        require((ROOT / f'analyzers/{analyzer}.py').is_file() and all(f'def test_{case}(' in tests for case in controls),
                f'Missing {analyzer} analyzer controls')
    verify_pg = (ROOT / 'compat/postgres/verify.py').read_text(encoding='utf-8')
    column_replay = 'postgres::columns_incremental_matches_full_rebuild_with_empty_delta'
    column_cases = {
        'postgres::columns_preserve_values_nulls_and_version_guards': ('302', '305'),
        'postgres::columns_reject_untrusted_layout_and_bad_width': ('302',),
        'postgres::columns_migration_rejects_schema_drift_without_altering_rows': ('302',),
        'postgres::columns_reject_bad_cells_and_cancel_before_submission': ('302', '306'),
        'postgres::columns_filter_nullable_text_before_decoding': ('302',),
        'postgres::columns_concurrent_writers_commit_only_one_equal_version': ('305',),
        column_replay: ('305', '306', '312'),
    }
    require({k for k, path in postgres.items() if '/live_columns.rt#' in path} == column_cases.keys()
            and all(partial.get(n, [])[1:].count(key) == 1 for key, gates in column_cases.items() for n in gates),
            'Missing PostgreSQL typed column checks')
    column_steps = ["['dotnet', dll, 'columns-seed']", "['bazel-bin/compat/postgres/exchange']", "['dotnet', dll, 'columns-verify']"]
    require(all(verify_pg.count(step) == 1 for step in column_steps)
            and [verify_pg.index(step) for step in column_steps] == sorted(verify_pg.index(step) for step in column_steps),
            'Missing or reordered column exchange')
    for path, column_markers in [
            ('Program.cs', ['await ColumnsExchange.Run(connection, args[0] == "columns-seed");']),
            ('ColumnsExchange.cs', ['new PostgresReadModelStore<TestContext, Item>', 'new PostgresReadRepository<TestContext, Item>',
                                    'await CheckColumns(db);', 'await writer.UpsertAsync(first);', 'await store.UpsertIfNewerAsync(final)',
                                    'await reader.GetByIdAsync(expected.Id)', 'EF columns seed OK: 2 rows at 42',
                                    'EF columns verify OK: 3 rows, 93 -> 120']),
            ('src/main.rt', ['impl ColumnCodec for DetailsCodec', 'verify_columns(&dsn);', 'columns 42/93',
                             'policy.column_store(dsn, "ReadModel", "ColumnRows", DetailsCodec, &ct)',
                             'view.upsert_if_newer(updated.clone(), &ct)', 'view.select(&query, &ct)']),
            ('verify.py', ['EF columns seed OK: 2 rows at 42', 'columns 42/93', 'EF columns verify OK: 3 rows, 93 -> 120',
                           'PostgreSQL columns OK: EF 42 -> Rattle 93 -> EF 120; 8 columns, NULL and empty, literal text, stale and equal rejected'])]:
        content = (ROOT / 'compat/postgres' / path).read_text(encoding='utf-8')
        require(all(marker in content for marker in column_markers), f'Missing typed column exchange in {path}')
    folded = {
        'postgres::fold_online_history_matches_rebuild_and_repeat': ('312', '606'),
        'postgres::fold_rollback_keeps_stream_and_session_usable': ('301',),
        'postgres::fold_rejects_non_json_and_incompatible_registry': ('309',),
        'postgres::fold_fails_on_invalid_prefix_behind_valid_head': ('606',),
        'postgres::fold_concurrent_writers_cannot_branch': ('208', '312'),
        'postgres::fold_checks_stored_metadata_and_commit_outcome': ('301',),
    }
    require({k for k, path in postgres.items() if '/live_fold.rt#' in path} == folded.keys()
            and all(partial.get(n, [])[1:].count(key) == 1 for key, gates in folded.items() for n in gates),
            'Missing PostgreSQL custom fold controls')
    for path, fold_checks in [
            ('Program.cs', ['await FoldExchange.Run(', '"FoldCommands"']),
            ('FoldExchange.cs', ['IEventStreamRehydrator<TestContext, HistoryModel>', 'new FullEventSourcingRepository<',
                                 'await repo.SaveEventAsync(', 'await repo.GetById(', 'await repo.GetByIdAndVersion(',
                                 'await repo.GetByCorrelationToken(', 'await repo.GetEventCountAsync(', 'checked(added + inc.Value)']),
            ('src/main.rt', ['verify_fold(&dsn);', 'impl Rehydrator for CountChanges', 'FullEventStore::with_rehydrator(',
                             '"FoldCommands"', 'repo.save(conflict.event().unwrap())', 'custom fold 10/15/23']),
            ('verify.py', ["['dotnet', dll, 'fold-seed']", "['dotnet', dll, 'fold-verify']", 'custom fold 10/15/23',
                           'EF fold seed OK:', 'EF fold verify OK:', 'PostgreSQL custom fold OK:'])]:
        text = (ROOT / 'compat/postgres' / path).read_text(encoding='utf-8')
        require(all(marker in text for marker in fold_checks), f'Missing custom Full ES exchange in {path}')
    queries = {'postgres::query_' + suffix for suffix in (
        'orders_pages_and_exclusive_cursors', 'matches_literal_text_and_inclusive_bounds',
        'filters_and_counts_before_decoding', 'rejects_bad_windows_and_propagates_cancellation',
        'excludes_tombstones_from_pages_and_counts')}
    require({k for k, path in postgres.items() if '/live_query.rt#' in path} == queries
            and all(partial.get('302', [])[1:].count(k) == 1 for k in queries)
            and 'postgres::query_orders_pages_and_exclusive_cursors' in partial.get('204', [])[1:]
            and (ROOT / 'seedworks/src/query.rt').is_file(), 'Missing PostgreSQL query controls')
    for path, query_checks in [
            ('Program.cs', ['await Queries.Seed(connection);', 'await Queries.Check(connection);']),
            ('Queries.cs', ['IQueryableReadRepository<TestContext, Projection>', 'repository.GetQueryable()',
                            'matches.LongCountAsync()', 'Ordered(matches).Skip(', '"keyset page"',
                            '"literal contains"', '"literal prefix"', '"wrong version for ID"']),
            ('src/main.rt', ['verify_queries(&dsn);', '"QueryRows"', 'view.count_matching(&q.filter',
                             'view.select(&q, &ct)', 'Some(RowCursor', 'TextMatch::StartsWith', 'TextMatch::Contains']),
            ('verify.py', ['EF seed OK: 7 query rows', '2 then 0; filtered query OK',
                           'rolled back; IQueryable OK', 'PostgreSQL queries OK:'])]:
        text = (ROOT / 'compat/postgres' / path).read_text(encoding='utf-8')
        require(all(marker in text for marker in query_checks), f'Missing shared EF query check in {path}')
    originals = [k for k, (p, _) in cases.items() if p == 'EventBus.InMemory.Tests']
    controls = (ROOT / 'compat/postgres/BusControls.cs').read_text(encoding='utf-8')
    bus_marker = 'InMemory controls OK: type isolation; durable order; observer errors; cancellation; snapshot; duplicates; concurrent changes'
    require([mapped.get(k) for k in ('PublishAsync_WaitsForDurableHandler_ThenDispatchesProjection',
                                     'PublishAsync_DurableFailure_PropagatesAndSkipsProjection',
                                     'PublishAsync_DurableHandlerWithObserver_DeliversOnlyOnce')] == [suspended, bus_failure, ordered]
            and verify_pg.count(bus_marker) == controls.count(bus_marker) == 1
            and "subprocess.check_output(['dotnet', dll, 'bus']" in verify_pg
            and 'await BusControls.Run();' in (ROOT / 'compat/postgres/Program.cs').read_text(encoding='utf-8')
            and all(controls.count('await ' + probe + '();') == 1 for probe in (
                'ContextsAndEmpty', 'OrderAndObservers', 'FailureAndCancellation', 'SnapshotAcrossAwait',
                'DuplicateRemoval', 'ConcurrentChanges')) and 'new InMemoryEventBus(log)' in controls
            and 'await entered.Task.WaitAsync(Limit);' in controls and 'await Task.WhenAll(changes)' in controls,
            'Missing InMemory source or registry comparison')
    require((ROOT / 'postgres/src/liveprogram.rt').is_file() and (ROOT / 'compat/postgres/Composition.cs').is_file()
            and len(originals) == 3 and all(mapped[k].startswith('eventbus::') for k in originals)
            and all(name in verify_pg for name in ['EF composition OK: cancelled at 42, resumed to 93; both rebuilds match incremental',
                                                   'Rattle exchange OK: Full ES rebuild writes 2 then 0', 'EventBus.InMemory.Tests',
                                                   "check_trx(work / 'bus.trx', suites[suite])", 'database_groups(suites)'])
            and 'await Composition.Check(' in (ROOT / 'compat/postgres/Program.cs').read_text(encoding='utf-8'),
            'Missing source DI or InMemory check')
    commands = {line.strip().removeprefix('run: ') for line in workflow.splitlines()}
    require({'python3 compat/original/test_verify.py ../source-dotnet -v',
             'python3 compat/original/verify.py ../source-dotnet',
             'python3 compat/crosscutting/verify.py ../source-dotnet',
             'python3 compat/analyzers/verify.py ../source-dotnet',
             'timeout 360s bash postgres/live.sh bazel-bin/postgres/live ../source-dotnet'} <= commands
            and 'compat/postgres/verify.py' in (ROOT / 'postgres/live.sh').read_text(encoding='utf-8'),
            'Missing original xUnit execution or TRX controls')
    once = {key for key, path in postgres.items() if '/live_once.rt#' in path}
    retained = {k for k in native if k.startswith('testing::soft_delete_')}
    retention_pg = {k for k, path in postgres.items() if '/live_soft_delete.rt#' in path}
    require(len(retained) == 5 and len(retention_pg) == 3
            and Counter(partial.get('709', [])[1:]) == Counter(retained | retention_pg)
            and (ROOT / 'testing/src/soft_delete.rt').is_file()
            and 'pub struct RetainedStore' in (ROOT / 'postgres/src/read.rt').read_text(encoding='utf-8'),
            'Missing or substituted QG-709 retention controls')
    require(len(once) == 9 and Counter(partial.get('207', [])[1:]) == Counter(once)
            and 'bash postgres/live.sh bazel-bin/postgres/live ../source-dotnet' in workflow
            and 'await source.GetByCorrelationToken(first, default)' in
            (ROOT / 'compat/postgres/Program.cs').read_text(encoding='utf-8'), 'Missing QG-207 Full ES evidence')
    require(all(s in workflow for s in ('//parity/resilience:resilience_clients', 'analyzers.test_resilience',
            '//parity/completion:completion_clients', 'analyzers.test_completion',
            '//parity/markers:marker_clients', '//parity/mutability:mutability_clients', 'analyzers.test_domain_types',
            '//parity/aggregates:dtf_aggregate_clients', '//parity/aggregates:factory_test',
            '//parity/factories:factory_clients', 'analyzers.test_factories',
            '//parity/validators:validator_clients', 'analyzers.test_validators',
            '//parity/layout:layout_clients', 'analyzers.test_layout', 'analyzers.test_transitions',
            '//parity/providers:provider_clients', 'analyzers.test_provider',
            '//parity/infrastructure:infrastructure_clients', 'analyzers.test_infrastructure',
            '//parity/invariants:invariant_clients', 'analyzers.test_invariants',
            '//parity/interfaces:interface_clients', 'analyzers.test_interfaces',
            '-m analyzers.invariants parity/invariants/src/clean --command Adjust',
            '-m analyzers.interfaces parity/interfaces/src/clean --context Counts --deny-warnings',
            '//parity/stores:store_clients', '//parity/writeback:writeback_clients', '//parity/vo_serialization:vo_clients',
            'analyzers.test_stores', 'analyzers.test_writeback', 'analyzers.test_vo_serialization', 'analyzers.test_rebuild',
            '-m analyzers.rebuild postgres/src/live_flow.rt --entry rebuild_view --projector SnapshotProjector '
            '--value dtf_serialization::Scalar --deny-warnings',
            '-m analyzers.stores postgres/src/liveprogram.rt --event deliver --read open_view',
            '-m analyzers.writeback postgres/src/liveprogram.rt --handler CountsEventHandler',
            '-m analyzers.writeback postgres/src/live_flow.rt --entry persist_delta',
            '-m analyzers.writeback postgres/src/live_columns.rt --entry apply_totals',
            '-m analyzers.vo_serialization parity/vo_serialization/src/clean',
            '//parity/notifiers:notifier_clients', 'analyzers.test_notifiers',
            '//parity/adapters:adapter_clients', 'analyzers.test_adapters',
            '//parity/field_ports:field_clients', 'analyzers.test_field_ports',
            '//parity/reachability:reach_api', 'analyzers.test_reachability',
            '//parity/dispatch:dtf_dispatch_clients', '//parity/dispatch:dispatch_test',
            '//parity/application:handler_clients', 'analyzers.test_application',
            '//parity/handler_logic:logic_clients', 'analyzers.test_handler_logic',
            '//parity/query_ports:query_clients', 'analyzers.test_query_ports',
            '//parity/dto:dto_clients', '//parity/actors:actor_clients', 'analyzers.test_dto', 'analyzers.test_actor',
            '//parity/read_models:read_model_clients', '//parity/projections:projection_clients',
            'analyzers.test_read_models', 'analyzers.test_projections', 'compat/analyzers/verify.py ../source-dotnet',
            'analyzers.test_actions analyzers.test_composition',
            '-m analyzers.actions "$service/src/Journal.Api/Program.rt" --entry Program::dispatch',
            'query --output=streamed_jsonproto //postgres:all > "$RUNNER_TEMP/postgres.jsonl"',
            '-m analyzers.composition postgres/src/liveprogram.rt "$RUNNER_TEMP/postgres.jsonl" --target //postgres:live_program '
            '--command deliver --query find --context Counts --handler CountsEventHandler --value dtf_serialization::Scalar '
            '--schema Composed --view ReadModel.ComposedCounts.Amount --deny-warnings', '-m analyzers.test_composition "$RUNNER_TEMP/postgres.jsonl"',
            'dotnet build -c Release ../source-dotnet/Examples/EventBus.InMemory.Tests/DigiTFactory.Libraries.EventBus.InMemory.Tests.csproj',
            '-m analyzers.read_models "$service/src/Journal.InternalContracts/Record.rt" --context JournalContext --model RecordReadModel',
            '-m analyzers.projections postgres/src/live_projection.rt --context Counts --handler CountsEventHandler '
            '--value dtf_serialization::Scalar --error dtf_postgres::Error',
            'parity/test_contracts.py', 'parity/contracts.py ../bazel',
            '-m analyzers.dto "$service/src/Journal.InternalContracts/Record.rt" --command Record=Recorded '
            '--query Find=Found:RecordReadModel --columns RecordReadModel=amount:i32,version:i64 --event AmountDeltaEvent --deny-warnings',
            '-m analyzers.actor "$service/src/Journal.Api/Program.rt" --entry Program::dispatch',
            '-m analyzers.reachability "$service" "$RUNNER_TEMP/journal.jsonl" --entry journal_api::Api::handle '
            '--require journal_services::JournalProvider::new --require journal_services::JournalProvider::record '
            '--require journal_services::provider::submit',
            '-m analyzers.provider "$service/src/Journal.DomainServices/provider.rt" --domain-crate journal_domain '
            '--contracts-crate journal_contracts --entry submit=Record:record:expected',
            '-m analyzers.application "$service/src/Journal.Application/handlers.rt" --services-crate journal_services '
            '--contracts-crate journal_contracts --command record=Record:JournalProvider:record --query query',
            '-m analyzers.layout "$service/src/Journal.Domain"', '-m analyzers.layout parity/transitions/BC-Ledger/src/Ledger.Domain',
            '-m analyzers --require-context --require-operations parity/transitions/BC-Ledger/src/Ledger.Domain',
            '//parity/transitions/BC-Ledger/src/Ledger.Domain.Tests:domain_test',
            '-m analyzers.coverage parity/transitions/BC-Ledger/src/Ledger.Domain.Tests --domain-crate ledger_domain '
            '--transitions --test-crate dtf_ledger_domain_tests --log "$RUNNER_TEMP/native.log"',
            '-m analyzers.health --require-app "$service/src/Journal.Api"',
            'analyzers.test_coverage', 'analyzers.test_naming', '-m analyzers.coverage ', '--domain-crate journal_domain',
            '--test-crate dtf_journal_domain_tests --log "$RUNNER_TEMP/native.log"', '//parity/naming:naming_tests',
            'parity/naming/verify.py "$RUNNER_TEMP/naming.log"')), 'Missing analyzer client or coverage controls')
    verifier = (ROOT / 'compat/analyzers/verify.py').read_text(encoding='utf-8')
    for mode, name in (('resilience', 'Resilience'), ('completion', 'Completion'), ('domain-types', 'DomainType'),
                       ('factories', 'Factory'), ('specifications', 'Specification'), ('services', 'Services'),
                       ('application', 'Application')):
        require('--' + mode in verifier and (ROOT / f'compat/analyzers/{name}Controls.cs').is_file(),
                f'Missing .NET {mode} controls')
    require({'005', '006', '007', '010', '011', '012', '013', '014', '015', '020'} <= partial.keys(),
            'Missing domain type evidence')
    for key, (numbers, _, _) in {**models, **results}.items():
        require('analyze::' + key in partial[numbers[0]][1:], f'Missing factory or result witness: {key}')
    require('aggregate_clients::factory_keeps_empty_identity_until_first_decision' in partial['012'][1:] and
            'aggregate_clients::restored_factory_and_decision_paths_agree_on_delta' in partial['007'][1:],
            'Missing behavior tests for factory and result contracts')
    require({'compile::replace_amount', 'compile::mutate_model'} <= set(partial['011'][1:]),
            'Missing public and private model API controls')
    require(Counter(kind for _, kind, _ in rules.values()) == {'допуск': 16, 'отказ': 21},
            'Missing compiled specification clients')
    for key, (numbers, _, _) in rules.items():
        for number in numbers:
            if number != '018':  # QG-018 is generated separately, checked in validation_controls.
                require('analyze::' + key in partial.get(number, [])[1:], f'Missing specification witness: {key}')
    require(Counter(kind for _, kind, _ in modules.values()) == {'допуск': 9, 'предупреждение': 6} and
            Counter(partial.get('022', [])[1:]) == Counter('analyze::' + k for k in modules),
            'Missing or substituted domain module witnesses')
    lifecycle = 'ledger_domain_tests::ledger_lifecycle_covers_every_pair'
    isolated = {key for key in native if key.startswith('ledger_domain_tests::')} - {lifecycle}
    trace_checks = {key for key in native if key.startswith('testing::trace_')}
    require(len(isolated) == 4 and len(trace_checks) == 5 and
            Counter(partial.get('019', [])[1:]) == Counter(trace_checks | {lifecycle}) and
            isolated | {lifecycle} <= set(partial.get('605', [])[1:]) and isolated <= set(partial.get('702', [])[1:]) and
            (HERE / 'transitions/BC-Ledger/src/Ledger.Domain.Tests/transitions.json').is_file(),
            'Missing or substituted transition witnesses')
    require(Counter(kind for _, kind, _ in registration.values()) == {'допуск': 5, 'отказ': 13, 'предупреждение': 2}
            and Counter(kind for _, kind, _ in ports.values()) == {'допуск': 10, 'отказ': 20},
            'Missing compiled provider or infrastructure controls')
    for package, cases_for_gate, expected in (
            ('notifiers', decorators, {'допуск': 5, 'отказ': 12}), ('adapters', buses, {'допуск': 10, 'отказ': 15}),
            ('field_ports', fields, {'допуск': 4, 'отказ': 12}),
            ('invariants', outside, {'допуск': 8, 'отказ': 12}), ('interfaces', duplicates, {'допуск': 6, 'предупреждение': 10}),
            ('application', handlers, {'допуск': 6, 'отказ': 22, 'предупреждение': 1}),
            ('dto', contracts, {'допуск': 4, 'отказ': 9, 'предупреждение': 12}),
            ('actors', principals, {'допуск': 4, 'отказ': 12}),
            ('read_models', views, {'допуск': 5, 'отказ': 9}), ('projections', observers, {'допуск': 3, 'отказ': 9}),
            ('stores', bindings, {'допуск': 14, 'отказ': 18}), ('writeback', writes, {'допуск': 5, 'отказ': 15}),
            ('vo_serialization', vo_json, {'допуск': 9, 'отказ': 11}),
            ('handler_logic', logic, {'допуск': 10, 'отказ': 25}), ('query_ports', readers, {'допуск': 22, 'отказ': 31}),
            ('reachability', paths, {'допуск': 5, 'предупреждение': 7, 'не определено': 2})):
        suite = 'actor' if package == 'actors' else package
        require(Counter(kind for _, kind, _ in cases_for_gate.values()) == expected
                and (HERE / package / 'BUILD.bazel').is_file()
                and (ROOT / 'analyzers' / f'test_{suite}.py').is_file(), f'Missing {package} clients or tests')
    for key, (numbers, _, _) in {**registration, **ports, **decorators, **buses, **fields, **paths,
                                 **handlers, **logic, **readers, **contracts, **principals, **views, **observers,
                                 **outside, **duplicates, **bindings, **writes, **vo_json}.items():
        for number in numbers:
            require(partial.get(number, [])[1:].count('analyze::' + key) == 1, f'Missing QG-{number} witness: {key}')
    protocol = {k for k in native if k.startswith('testing::delta_protocol_')}
    delayed = 'postgres::delayed_projection_cannot_replace_a_newer_row'
    require(len(protocol) == 5 and delayed in postgres and all(
        delayed in partial.get(n, [])[1:] for n in ('305', '306')) and
        protocol <= set(partial.get('305', [])[1:] + partial.get('306', [])[1:]), 'Missing delta protocol witnesses')
    for name, numbers in (
            ('query_response_preserves_the_public_columns_of_the_committed_view', ('205', '501')),
            ('http_actor_rejects_empty_identities_and_forged_body_claims_before_clock', ('209',)),
            ('http_record_and_find_enforce_grants_and_preserve_read_only_state', ('201', '205', '206', '209')),
            ('handler_propagates_load_and_admission_cancellation_separately', ('202', '210')),
            ('handler_forwards_command_and_returns_the_actual_writer_error', ('202', '210')),
            ('command_and_query_posts_use_distinct_ports', ('202', '204', '211', '212'))):
        witness = 'journal_integration_tests::' + name
        require(witness in native and all(partial.get(n, [])[1:].count(witness) == 1 for n in numbers),
                f'Missing handler execution witness: {witness}')
    dispatch = {'notifier_preserves_each_original_decision': ('103',),
                'dispatch_saves_success_and_warning_once_and_skips_refusal': ('104', '112'),
                'dispatch_propagates_stale_write_without_projecting': ('104', '111'),
                'adapter_requires_a_registered_durable_handler': ('104',),
                'projection_failure_preserves_commit_and_continues_observers': ('104', '111')}
    require({k for k in native if k.startswith('dispatch_clients::')} == {'dispatch_clients::' + k for k in dispatch}
            and all(partial.get(gate, [])[1:].count('dispatch_clients::' + k) == 1
                    for k, numbers in dispatch.items() for gate in numbers), 'Missing dispatch execution witnesses')
    observed = {name for name in native if name.startswith('eventbus::provider_')}
    evidence_keys = set().union(*(partial.get(n, [])[1:] for n in ('101', '102', '105', '109')))
    require(len(observed) == 7 and observed <= evidence_keys
            and {'compile::register_observer', 'compile::missing_observer'} <= set(partial.get('105', [])[1:])
            and 'postgres::durable_queue_rebuild_and_redelivery_match' in partial.get('102', [])[1:]
            and 'journal_integration_tests::http_record_and_find_enforce_grants_and_preserve_read_only_state'
            in partial.get('105', [])[1:], 'Missing provider execution witnesses')
    for number, required in {
        '201': ['seedworks::command_request_consumes_input_once_and_preserves_a_failed_write',
                'seedworks::query_request_distinguishes_no_row_from_read_failure'],
        '016': ['compile::typed_rules', 'joint::assertion_as_validator', 'joint::validator_as_assertion'],
        '017': ['seedworks::typed_only_and_explicit_skips_agree_with_function_predicates',
                'joint::state_before_command', 'joint::finish_before_state',
                'seedworks::mixed_typed_and_function_rules_preserve_registration_order'],
        '023': ['joint::' + name for name in decisions.TERMINALS],
        '024': ['seedworks::typed_command_input_does_not_enter_the_candidate_or_event'],
        '702': ['journal_domain_tests::record_rejects_advance_validator_when_version_does_not_increase'],
    }.items():
        require(set(required) <= set(partial.get(number, [])[1:]), f'Missing typed rule controls: QG-{number}')
    require('parity/test_descriptors.py ../source-dotnet' in workflow and 'compat/analyzers/verify.py ../source-dotnet' in workflow
            and 'def test_every_analyzer_diagnostic_contains_canonical_qg_help_link(' in
            (HERE / 'test_descriptors.py').read_text(encoding='utf-8'), 'Missing diagnostic help checks')
    for command in ('../bazel build //compat/results:decisions',
                    'dotnet build -c Release compat/results/dotnet/Reference.csproj -p:DtfSource="$GITHUB_WORKSPACE/source-dotnet" -p:WarningsAsErrors=NU1603',
                    'python3 compat/results/verify.py', 'python3 compat/results/test_verify.py -v',
                    'python3 parity/test_surface.py ../source-dotnet -v',
                    'run: python3 parity/surface.py ../source-dotnet --assemblies'):
        require([line.strip() for line in workflow.splitlines()].count(command) == 1, f'Missing CI command: {command}')
    for source in ('src/main.rt', 'dotnet/Program.cs', 'dotnet/Reference.csproj', 'verify.py', 'test_verify.py'):
        require((ROOT / 'compat/results' / source).is_file(), f'Missing decision control: {source}')
    context_controls(workflow, partial, probes, types)
    validation_controls(partial, probes, rules)
    legacy_controls(partial, probes, mapped)
    crud = repository_controls(partial, probes, postgres, readers)
    require({k: kind for k, (numbers, kind, _) in probes.items() if '018' in numbers} == {
        'typed_rules': 'допуск', 'warning_validator': 'допуск', 'success_for_rejection': 'отказ',
        'success_for_typed_failure': 'отказ', 'pass_for_assertion_failure': 'отказ'}, 'Wrong QG-018 controls')

    def link(name, gate=None):
        if name.startswith(('compile::', 'analyze::', 'joint::')):
            mode, key = name.split('::', 1)
            index = mechanisms[mode]
            require(key in index, f'Missing {mode} probe: {name}')
            numbers, kind, path = index[key]
            require(gate in numbers, f'Wrong gate for {name}: {gate}')
            mechanism = {'compile': 'компилятор', 'analyze': 'анализатор', 'joint': 'анализатор + компилятор'}[mode]
            return f'[{mechanism}: {kind} `{key}`]({path})'
        if name.startswith('bearer::'):
            require(gate == '408' and name in auth, f'Missing JWT HTTP scenario: {name}')
            return f'[`{name}`]({auth[name]})'
        if name.startswith('http::'):
            require(name.removeprefix('http::') in http_targets.get(gate, ()), f'Missing HTTPS scenario: {name}')
            return f'[`{name}`]({http_controls[name]})'
        if name.startswith('postgres::'):
            require(name in postgres, f'Missing PostgreSQL scenario: {name}')
            return f'[`{name}`]({postgres[name]})'
        require(name in native, f'Missing Rattle test: {name}')
        return f'[`{name}`]({native[name]})'

    projects = Counter(p for p, _ in cases.values())
    links = Counter(cases[key][0] for key in mapped)
    lines = [
        '# Покрытие исходных сценариев и Quality Gates', '',
        f'Срез [DigiTFactory.Libraries]({UPSTREAM}/Docs/qg/README.md) `{REV[:7]}`. '
        'Счёт по исходникам, не отчёт о запуске .NET. 103 Fact и 14 Theory '
        '(43 InlineData и 2 × 3 Formats). Для InlineData указан номер исходной строки.', '',
        f'**{len(mapped)} из {len(cases)} сценариев имеют отдельные связи с Rattle.** '
        f'Нативных тестов с клиентами: {len(native)}. Связь фиксирует проверяемое поведение, '
        'а не тождество API. Несколько проверок могут находиться в одном тесте. '
        'У InMemory есть синхронный API, конкурентный реестр и отдельная очередь. Completion::wait блокирует поток, receive().await — нет. '
        'Ошибки выражены через Result/Option вместо исключений. Проверки .NET-эталонов не засчитаны.', '',
        '[Реестр публичных типов](surface.md) ведётся отдельно: запись о типе не означает перенос всех его методов. '
        'Проверка по метаданным шести собранных библиотек не зависит от того, вызывают ли их тесты.', '',
        'Дополнительная [сверка SeedWorks](../compat/results/verify.py) запускает [.NET](../compat/results/dotnet/Keys.cs) '
        'и [Rattle](../compat/results/src/keys.rt) с `--keys`: 11 строк на реализацию. Пара без токена, '
        'агрегат со строковым ключом, событие с отдельными Guid и AggregateId, восемь типов взаимодействия. '
        'Проверки [маркеров](../analyzers/test_context_markers.py) не определяют соответствие бизнес-ключа потоку. ' +
        ', '.join(link('seedworks::' + key) for key in (
            'versioned_key_works_without_a_correlation_token', 'versioned_key_can_borrow_and_move_nonclone_fields',
            'typed_root_and_model_keep_the_same_context_and_metadata', 'keyed_event_retains_both_identifiers_and_the_original_decision',
            'keyed_event_checks_wire_name_and_version_even_with_explicit_markers',
            'interaction_codes_match_the_declared_order_and_reject_unknown_values')), '',
        '[Независимая проверка правил](../seedworks/src/validation.rt): `--validation`: 8 строк на реализацию. '
        '[Исходный класс](../compat/results/dotnet/Validation.cs) и [клиент Rattle](../compat/results/src/validation.rt) '
        'сверяют порядок предикатов, повторное чтение свойств, дубли регистрации и причины, null, произвольный код, '
        'Outcome и две унарные роли. Это не решение о публикации события. ' + ', '.join(link('seedworks::' + key) for key in (
            'operation_data_uses_the_same_delta_as_the_decision', 'validation_runs_every_predicate_before_reading_failed_properties',
            'validation_distinguishes_empty_case_and_unicode_keys_in_insertion_order',
            'validation_rejects_repeated_handle_after_its_predicate_even_on_pass',
            'validation_stops_materialization_at_null_or_repeated_reason', 'validation_distinguishes_handles_for_zero_sized_rules',
            'validation_treats_the_result_as_payload_not_a_decision', 'unary_roles_validate_only_the_supplied_snapshot')), '',
        '[Контракты Repository](../seedworks/src/crud.rt): `--repository`: 6 строк на реализацию. '
        '[.NET](../compat/results/dotnet/Repository.cs) проверяет метаданные пяти интерфейсов, затем исходный '
        '`ToSingle` из Dal над LINQ to Objects. [Rattle](../compat/results/src/repository.rt) сверяет порядок, '
        'отсутствие модели, кратность, default и два неизвестных кода. Это не сравнение ORM или провайдеров SQL. ' +
        ', '.join(link('seedworks::' + key) for key in ('single_read_mode_preserves_wire_codes_and_rejects_unknown_values',
            'single_read_uses_order_not_extrema_and_rejects_even_identical_duplicates',
            'crud_page_index_never_wraps_or_changes_the_read_model_page_origin',
            'crud_isolation_rejects_unsupported_transaction_levels')), '',
        f'Отдельно [PostgreSQL CRUD](../postgres/src/crud.rt) — {len(crud)} сценариев. Это целые модели, не журнал событий '
        'или команды проекций. Реальные транзакции, три уровня изоляции и пять форм вызова функций и процедур. ' +
        ', '.join(map(link, crud)), '',
        'CI требует **146 исходных случаев через VSTest**: [105 Roslyn](../compat/analyzers/verify.py), '
        '[5 PostgreSQL и 3 InMemory](../compat/postgres/verify.py), [15 Employee, 4 Testing, 8 VO и 6 EventBus.Serialization]'
        '(../compat/original/verify.py). Сверяются полные имена с аргументами в представлении xUnit, уникальные исполнения '
        'и счётчики TRX. Ещё шесть CrossCutting вызываются напрямую дважды; это не 152 успешных результата VSTest. '
        '[Проверки подмен](../compat/original/test_verify.py) не заменяют запуск этих проектов.', '',
        '[Операции совместимости](../seedworks/src/legacy.rt): `--legacy`: 15 строк на реализацию. '
        '[.NET](../compat/results/dotnet/Legacy.cs) и [Rattle](../compat/results/src/legacy.rt) сверяют порядок, '
        'повторы, пустой список, выбор операции, проверку прежней модели и передачу команды пользовательской операции. '
        'CLR может дважды учесть одну спецификацию и потерять другую без роли. В Rattle роль явная. '
        'Новые команды не должны пользоваться этим API: [QG-023](../analyzers/test_construction.py), '
        '[QG-203](../analyzers/test_handler_logic.py), [QG-607](../analyzers/test_invariants.py). ' +
        ', '.join(link('seedworks::legacy_' + key) for key in (
            'empty_list_is_not_a_rejection_or_an_implicit_skip', 'mixed_list_groups_roles_without_deduplicating_occurrences',
            'blocked_command_runs_all_validators_but_no_assertions', 'state_errors_displace_command_warnings_in_input_order',
            'named_aggregate_borrows_the_registry_not_the_factory_model', 'failure_reads_name_once_and_preserves_nonblank_whitespace',
            'custom_operation_receives_the_callers_scope_and_command')), '',
        'Четыре старых сценария Hive.Employee проверяют и [стенд](../testing/src/migration.rt), и API SeedWorks. '
        'Стенд запрещает подмену исхода. Публичные конструкторы результатов не перенесены. '
        'Test1 проверяет выбор операции по имени, а не сохранение сотрудника.', '',
        'В EventBus.Serialization сравнивается [формат сообщений](../transport/src/lib.rt), а не работа '
        'брокеров. [Межъязыковой тест](../compat/transport.py) использует исходные .NET-сериализаторы Kafka '
        'и Postgres. DTO шины не заменяет запись Event Store.', '',
        f'Отдельно [PostgreSQL](live.py): число сценариев в hosted-программе — {len(postgres)}. Это не `#[test]`. '
        'В CI требуются [отдельный сервер](../postgres/live.sh), успешный выход и каждый маркер ровно один раз. '
        'Вместо выбора сборки миграций EF проверяется однократная настройка функции миграции по умолчанию '
        'или от потребителя и фактическое создание объектов БД. [Отрицательные контроли](test_live.py).', '',
        '[Дополнительный порт запросов](../seedworks/src/query.rt): пять [проверок на БД](../postgres/src/live_query.rt). '
        '[EF](../compat/postgres/Queries.cs) и [Rattle](../compat/postgres/src/main.rt) читают одни семь строк: '
        'фильтр 50…93 и буквальное вхождение, сортировка Version DESC / Id ASC, ID 2,4,6,3; '
        'вторая страница и продолжение после (93,4) дают 6,3. Вне окна версий проверяются также `%` и `_`. '
        'Не произвольный LINQ, не общий снимок двух запросов и не дополнительные исходные xUnit.', '',
        f'QG-302/305/306: {len(column_cases)} проверок [многоколоночных MV](../postgres/src/live_columns.rt). '
        '[EF](../compat/postgres/ColumnsExchange.cs) создаёт таблицу с восемью столбцами, '
        '[Rattle](../compat/postgres/src/main.rt) использует иной порядок полей. Сверяются значения и записи '
        '42 → 93 → 120, NULL и пустая строка, отказ при меньшей и равной версии. '
        'Атомарная проверка версии при конкуренции подтверждается для [ColumnStore](../postgres/src/columns.rt), не EF.', '',
        'QG-207: [Full ES в .NET](../compat/postgres/Program.cs) и [Rattle](../compat/postgres/src/main.rt) '
        'читают по токенам версии 42 и 93 и не находят токен StateOnly. .NET допускает повтор токена для другого ID '
        '(контроль в откатываемой транзакции). [OnceStore](../postgres/src/once.rt) — усиление, а не поведение '
        'исходной схемы. [Сценарии](../postgres/src/live_once.rt) различают отложенную ошибку COMMIT с SQLSTATE 40003 '
        'и отброшенный ответ после успешного COMMIT. После перезапуска отдельно проверяется повтор без нового решения.', '',
        '[Storage](../compat/analyzers/StorageControls.cs): 77 клиентских компиляций Roslyn, 36 чистых, '
        '92 диагностики всех семи анализаторов. QG303 в .NET ищет `*ReadModel` с собственным свойством `Version`; '
        'QG304 смотрит только на маркер у `*EventHandler`, не на `IObserver` или `*EventConsumer`. '
        f'В Rattle [модели](read_models) — {len(views)} клиентов, [роли](projections) — {len(observers)}. '
        f'[Подключения](stores) — {len(bindings)}, [запись проекций](writeback) — {len(writes)}, '
        f'[сериализация VO](vo_serialization) — {len(vo_json)}. Один проектор может проверять два правила. '
        f'Для [project_delta](../seedworks/src/repository.rt) — {len(protocol)} тестов и '
        f'[чередование двух сессий на PostgreSQL]({postgres[delayed]}). '
        '[Подписка и replay](../postgres/src/live_projection.rt) проверяют выход из каждой сессии по PID. '
        'Это не проверка контейнера DI или всех транзитивных зависимостей обработчика.', '',
        'QG-307/308: профиль Full ES с одной версионной строкой на ID, `Serializer` и прямым проектором. '
        '[Клиент Rattle](../compat/postgres/src/main.rt) и [исходный Rebuild через DI](../compat/postgres/Replay.cs) '
        'читают общий журнал 42 → 93. Сравнение трёх таблиц включает версии и все значения VO; отдельно — '
        'отказ DI без проектора, отмена после 42, завершение и повтор. Совпадение на этом профиле не проверяет '
        'многотабличные проекции сервиса, бизнес-правила слияния или все вызовы из приложения.', '',
        'QG-403–406: [действия](../analyzers/actions.py) и [подмены Journal](../analyzers/test_actions.py) проверяют '
        'две ветки API. У отдельного [клиента PostgreSQL](../postgres/src/liveprogram.rt) проверяются '
        '[прямые зависимости и вызовы](../analyzers/composition.py), [подмены](../analyzers/test_composition.py) и '
        '[доставка](../postgres/src/live_composition.rt). Мутации исходников не входят в число компилируемых клиентов. '
        'В .NET нет четырёх отдельных диагностик Roslyn. [Эталон DI](../compat/postgres/Composition.cs) читает историю и '
        'проекцию после обмена EF → Rattle → EF. Отдельно проверяются три исходных xUnit InMemory по TRX.', '',
        f'QG-111/405/406: {len(registry)} нативных тестов [реестра](../eventbus/src/registry.rt) и '
        '[контрольные сценарии исходной шины](../compat/postgres/BusControls.cs) сверх трёх xUnit. '
        'Снимок при вызове, а не при первом poll. Отписка во время await не исключает оставшихся подписчиков '
        'из уже начатой доставки. В Rattle отмена durable передаётся как ошибка обработчика. '
        'Нет автоматического исполнения Future, отката предыдущих записей или проверки внешнего хоста.', '',
        f'QG-408: [отдельный хост](../bearer/src/livehost.rt), [анализатор](../analyzers/bearer.py) и '
        f'[подмены](../analyzers/test_bearer.py). На loopback [контроль](bearer.py) требует {len(bearer.CASES)} '
        f'вариантов Authorization × POST/GET, из них {len(bearer.INVALID)} невалидных. [Библиотека](../bearer/src/lib.rt) '
        'использует [libjose](../bearer/verify.c). Это выбранный профиль RS256, не порт готового JwtBearer из .NET или '
        'смена контрактов Journal. QG-614 не проверяет JWT.', '',
        f'QG-607: {len(outside)} клиентов [переноса инвариантов](invariants). QG-608: {len(duplicates)} клиентов '
        '[дублирования портов](interfaces). Оба анализатора работают с исходниками одного контекста, а не с графом типов.', '',
        f'QG-709: {len(retained)} тестов [контракта](../testing/src/soft_delete.rt), {len(retention_pg)} сценария '
        '[PostgreSQL](../postgres/src/live_soft_delete.rt). Физические изменения считает триггер. '
        'У обычного ReadStore удаление остаётся физическим.', '',
        f'QG-601: {len(trace)} разделов [технического контракта Journal](identity/BC-Journal/trace.json). '
        '[Проверка](../analyzers/trace.py) требует граф зависимостей, согласованные исходники и лог нативных тестов. '
        '[Подмены](../analyzers/test_trace.py) не считаются компилируемыми клиентами. '
        'Три записи через HTTP: 17 → 17 → 23 при версиях 42 → 50 → 93. Второе событие не меняет Amount. '
        'Стенд работает с памятью и не заменяет сверку с пятью канвасами реального сервиса.', '',
        '[SnapshotAfterN и StateOnly](../postgres/src/live_strategy.rt) добавляют проверки сверх исходного xUnit. '
        'В .NET на этой ревизии восстановление обеих стратегий не закончено. [Обмен с EF](../compat/postgres/Program.cs) '
        'проверяет исходные таблицы и новый явный контракт AggregateJson v1, а не несуществующий .NET-десериализатор агрегата. '
        'StateOnly не удовлетворяет требованию ES в QG-606.', '',
        '[CrossCutting](../crosscutting/src/tests.rt) проверяет именованные пробы, отменяемое ожидание, '
        'повторы и состояние цепи между вызовами. Вместо DI и TPL — типизированный транспорт и кооперативный '
        'таймаут. Локальный обмен по TCP дополняет исходный тест с подменным обработчиком. '
        'В CI [шесть исходных Fact вызываются напрямую](../compat/crosscutting/verify.py), не через VSTest. '
        '[VSTest: 5/6](https://github.com/Ekstrem/DigiTFactory.Rattle.Libraries/actions/runs/51669493082), '
        'таймаут при ожидании уведомления об отмене на строке 53. Повторить с `--vstest`.', '',
        f'QG-609/611: {len(http_controls)} сценариев [HTTPS](../http/src/live.rt) через [libcurl](../http/curl.c). '
        f'[Сервер](https_peer.py) сверяет {len(https_peer.REQUESTS) + len(https_peer.RECOVERED)} запросов, '
        'отказы сертификата, повторы до запроса и отсутствие повтора после неполного ответа, таймаута и отмены. '
        'С [исходной .NET-фабрикой](../compat/crosscutting/HttpControls.cs) сопоставляются GET 503 без повтора '
        'и POST 201 с бинарным телом. У .NET здесь loopback HTTP без TLS, не проверка равенства всех обработчиков.', '',
        '[Устойчивость](resilience/__init__.py): 22 компилируемых клиента QG-609–614. '
        '[20 контрольных компиляций Roslyn](../compat/analyzers/ResilienceControls.cs) проверяют исходные шесть анализаторов '
        'на BCL и синтаксических примерах EF, DI и регистрации health checks. Это не дополнительные xUnit. '
        'В Rattle проверяются конкретные порты платформы без эмуляции C#.', '',
        f'[Провайдер](providers/__init__.py): {len(registration)} клиентов, [инфраструктура](infrastructure/__init__.py): '
        f'{len(ports)}. [64 контрольные компиляции Roslyn](../compat/analyzers/ServicesControls.cs) проверяют 72 диагностики '
        'исходных QG-101–106/109, не исполнение шины или Autofac. В [Journal](identity/BC-Journal/src/Journal.DomainServices/provider.rt) '
        '[декоратор](../eventbus/src/provider.rt) синхронно наблюдает решение до постановки в очередь. '
        '[PostgreSQL](../postgres/src/live_flow.rt) различает пять решений, четыре сохранённых события и пропуск версии без решения.', '',
        f'[Декораторы](notifiers): {len(decorators)}, [адаптеры](adapters): {len(buses)}, [поля портов](field_ports): '
        f'{len(fields)}. В отличие от проверки имён в Roslyn, QG-103 требует явного делегирования распознанного метода, '
        'QG-104 — вызова на внедрённом порту без прямого сохранения. [Пять тестов](dispatch/tests.rt) проверяют '
        'синхронный путь в памяти с отдельным обработчиком записи, не поверх очереди.', '',
        f'[Граф вызовов](reachability): {len(paths)} функций DomainServices, пять прямых путей, семь предупреждений '
        'и две неопределённые ссылки. Для [Journal](../analyzers/test_reachability.py) дополнительно нужен путь '
        'от API до submit по рабочим модулям и зависимостям запроса Bazel. У QG-108 нет Roslyn ID. '
        'Недостижимость от указанных корней не доказывает отсутствие вызовов вне этого графа.', '',
        f'[Application](../analyzers/application.py): [обработчики](application) — {len(handlers)}, '
        f'[доменная логика](handler_logic) — {len(logic)}, [чтение](query_ports) — {len(readers)}. '
        '[90 контрольных компиляций Roslyn](../compat/analyzers/ApplicationControls.cs) проверяют 108 диагностик '
        'всех десяти анализаторов Application; это не xUnit и не проверка JWT или MediatR. '
        '[JournalProvider](identity/BC-Journal/src/Journal.DomainServices/JournalProvider.rt) освобождает блокировку до '
        'ожидания ответа. CI требует три пути: создание провайдера, обработка команды, делегирование в submit.', '',
        f'[Контракты](dto): {len(contracts)} примеров для [проверки DTO](../analyzers/dto.py), включая перестановку '
        'однотипных полей, и [источник actor](actors): ' + str(len(principals)) + ' примеров. '
        '[SeedWorks](../seedworks/src/request.rt) связывает запрос с единственным типом ответа, а роль проверяется '
        'при явном вызове обработчика. В Journal тестовый порт аутентификации не проверяет JWT. '
        '[Выборка](identity/BC-Journal/src/Journal.InternalContracts/RecordReadModel.rt) содержит amount и version, '
        'а Id служит ключом пути. Проверка не извлекает реальную схему БД.', '',
        f'[Подтверждение записи](completion/__init__.py): основные клиенты QG-110/111/612 — {len(delivery)}. '
        '[18 компиляций Roslyn](../compat/analyzers/CompletionControls.cs) подтверждают: исходный QG110 '
        'ищет вызов GetAggregateAsync по имени и не замечает потери completion. Для QG-111 в исходнике нет '
        'дескриптора Roslyn; диагностика Rattle дополняет регрессионные тесты, не увеличивая число исходных ID.', '',
        f'[Маркеры](markers/__init__.py): {len(types)} клиентов. [Изменяемость](mutability/__init__.py): {len(members)} клиентов. '
        '[24 компиляции Roslyn](../compat/analyzers/DomainTypeControls.cs) проверяют 48 диагностик шести правил. '
        'В Rattle вместо свойств CLR проверяются открытые поля, явные ячейки и публичные методы с `&mut self`. '
        'Индекс [объявлений и реализаций](../analyzers/domain_types.py) следует по явным модулям, а не по сходству имён.', '',
        f'[Фабрики моделей и видимость](factories/__init__.py): {len(models)} клиентов. '
        f'[Агрегаты, результаты и VO](aggregates/__init__.py): {len(results)} клиентов и [два теста](aggregates/tests.rt). '
        '[30 компиляций Roslyn](../compat/analyzers/FactoryControls.cs) проверяют 61 диагностику четырёх правил. '
        'В Rattle не считаются достаточными фабрика постороннего типа или префикс имени результата. '
        'Сигнатура не доказывает, что реализация фабрики сохранила состояние.', '',
        f'[Типизированные спецификации](validators/__init__.py): {len(rules)} клиентов. '
        '[44 компиляции Roslyn](../compat/analyzers/SpecificationControls.cs) проверяют 85 диагностик QG-016/018/024. '
        'В Rattle `failure` не может вернуть успех. Отдельные [роли отчёта и снимка](validators/extras.rt) не регистрируются в цепочке. '
        '[Анализатор](../analyzers/test_validators.py) находит повтор типа даже у разных экземпляров. '
        'QG025W — дополнительное предупреждение при сканировании контекста, а не новый дескриптор Roslyn.', '',
        f'[Модули домена](layout/__init__.py): {len(modules)} клиентов, девять допусков и шесть предупреждений. '
        '[Проверка](../analyzers/layout.py) сопоставляет первые сегменты явных модулей, а не подстроки путей. '
        '[Подмены](../analyzers/test_layout.py) не входят в число компилируемых клиентов.', '',
        '[Контракт Ledger](transitions/BC-Ledger/src/Ledger.Domain.Tests/transitions.json): три состояния, две операции. '
        '[Сверка](../analyzers/transitions.py) требует всех шести пар и совпадения стадий. '
        '[TransitionTrace](../testing/src/transitions.rt) применяет дельту только при успехе. '
        '[Контрпримеры](../analyzers/test_transitions.py) проверяют также подмену источника и причины. '
        'Ledger — два тестовых пакета, не полноценный сервис и не дополнительные сценарии .NET.', '',
        f'Отдельно [компиляционные проверки](contracts.py): число примеров клиента — {len(probes)}. '
        'В строках «компилятор» допуск означает компиляцию корректного API, отказ — ожидаемую причину '
        'в отмеченной строке. Это проверка конкретных ограничений типов, не перенос Roslyn один к одному. '
        'У плоского commit проверяется число аргументов, у типизированной цепочки — доступность метода на конкретной стадии.', '',
        f'[Статический анализ](../analyzers/README.md): число примеров — {len(clients)}. Все обязаны компилироваться Rattle. '
        'Допуск, отказ или предупреждение здесь проверяет анализатор по точным диагностикам и матрицам стадий. Отдельно у '
        f'{len(decisions.JOINT)} отрицательных клиентов компилятора требуются [диагностики до сборки](../analyzers/test_construction.py), '
        'в том числе точная причина отсутствующей стадии. Для QG-017 четыре цепочки с функциями проверяют порядок стадий; '
        'для QG-023 ещё четыре компилируемых цепочки с явными ролями или пропуском проверяют создание результата. '
        'Подмена каждого терминала возвратом готового результата в помощнике должна вызвать только QG-023.', '',
        '[Каталог диагностик](../analyzers/catalog.py): проверяются каноническая ссылка и её наличие в тексте '
        'для 57 исходных диагностик семи сборок, дополнительно для Api и Master. CI [читает дескрипторы из DLL]'
        '(../compat/analyzers/Program.cs) и [сравнивает](descriptors.py) также класс, ID, сборку и уровень. '
        'Каталог не означает, что все проверки реализованы. На число компилируемых клиентов не влияет.', '',
        '[Результаты и публикация](decisions/src/lib.rt): аналоги проверяют поведение, а не идентичность API CLR. '
        'Вместо наследования проверено, что закрытый AggregateResult нельзя реализовать как trait. Успех и предупреждение '
        'дают событие в соответствующей ветви DecisionRef, отказ — только причины. Вместо cast — принудительное '
        'извлечение Option. Для двух примеров reflection проверен косвенный выбор геттера по имени от типа и от экземпляра '
        'с последующей принудительной публикацией. Это не CLR reflection: простой поиск без публикации не диагностируется. '
        'Независимое событие копируется из настоящего DomainEvent, а не конструируется произвольно.', '',
        '[CodeShape](shape/__init__.py): 11 случаев QG-615 и 9 случаев QG-616. Сопоставляются '
        'форма типа и файла, а не семантика class/record в CLR. Вместо partial проверяется отдельный файл impl, '
        'вместо прямого ToList — collect в Vec. [Все 105 исходных случаев анализаторов](../compat/analyzers/verify.py) '
        'запускаются отдельно. Сверка TRX не считается переносом на Rattle. '
        'Ещё семь клиентов QG-602/603 не увеличивают число перенесённых xUnit.', '',
        '[Идентичность](identity/__init__.py): 7 проверок имени контроллера и 5 проверок маркера контекста. '
        'Вместо атрибутов MVC и assembly используются явный impl и проект. Проверки наличия маркера и описания '
        'не увеличивают число xUnit.', '',
        '[Проекты тестов](suites/__init__.py): четыре случая QG-706, семь исключённых потребителей и один '
        'владелец с двумя ошибками. У первых четырёх показан исход только QG-706; в CLI дополнительно '
        'ожидается QG-707. Ещё два примера с единственной проверкой проекций и [Journal](identity/BC-Journal/src) '
        'не увеличивают число xUnit. Проверяются отдельно вызовы контроллеров и HTTP через loopback '
        'с тестовыми субъектами и хранилищем в памяти.', '',
        '[Покрытие домена](../analyzers/coverage.py) сравнивает [проверки](../testing/src/coverage.rt) с исходником '
        'и результатами одного тестового пакета. [Контрпримеры](../analyzers/test_coverage.py). '
        '[Эталон .NET](../compat/analyzers/TestingControls.cs) отдельно проверяет Roslyn и исходную рефлексию: '
        'поиск подстрок принимает даже NotRecorded_NotPositive_Either. Это не дополнительные xUnit. '
        'Два нативных теста [контрольного пакета имён](naming/lib.rt) не входят в штатное число тестов.', '',
        '| Проект .NET | Случаев | Есть связь | Нет связи |', '|---|---:|---:|---:|',
    ]
    for project, total in sorted(projects.items()):
        lines.append(f'| {project} | {total} | {links[project]} | {total - links[project]} |')
    lines.extend(['', '## Quality Gates', '',
        '102 правила из таблиц, не диапазонов номеров. 58 правил имеют 59 диагностик Roslyn, '
        'включая QG210W. Прочерк в колонке Roslyn не исключает других проверок .NET. '
        'В таблице сохранены требования исходной платформы, а не указания применять C# или старые маршруты к Rattle. '
        'Для новых HTTP-контрактов учитывать ADR-008.', '',
        'Для каждой строки нужны область действия, исполняемая проверка и контроль её отказа. '
        '«Проверяется в Rattle» означает полный контроль в указанном профиле только при зелёном CI данной ревизии, '
        'не тождество платформ и не доказательство AnTT. Частичное покрытие не заменяет анализатора. '
        '«Открыто» означает, что соответствие ещё не подтверждено.', '',
        '| ID | Требование .NET | Roslyn | Rattle |', '|---|---|---|---|'])
    for number, (path, rule, severity) in sorted(gates.items()):
        codes = ' / '.join(f'[{code}]({UPSTREAM}/{source})' for code, source in diagnostics.get(number, []))
        status = 'Открыто'
        if number in partial:
            note, *names = partial[number]
            require(len(set(names)) >= 2 and note, f'Need controls: QG-{number}')
            if number in ('002', '003', '004', '005', '006', '007', '010', '011', '012', '013', '014', '015',
                          '016', '017', '020', '023', '024', '025',
                          '101', '102', '103', '104', '105', '106', '108', '109', '110', '111', '112',
                          '201', '202', '203', '204', '205', '206', '209', '210', '211', '212', '213',
                          '301', '302', '303', '304', '305', '306', '311', '410', '501', '602', '603',
                          '607', '608', '609', '610', '611', '612', '613', '614', '615', '616', '619', '706', '707'):
                kinds = {clients[name.removeprefix('analyze::')][1] for name in names if name.startswith('analyze::')}
                expected = {'допуск', 'предупреждение' if number in ('108', '110', '205', '206', '501', '608') else 'отказ'}
                if number == '108':
                    expected.add('не определено')
                if number == '210':
                    expected.add('предупреждение')
                if number in ('706', '707'):
                    expected.add('вне области')
                require(kinds == expected, f'Need analyzer controls {expected}: QG-{number}')
            status = 'Частично: ' + note + '. ' + ', '.join(link(name, number) for name in names)
        elif number in ('018', '021'):
            if number == '018':
                note = ('у типизированного отказа AggregateOperation только Exception или WithWarnings в обеих ролях. '
                        'Вне цепочки AST видит прямой Outcome::Success в domain_result, но не выводит смысл произвольного TResults. '
                        'Pass функционального правила означает выполнение условия. Проверяются порядок, пропуск state, '
                        'приоритет блокировок и все причины. Не доказывается истинность предиката')
                controls = [link('compile::typed_rules', number), link('joint::success_for_typed_failure', number),
                            link('compile::warning_validator', number), link('compile::success_for_rejection', number),
                            link('compile::pass_for_assertion_failure', number), link('analyze::result_review', number),
                            link('analyze::result_success', number)]
                tests = ['seedworks::typed_command_block_collects_other_command_errors_and_skips_assertions',
                         'seedworks::typed_state_failure_runs_all_assertions_and_suppresses_warnings',
                         'seedworks::command_warning_when_state_valid_should_be_publishable',
                         'seedworks::state_errors_dominate_warnings_without_short_circuit',
                         'seedworks::typed_only_and_explicit_skips_agree_with_function_predicates',
                         'seedworks::mixed_typed_and_function_rules_preserve_registration_order']
            else:
                note = ('одно логическое событие у Success и WithWarnings, ноль у Exception. В Rattle оба доступа '
                        'заимствуют одно сохранённое событие, в .NET getter создаёт объект заново. '
                        'Не гарантия однократной внешней доставки или запрет повторного вызова')
                controls = [link('compile::' + key, '112') for key in ('checked_publish', 'rejected_publish', 'manual_event')]
                tests = ['seedworks::empty_delta_does_not_determine_event_cardinality',
                         'seedworks::warnings_preserve_order_and_publish_first_reason',
                         'seedworks::all_validators_run_once_and_block_state',
                         'dispatch_clients::dispatch_saves_success_and_warning_once_and_skips_refusal',
                         'eventbus::provider_observes_new_stream_in_order_before_one_write',
                         'eventbus::provider_preserves_loaded_snapshot_and_warning_event',
                         'eventbus::provider_observes_rejection_without_writing_or_projecting']
            status = ('Проверяется в Rattle: ' + note + '. [Решение](../seedworks/src/operation.rt), '
                      '81 комбинация двух валидаторов и двух проверок состояния: [.NET](../compat/results/dotnet/Program.cs), '
                      '[три пути Rattle](../compat/results/src/main.rt), [таблица](../compat/results/verify.py), '
                      '[подмены](../compat/results/test_verify.py). ' + ', '.join(controls + [link(k) for k in tests]))
        elif number in ('307', '308'):
            if number == '307':
                note = 'Full ES → одна версия MV на ID, подключение проектора, пошаговое применение = чистый Rebuild, повтор и отказ'
                checks = ['postgres::durable_queue_rebuild_and_redelivery_match', 'testing::rebuild_when_different_should_report_mismatch',
                          'postgres::backlog_leaves_a_durable_tail', fold, failed, cancel,
                          'postgres::fold_online_history_matches_rebuild_and_repeat', column_replay]
            else:
                note = 'путь Entry.json → Serializer → project_from_entry для версионной MV, включая смешанный JSONB и отказ до открытия сессии'
                checks = [mixed, invalid, 'postgres::failed_projection_recovers_without_resending_command']
            status = ('Проверяется в Rattle: ' + note + '. [API](../postgres/src/rebuild.rt), '
                      '[привязка](../analyzers/rebuild.py), [подмены](../analyzers/test_rebuild.py), '
                      '[сверка с EF](../compat/postgres/Replay.cs), ' + ', '.join(link(k) for k in checks))
        elif number in ('001', '107', '502'):
            layer = {'001': 'Domain', '107': 'DomainServices', '502': 'InternalContracts'}[number]
            build = f'identity/BC-Journal/src/Journal.{layer}/BUILD.bazel'
            checks = (ROOT / 'analyzers/test_dependencies.py').read_text(encoding='utf-8')
            require((HERE / build).is_file() and (ROOT / 'analyzers/dependencies.py').is_file() and
                    'def check_journal(' in checks and 'def test_forbidden_edges_each_once_even_for_flattened_selects(' in checks
                    and all(command in workflow for command in ('query --output=streamed_jsonproto',
                            '-m analyzers.dependencies ', '-m analyzers.test_dependencies ')), 'Missing dependency controls')
            require('def test_contracts_cli_rejects_every_non_minimal_edge_with_exact_help(' in checks,
                    'Missing InternalContracts graph controls')
            note = ('core/std и SeedWorks' if number != '107' else
                    'свои Domain и InternalContracts, core/std, SeedWorks и EventBus. В .NET Runner исключает только Api, Application и Storage')
            status = (f'Частично: [прямые зависимости](../analyzers/dependencies.py) [Journal.{layer}]({build}): {note}. '
                      '[Подмены выгрузки](../analyzers/test_dependencies.py). Не проверяет транзитивный граф и происхождение модулей')
        elif number == '617':
            require((ROOT / 'analyzers/package.py').is_file() and (HERE / 'runtime.py').is_file() and
                    'def test_actual_runtime_is_clean_and_injection_blocks_the_entire_batch(' in
                    (HERE / 'test_package.py').read_text(encoding='utf-8') and all(cmd in workflow for cmd in
                    ('parity/test_package.py', 'parity/runtime.py', '-m analyzers.package ', 'check_library_package.py',
                     'working-directory: packaged')), 'Missing QG-617 controls')
            status = ('Частично: [ZIP девяти библиотек](runtime.py), [контроль путей](../analyzers/package.py), '
                      '[вставка анализатора](test_package.py) и сборка распакованного модуля в CI. Не публикация и не независимый релиз инструментов')
        elif number == '618':
            checks = (ROOT / 'analyzers/test_structure.py').read_text(encoding='utf-8')
            require((ROOT / 'analyzers/structure.py').is_file() and all(f'def test_{name}(' in checks for name in
                    ('each_required_layer_is_mandatory', 'foreign_layer_cannot_complete_context',
                     'links_cannot_supply_a_project_or_source')), 'Missing QG-618 controls')
            status = ('Частично: [структура](../analyzers/structure.py) и [отрицательные проверки](../analyzers/test_structure.py). '
                      'Восемь [пакетов Journal](identity/BC-Journal/src) собираются отдельно. Нет сверки всех исходников с целями Bazel')
        elif number == '604':
            require(all(cmd in workflow for cmd in ('../bazel build --output_groups=code $LIBRARIES',
                    'set -euo pipefail', 'python3 parity/native.py "$RUNNER_TEMP/native.log"', 'bash postgres/live.sh',
                    'parity/test_native.py', 'parity/test_live.py')) and 'exact=True' in
                    (HERE / 'native.py').read_text(encoding='utf-8'), 'Missing QG-604 controls')
            status = ('Проверяется в Rattle: [сборка и тесты](../.github/workflows/rattle.yml) девяти библиотек, Journal и Ledger. '
                      'Ровно по одному успешному результату на [штатный тест](native.py), [сценарий PostgreSQL](live.py), [сценарий HTTPS](https_peer.py) и [случай JWT](bearer.py). '
                      '[Подмены](test_native.py), [проверки live](test_live.py). Не зачёт VSTest .NET или внешних сервисов')
        elif number == '701':
            require((ROOT / 'analyzers/naming.py').is_file() and (HERE / 'naming/verify.py').is_file()
                    and 'def test_all_registered_sources_match_the_native_inventory(' in
                    (ROOT / 'analyzers/test_naming.py').read_text(encoding='utf-8') and '--testing' in
                    (ROOT / 'compat/analyzers/verify.py').read_text(encoding='utf-8'), 'Missing QG-701 controls')
            status = ('Проверяется в Rattle: [явные `#[test]`](../analyzers/naming.py), порог Roslyn — минимум два `_`, '
                      'иначе warning на имени. [Запуск допуска и нарушения](naming/verify.py), [границы](../analyzers/test_naming.py). '
                      'Без макросов, cfg_attr и сгенерированных файлов; смысл имени не выводится')
        lines.append(f'| [QG-{number}]({UPSTREAM}/{path}#qg-{number}) {severity} | {rule} | {codes or "—"} | {status} |')
    lines.extend(['', '## Сценарии .NET → Rattle'])
    for project in sorted(projects):
        header = 'Компилятор, статический анализ или каталог' if project == 'Analyzers.Tests' else 'Нативная проверка'
        lines.extend(['', f'### {project}', '', f'| Сценарий .NET | {header} |', '|---|---|'])
        for key, (owner, origin) in cases.items():
            if owner == project:
                target = 'Открыто'
                if key in mapped:
                    name = mapped[key]
                    if key == descriptors.CASE:
                        target = '[каталог: ссылки и тексты 57 + 2 диагностик](test_descriptors.py)'
                    elif project == 'Analyzers.Tests':
                        require(name.startswith(('compile::', 'analyze::', 'joint::')), f'Expected analyzer evidence: {key}')
                        match = re.search(r'QG(\d{3})', key)
                        gate = identity_gates.get(key) or testing_gates.get(key) or decision_gates.get(key) or (match[1] if match else {
                            'Validator_WhenWarnings_IsValidBusinessResult': '018',
                            'PureSpecification_WhenExceptionAndWithoutDependencies_HasNoDiagnostic': '024',
                            'InputAwareValidator_WhenConstructorUsesValueObject_HasNoDiagnostic': '024',
                        }.get(key))
                        target = link(name, gate)
                        mode, probe = name.split('::', 1)
                        kind = mechanisms[mode][probe][1]
                        positive = (key.endswith(('_IsAllowed', '_IsIgnored')) if key in identity_gates else
                                    key in ACCEPTED or key == 'NotifierPassThrough_IsNotAnAggregateOperationCreation' or any(token in key for token in (
                                        'HasNoDiagnostic', 'DoesNotSpeculateWarning', 'IsValidBusinessResult')))
                        expected_kind = 'допуск' if positive else 'отказ'
                        if key in testing_gates and key.startswith('ConsumerPairOrE2E_'):
                            expected_kind = 'вне области'
                        require(kind == expected_kind, key)
                    else:
                        if project == 'CrossCutting.Tests':
                            require(name.startswith('crosscutting::') and list(mapped.values()).count(name) == 1,
                                    f'Expected distinct CrossCutting test: {key}')
                        if project.endswith('Repository.Postgres.Tests'):
                            require(name in postgres, f'Expected PostgreSQL live evidence: {key}')
                            expected = 'live_read' if project.startswith('Read') else 'live_event'
                            require(f'/{expected}.rt#' in postgres[name], f'Wrong PostgreSQL suite: {key}')
                            require(list(mapped.values()).count(name) == 1, f'Shared PostgreSQL case: {key}')
                        target = link(name)
                lines.append(f'| [`{key}`]({UPSTREAM}/{origin}) | {target} |')
    # Check rendered evidence independently of the variables used to build each row.
    # A renamed or shadowed local must not replace a replay test with an unrelated bus test.
    rebuild_rows = [line for line in lines if line.startswith(('| [QG-307]', '| [QG-308]'))]
    replay_tests = {key for key, path in postgres.items() if '/live_rebuild.rt#' in path}
    require(len(rebuild_rows) == 2 and len(replay_tests) == 4 and
            all(sum(row.count(f'`{key}`') for row in rebuild_rows) == 1 for key in replay_tests)
            and all('`eventbus::' not in row for row in rebuild_rows), 'Unexpected rendered Rebuild evidence')
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path, nargs='?', default=ROOT.parent / 'DigiTFactory.Libraries')
    parser.add_argument('--write', action='store_true', help='Regenerate the reviewed Markdown snapshot')
    args = parser.parse_args()
    output = HERE / 'README.md'
    content = report(*inventory(args.source))
    import surface
    surface.check(args.source, write=args.write)
    if args.write:
        output.write_bytes(content.encode('utf-8'))
    require(output.read_text(encoding='utf-8') == content, 'Stale parity matrix; review and run --write')
    print('Inventory OK: 152 cases / 102 QGs / 59 diagnostic IDs. This is not a parity verdict.')
