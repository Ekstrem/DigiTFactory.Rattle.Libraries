"""Compile-only marker, specification purity and staged registration controls."""

from pathlib import Path


SRC = Path(__file__).parent
# Prefer nominal rules over closure approximations when a .NET case checks a type.
ORIGINS = {
    'SpecificationAnalyzerTests': {
        44: 'joint::success_for_typed_failure', 97: 'analyze::validator_primitive',
        114: 'analyze::validator_local_vo', 134: 'analyze::assertion_scalar',
    },
    'AggregateOperationAnalyzerTests': {
        269: 'analyze::validator_duplicate', 286: 'analyze::assertion_duplicate',
        321: 'analyze::validator_cross_stage',
    },
}
CASES = {
    'result_validator': ('extras', 'pub struct RevisionValidator;', ('016',), False),
    'result_assertion': ('extras', 'pub struct PresentAssertion;', ('016',), False),
    'entity_validator': ('extras', 'pub struct EntryValidator;', ('016',), False),
    'operation_validator': ('extras', 'pub struct AdjustValidator;', ('016',), False),
    'unary_missing_role': ('extras', 'pub struct PlainModelValidator;', ('016',), True),
    'result_missing_role': ('extras', 'pub struct BareResultValidator;', ('016',), True),
    'result_reversed_validator': ('extras', 'pub struct SwappedValidator;', ('016',), True),
    'result_reversed_assertion': ('extras', 'pub struct SwappedAssertion;', ('016',), True),
    'result_success': ('extras', 'fn domain_result(&self) -> Outcome { Outcome::Success }', ('018',), True),
    'result_review': ('extras', 'fn domain_result(&self) -> Outcome { Outcome::WithWarnings }', ('018',), False),
    'result_environment': ('extras', 'pub struct SettingsAssertion;', ('024',), True),
    'result_input': ('extras', 'pub struct InputValidator(', ('024',), False),
    'validator_split': ('lib', 'pub struct NamedValidator;', ('016',), False),
    'assertion_env_failure': ('lib', 'pub struct SubjectAssertion;', ('024',), True),
    'validator_missing': ('rules', 'pub struct MissingValidator;', ('016',), True),
    'assertion_enum_missing': ('rules', 'pub enum MissingAssertion {', ('016',), True),
    'validator_prefix': ('rules', 'pub struct ValidatorOptions;', ('016',), False),
    'assertion_prefix': ('rules', 'pub enum AssertionMode {', ('016',), False),
    'validator_foreign': ('rules', 'pub struct ForeignRule(', ('016', '024'), False),
    'validator_spec_only': ('rules', 'pub struct BaseValidator;', ('016',), True),
    'validator_wrong_stage': ('rules', 'pub struct ReversedValidator;', ('016',), True),
    'assertion_wrong_stage': ('rules', 'pub struct ReversedAssertion;', ('016',), True),
    'validator_marker': ('rules', 'pub struct PostValidator;', ('016',), False),
    'assertion_marker': ('rules', 'pub struct AmountAssertion;', ('016',), False),
    'validator_dual': ('rules', 'pub struct SameAccountValidator;', ('016', '024'), False),
    'validator_scalar': ('rules', 'pub struct CurrencyValidator(', ('024',), False),
    'validator_local_vo': ('rules', 'pub struct LimitValidator(', ('024',), False),
    'validator_public': ('rules', 'pub struct OpenValidator(', ('024',), True),
    'validator_ref': ('rules', 'pub struct BorrowedValidator<', ('024',), True),
    'validator_primitive': ('rules', 'pub struct PrimitiveValidator(', ('024',), True),
    'assertion_scalar': ('rules', 'pub struct CurrencyAssertion(', ('024',), True),
    'validator_dual_input': ('rules', 'pub struct SharedCurrency(', ('024',), True),
    'validator_base_input': ('rules', 'pub struct CurrencyRule {', ('024',), True),
    'validator_env_predicate': ('rules', 'pub struct EnvironmentValidator;', ('024',), True),
    'validator_duplicate': ('rules', '.validator(&PostValidator).without_state_assertions()', ('025',), True),
    'assertion_duplicate': ('rules', '.assertion(&AmountAssertion).finish()', ('025',), True),
    'validator_cross_stage': ('rules', 'pub fn both_stages(', ('025',), False),
}


def inventory():
    files = {f'{case[0]}.rt' for case in CASES.values()}
    if files != {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')}:
        raise ValueError('Unregistered or missing validator sources')
    sources = {f: (SRC / f).read_text(encoding='utf-8').splitlines() for f in files}
    if any(f'pub mod {module};' not in sources['lib.rt'] for module in ('rules', 'extras')):
        raise ValueError('Missing validator module')
    result = {}
    for key, (module, needle, gates, reject) in CASES.items():
        path = module + '.rt'
        line, = [i for i, s in enumerate(sources[path], 1) if s.lstrip().startswith(needle)]
        result[key] = (gates, 'отказ' if reject else 'допуск', f'validators/{path}#L{line}')
    if len({link for _, _, link in result.values()}) != len(result):
        raise ValueError('Duplicate validator client location')
    return result
