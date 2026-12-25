"""Compiled specification clients and independent parser-only controls."""

import json
import tempfile
import unittest
from pathlib import Path

from parity import validators
from . import domain, domain_types
from .syntax import Source
from .test_domain_types import DomainPackage, cli, scan


class Clients(DomainPackage):
    def test_exact_diagnostics_on_compiled_declarations_and_registrations(self):
        hits = self.check_package(validators, 37, 21, ['post', 'reversed', 'invalid_inputs', 'read_settings',
                                                       'repeat_validator', 'repeat_assertion', 'both_stages'])
        self.assertEqual([(file, d['line'], d['column'], d['id'], d['rule']) for file, d in hits], [
            ('extras.rt', 44, 12, 'QG016', 'PlainModelValidator'),
            ('extras.rt', 49, 12, 'QG016', 'BareResultValidator'),
            ('extras.rt', 56, 12, 'QG016', 'SwappedValidator'), ('extras.rt', 64, 12, 'QG016', 'SwappedAssertion'),
            ('extras.rt', 78, 42, 'QG018', 'domain_result'), ('extras.rt', 88, 12, 'QG024', 'SettingsAssertion'),
            ('lib.rt', 8, 12, 'QG024', 'SubjectAssertion'),
            ('rules.rt', 30, 12, 'QG016', 'MissingValidator'), ('rules.rt', 31, 10, 'QG016', 'MissingAssertion'),
            ('rules.rt', 43, 12, 'QG016', 'BaseValidator'), ('rules.rt', 52, 12, 'QG016', 'ReversedValidator'),
            ('rules.rt', 61, 12, 'QG016', 'ReversedAssertion'),
            ('rules.rt', 139, 12, 'QG024', 'OpenValidator'), ('rules.rt', 148, 12, 'QG024', 'BorrowedValidator'),
            ('rules.rt', 157, 12, 'QG024', 'PrimitiveValidator'), ('rules.rt', 166, 12, 'QG024', 'CurrencyAssertion'),
            ('rules.rt', 175, 12, 'QG024', 'SharedCurrency'), ('rules.rt', 185, 12, 'QG024', 'CurrencyRule'),
            ('rules.rt', 193, 12, 'QG024', 'EnvironmentValidator'),
            ('rules.rt', 247, 20, 'QG025', 'crate::rules::PostValidator'),
            ('rules.rt', 253, 20, 'QG025', 'crate::rules::AmountAssertion')])
        self.assertEqual([d['rule'] for _, d in hits if d['message'] == 'infrastructure std::env'],
                         ['SettingsAssertion', 'SubjectAssertion', 'EnvironmentValidator'])

    def test_matrices_name_types_not_instance_bindings(self):
        code, out, err = cli('--suite', 'domain', '--json', validators.SRC)
        self.assertEqual((code, err), (1, ''))
        ops = json.loads(out)[(validators.SRC / 'rules.rt').as_posix()]['operations']
        def names(s):
            return ['crate::rules::' + word for word in s.split()]
        self.assertEqual([(o['command'], o['state'], o['skipped']) for o in ops], [
            (['crate::NamedValidator', *names('PostValidator CurrencyValidator LimitValidator')],
             names('AmountAssertion'), []),
            (names('ReversedAssertion'), names('ReversedValidator'), []),
            (names('OpenValidator BorrowedValidator PrimitiveValidator SharedCurrency'),
             names('CurrencyAssertion SharedCurrency'), []),
            (names('EnvironmentValidator'), ['crate::SubjectAssertion'], []),
            (names('PostValidator PostValidator'), [], ['WithoutStateAssertions']),
            ([], names('AmountAssertion AmountAssertion'), ['WithoutCommandValidation']),
            (names('SameAccountValidator'), names('SameAccountValidator'), [])])


HEAD = '''use dtf_seedworks::*;
struct ChargeValidator(dtf_serialization::Scalar);
impl BusinessOperationValidator<V> for ChargeValidator {}
struct LimitAssertion;
impl BusinessOperationAssertion<V> for LimitAssertion {}
'''
ROOT = 'AggregateOperation::commit(old, next)'


def inspect(body):
    return domain.analyze((HEAD + 'fn post() { ' + body + ' }').encode())


class SpecificationTests(unittest.TestCase):
    def test_result_and_model_roles_follow_aliases_globs_and_supertraits(self):
        self.assertEqual(scan('''use sw::*; use dtf_seedworks as sw;
            use sw::{ResultValidator as Check, OperationValidator as Operation};
            trait First: Check<C,V,R> {} trait Second where Self: First {}
            struct LimitValidator; type Limit = LimitValidator; impl Second for Limit {}
            enum LimitAssertion { One } impl ResultAssertion<C,V,R> for LimitAssertion {}
            trait EntityCheck: EntityValidator<C,V> {}
            struct PriceValidator; impl EntityCheck for PriceValidator {}
            struct PostValidator; impl Operation<C,V> for PostValidator {}
            struct AuditValidator; impl ::dtf_seedworks::ResultValidator<C,V,R> for AuditValidator {}'''), [])

    def test_bases_and_opposite_roles_do_not_grant_suffixes(self):
        for marker, allowed in [('ResultSpecification<C,V,R>', ''), ('ModelValidator<C,V>', ''),
                                ('ResultValidator<C,V,R>', 'Validator'), ('ResultAssertion<C,V,R>', 'Assertion'),
                                ('EntityValidator<C,V>', 'Validator'), ('OperationValidator<C,V>', 'Validator'),
                                ('BusinessOperationValidator<V>', 'Validator'),
                                ('BusinessOperationAssertion<V>', 'Assertion')]:
            with self.subTest(marker=marker):
                names = ['CheckValidator', 'CheckAssertion']
                code = 'use dtf_seedworks::*; ' + ''.join(f'struct {n}; impl {marker} for {n} {{}}' for n in names)
                self.assertEqual(scan(code), [('QG016', n) for n in names if not allowed or not n.endswith(allowed)])

    def test_shadowed_and_indirect_markers_do_not_grant_validation_roles(self):
        body = '''struct PriceValidator; impl EntityValidator<C,V> for PriceValidator {}
                  struct PriceAssertion; impl ResultAssertion<C,V,R> for PriceAssertion {}'''
        for prefix in ('use other as dtf_seedworks; use dtf_seedworks::*;',
                       'mod dtf_seedworks {} use dtf_seedworks::*;', 'use crate::dtf_seedworks::*;',
                       'use dtf_seedworks::*; use other::{EntityValidator, ResultAssertion};',
                       'use dtf_seedworks::*; trait EntityValidator {} trait ResultAssertion {}'):
            with self.subTest(prefix=prefix):
                self.assertEqual(scan(prefix + body), [('QG016', 'PriceValidator'), ('QG016', 'PriceAssertion')])
        self.assertEqual(scan('''use dtf_seedworks::*;
            struct RefValidator; impl OperationValidator<C,V> for &RefValidator {}
            struct ShadowValidator; impl<ShadowValidator> ResultValidator<C,V,R> for ShadowValidator {}
            trait Wrapped<T: ResultAssertion<C,V,R>> {}
            struct WrongAssertion; impl Wrapped<T> for WrongAssertion {}'''),
            [('QG016', 'RefValidator'), ('QG016', 'ShadowValidator'), ('QG016', 'WrongAssertion')])

    def test_standalone_checks_do_not_register_or_warn_in_the_business_pipeline(self):
        files = {'lib.rt': '''mod checks; use checks::{GuardValidator as Guard, AuditAssertion};
            use dtf_seedworks::AggregateOperation;
            fn post(rule: &checks::PostValidator) {
                let alias = Guard;
                AggregateOperation::commit(old,next).validator(&alias).validator(rule)
                    .validator(&checks::EntityCheck).assertion(&AuditAssertion).finish()
            }''', 'checks.rt': '''use dtf_seedworks::*;
            trait Role: ResultValidator<C,V,R> {}
            pub struct GuardValidator; impl Role for GuardValidator {}
            pub struct PostValidator; impl OperationValidator<C,V> for PostValidator {}
            pub struct EntityCheck; impl EntityValidator<C,V> for EntityCheck {}
            pub struct AuditAssertion; impl ResultAssertion<C,V,R> for AuditAssertion {}
            struct UnusedValidator; impl EntityValidator<C,V> for UnusedValidator {}
            struct LegacyValidator; impl BusinessOperationValidator<V> for LegacyValidator {}'''}
        sources = {Path(file): Source(code.encode()) for file, code in files.items()}
        types = domain_types.scan(sources)
        report = {file.as_posix(): domain.inspect_source(src, types=types[file]) for file, src in sources.items()}
        domain.unregistered(types, report)
        entry = report['lib.rt']
        self.assertFalse(entry['gaps'] or types[Path('lib.rt')].registrations)
        self.assertEqual([(d['id'], d['stage'], d['rule']) for d in entry['diagnostics']], [
            ('QG016', 'command', 'crate::checks::GuardValidator'), ('QG016', 'command', 'crate::checks::PostValidator'),
            ('QG016', 'command', 'crate::checks::EntityCheck'), ('QG016', 'state', 'crate::checks::AuditAssertion')])
        self.assertEqual([(d['id'], d['rule']) for d in report['checks.rt']['diagnostics']],
                         [('QG025W', 'LegacyValidator')])

    def test_mixed_roles_register_only_the_explicit_business_stage(self):
        code = '''use dtf_seedworks::*;
            struct DualValidator; impl ResultValidator<C,V,R> for DualValidator {}
            impl BusinessOperationAssertion<V> for DualValidator {}
            struct DualAssertion; impl ResultAssertion<C,V,R> for DualAssertion {}
            impl BusinessOperationValidator<V> for DualAssertion {}
            fn post() { AggregateOperation::commit(old,next)
                .validator(&DualAssertion).assertion(&DualValidator).finish() }'''
        self.assertEqual(scan(code), [])
        report = domain.analyze(code.replace('&DualAssertion).assertion(&DualValidator',
                                            '&DualValidator).assertion(&DualAssertion').encode())
        self.assertFalse(report['gaps'])
        self.assertEqual([(d['id'], d['stage']) for d in report['diagnostics']],
                         [('QG016', 'command'), ('QG016', 'state')])

    def test_renamed_seedworks_import_cannot_hide_a_wrong_registration(self):
        for imports in ('use sw::*;', 'use sw::AggregateOperation;'):
            code = 'use dtf_seedworks as sw;' + imports + '''
                struct Gate; impl sw::ResultValidator<C,V,R> for Gate {}
                pub fn post() -> sw::AggregateResult<V> {
                    AggregateOperation::commit(old,next).validator(&Gate).without_state_assertions()
                }'''
            with self.subTest(imports=imports):
                self.assertEqual(scan(code), [('QG016', 'crate::Gate')])
                self.assertEqual(scan(code.replace('dtf_seedworks', 'foreign')), [])
                legacy = code.replace('sw::ResultValidator<C,V,R>', 'sw::BusinessOperationValidator<V>')
                self.assertEqual(scan(legacy), [])
        body = 'struct Gate; impl ::dtf_seedworks::ResultValidator<C,V,R> for Gate {} '
        call = 'AggregateOperation::commit(old,next).validator(&Gate).without_state_assertions()'
        self.assertEqual(scan(body + 'fn post(){use dtf_seedworks::*;' + call + '}'), [('QG016', 'crate::Gate')])
        for shadow in ('use other as dtf_seedworks; use dtf_seedworks::*;',
                       'use crate::dtf_seedworks::AggregateOperation;'):
            self.assertEqual(domain.analyze((body + shadow + 'fn post(){' + call + '}').encode())['operations'], [])

    def test_explicit_success_is_invalid_in_domain_result_and_does_not_authorize_a_commit(self):
        code = '''use dtf_seedworks::*;
            struct GuardValidator;
            impl ResultSpecification<C,V,Outcome> for GuardValidator {
                fn is_satisfied_by(&self, data: &OperationData<'_,C,V>) -> bool { false }
                fn reason(&self) -> Option<&str> { None }
                fn domain_result(&self) -> Outcome { Outcome::Success }
            }
            impl ResultValidator<C,V,Outcome> for GuardValidator {}
            impl BusinessOperationSpecification<V> for Old { fn failure(&self) -> F { Outcome::Success } }
            pub fn post() -> AggregateResult<V> { ValidationReport::evaluate(&data, &rules) }'''
        report = domain.inspect_source(Source(code.encode()), domain_project=True)
        self.assertFalse(report['operations'] or report['gaps'])
        self.assertEqual([(d['id'], d['rule']) for d in report['diagnostics']], [
            ('QG018', 'domain_result'), ('QG018', 'failure'),
            ('QG017', 'AggregateOperation'), ('QG023', 'AggregateResult')])

    def test_domain_result_requires_a_returned_seedworks_outcome_success(self):
        for expr in ('O::Success', 'if flag { return Passed; } O::Exception',
                     'match value { true => dtf_seedworks::Outcome::Success, _ => O::Exception }'):
            with self.subTest(expr=expr):
                self.assertEqual(scan('use dtf_seedworks as sw; use sw::ResultSpecification as Spec; '
                                      'use sw::Outcome as O; use sw::Outcome::Success as Passed; '
                                      'impl Spec<C,V,O> for X { fn domain_result(&self) -> O {' + expr + '} }'),
                                 [('QG018', 'domain_result')])
        self.assertEqual(scan('''mod dtf_seedworks {} use ::dtf_seedworks as sw;
            impl sw::ResultSpecification<C,V,sw::Outcome> for X {
                fn domain_result(&self) -> sw::Outcome { ::dtf_seedworks::Outcome::Success }
            }'''), [('QG018', 'domain_result')])
        self.assertEqual(scan('''use dtf_seedworks::*;
            enum Result { Success }
            impl ResultSpecification<C,V,i32> for A { fn domain_result(&self) -> i32 { 0 } }
            impl ResultSpecification<C,V,Result> for B { fn domain_result(&self) -> Result { Result::Success } }
            impl ResultSpecification<C,V,Check> for D { fn domain_result(&self) -> Check { Check::Pass } }
            impl ResultSpecification<C,V,other::Outcome> for E { fn domain_result(&self) -> other::Outcome {
                let f = || { return dtf_seedworks::Outcome::Success; }; use other::Outcome; Outcome::Success
            } }
            impl foreign::ResultSpecification<C,V,Outcome> for F {
                fn domain_result(&self) -> Outcome { Outcome::Success }
            }
            impl ResultSpecification<C,V,T> for G { fn domain_result(&self) -> T {
                use dtf_seedworks::Outcome::Success as ok; let (ok, _) = pair; ok
            } }'''), [])

    def test_result_and_operation_validators_accept_only_private_owned_inputs(self):
        for marker in ('ResultValidator<C,V,R>', 'OperationValidator<C,V>'):
            prefix = ('use dtf_seedworks::*; use dtf_serialization::Scalar as Input; '
                      'trait Port: ' + marker + ' {} impl Port for LimitValidator {} ')
            with self.subTest(marker=marker):
                self.assertEqual(scan(prefix + 'struct LimitValidator(Input); impl LimitValidator { '
                                      'fn from(x: Input) -> Self { Self(x) } }'), [])
                for fields in ('(pub Input);', '(pub(crate) Input);', '(&Input);', '(i32);', '(other::Scalar);'):
                    self.assertEqual(scan(prefix + 'struct LimitValidator' + fields), [('QG024', 'LimitValidator')])
                self.assertEqual(scan(prefix + 'struct LimitValidator; impl LimitValidator { '
                                      'fn from(x: &Input) -> Self { Self } }'), [('QG024', 'LimitValidator')])
                self.assertEqual(scan(prefix + 'struct LimitValidator(Input); '
                                      'impl ResultAssertion<C,V,R> for LimitValidator {}'),
                                 [('QG024', 'LimitValidator')])
        self.assertEqual(scan('''use dtf_seedworks::*; use dtf_serialization::Scalar as Input;
            struct Bare(Input); impl ResultSpecification<C,V,R> for Bare {}
            struct AuditAssertion(Input); impl ResultAssertion<C,V,R> for AuditAssertion {}
            struct Both(Input); impl ResultValidator<C,V,R> for Both {} impl BusinessOperationAssertion<V> for Both {}
            struct EntityCheck(i32); impl EntityValidator<C,V> for EntityCheck {}
            struct Base(i32); impl ModelValidator<C,V> for Base {}'''),
            [('QG024', 'Bare'), ('QG024', 'AuditAssertion'), ('QG024', 'Both')])

    def test_purity_includes_result_methods_and_the_operation_model_port_but_not_entity_only(self):
        report = domain.analyze(b'''use dtf_seedworks as sw; use sw::*; use std::env::var as read;
            struct Check; impl ResultSpecification<C,V,R> for Check {
                fn reason(&self) -> Option<&str> { read("a"); None }
                fn domain_result(&self) -> R { std::time::Instant::now(); r }
            }
            struct WriteValidator;
            impl ModelValidator<C,V> for WriteValidator { fn validate_model(&self, m: &M) -> bool { read("b"); true } }
            impl OperationValidator<C,V> for WriteValidator { fn name(&self) -> &str { std::fs::read(path); "write" } }
            struct RowValidator; impl EntityValidator<C,V> for RowValidator {}
            impl ModelValidator<C,V> for RowValidator { fn validate_model(&self, m: &M) -> bool { read("c"); true } }
            trait Extra: ResultAssertion<C,V,R> { fn inspect(&self); }
            struct Review; impl Extra for Review { fn inspect(&self) { read("d"); } }
        ''')
        self.assertEqual([(d['id'], d['rule'], d['message']) for d in report['diagnostics']], [
            ('QG024', 'Check', 'infrastructure std::env; infrastructure std::time::Instant'),
            ('QG024', 'WriteValidator', 'infrastructure std::env; infrastructure std::fs'),
            ('QG024', 'Review', 'infrastructure std::env')])

    def test_qualified_markers_reference_impls_foreign_traits_and_transitive_aliases(self):
        self.assertEqual(scan('''use dtf_seedworks::BusinessOperationValidator as Port;
            trait Check: Port<V> {} trait CheckAssertion {}
            struct GoodValidator; impl Check for GoodValidator {}
            struct ForeignValidator; impl other::BusinessOperationValidator for ForeignValidator {}
            struct RefValidator; impl Port<V> for &RefValidator {}
            enum OrderAssertion { A } impl dtf_seedworks::BusinessOperationAssertion<V> for OrderAssertion {}
            struct NamesValidator; impl<T> Port<V> for T {}
            struct AlsoAssertion; impl CheckAssertion for AlsoAssertion {}'''), [
                ('QG016', 'ForeignValidator'), ('QG016', 'RefValidator'),
                ('QG016', 'NamesValidator'), ('QG016', 'AlsoAssertion')])

    def test_returned_success_in_any_branch_but_not_helpers_shadowing_or_foreign_ports(self):
        for expr in ('if c { F::Exception(s) } else { Outcome::Success }',
                     'match c { true => Check::Pass, _ => F::WithWarnings(s) }',
                     'if c { return OkResult; } F::Exception(s)', 'use dtf_seedworks::Check::Pass; Pass'):
            with self.subTest(expr=expr):
                self.assertEqual(scan('use dtf_seedworks::*; use dtf_seedworks::Outcome::Success as OkResult; '
                                      'impl BusinessOperationSpecification<T> for X { fn failure(&self) -> F {'
                                      + expr + '} }'), [('QG018', 'failure')])
        self.assertEqual(scan('''use dtf_seedworks::*;
            impl other::BusinessOperationSpecification for X { fn failure(&self) -> F { Outcome::Success } }
            impl BusinessOperationSpecification<T> for Y { fn failure(&self) -> F {
                let f = || { return Outcome::Success; }; use other::Outcome; Outcome::Success
            } }'''), [])

    def test_command_factories_need_owned_vo_even_with_no_fields(self):
        for ty in ('&Input', 'i32', 'std::cell::Cell<Input>', 'other::Scalar', 'Option<Input>'):
            self.assertEqual(scan(HEAD + 'use dtf_serialization::Scalar as Input; impl ChargeValidator { '
                                  f'fn from(x: {ty}) -> Self {{ todo!() }} }}'), [('QG024', 'ChargeValidator')])
        self.assertEqual(scan(HEAD + '''type Input = dtf_serialization::Scalar;
            impl ChargeValidator { fn from(x: Input) -> Self { Self(x) } }
            impl LimitAssertion { fn from(x: Input) -> Self { Self } }'''), [('QG024', 'LimitAssertion')])

    def test_purity_on_unused_type_combines_sorted_distinct_reasons_including_signatures(self):
        code = b'''use dtf_seedworks::*; use std::env::var as read;
            struct Review { pub(crate) data: dtf_serialization::Scalar }
            impl BusinessOperationValidator<V> for Review {}
            impl Review { pub fn reset(&mut self, f: std::fs::File) { read("a"); } }
            impl BusinessOperationSpecification<V> for Review {
                fn failure(&self) -> F { read("b"); read("c"); F::Exception(s) }
                fn is_satisfied_by(&self) -> bool { std::time::Instant::now(); true }
            }'''
        issue, = domain.analyze(code)['diagnostics']
        self.assertEqual((issue['id'], issue['line'], issue['rule']), ('QG024', 2, 'Review'))
        self.assertEqual(issue['message'], 'exposed input data; infrastructure std::env; infrastructure std::fs; '
                         'infrastructure std::time::Instant; public &mut self method: reset')

    def test_tuple_named_and_enum_inputs_and_unverified_ownership(self):
        for fields in ('(pub(crate) dtf_serialization::Scalar);', '{ x: other::Input }', '(u8);', '(&Input);'):
            self.assertEqual(scan('struct X ' + fields + ' impl dtf_seedworks::BusinessOperationValidator<T> for X {}'),
                             [('QG024', 'X')])
        self.assertEqual(scan('''use dtf_seedworks::*;
            enum Kind { One, Two } impl BusinessOperationAssertion<T> for Kind {}
            struct Local { x: dtf_serialization::Scalar } impl BusinessOperationValidator<T> for Local {}
            impl BusinessOperationAssertion<T> for Local {}'''), [('QG024', 'Kind'), ('QG024', 'Local')])

    def test_immutable_aliases_different_instances_and_function_interleaving(self):
        code = HEAD + '''type Input = ChargeValidator; fn check() {}
            fn post(rule: &Input) { use crate::ChargeValidator as Ch;
                let x = Ch(a); let y = &x;
                AggregateOperation::commit(old, next).validator(rule).validate_command(&check)
                  .validator(y).validator(&ChargeValidator(b)).assertion(&LimitAssertion).finish() }'''
        report = domain.analyze(code.encode())
        self.assertFalse(report['gaps'])
        issue, = report['diagnostics']
        self.assertEqual((issue['id'], issue['line'], issue['column'], issue['stage']), ('QG025', 10, 30, 'command'))
        self.assertIn('[crate::ChargeValidator, check, crate::ChargeValidator, crate::ChargeValidator]', issue['message'])

    def test_unrelated_types_from_sibling_modules_do_not_collide(self):
        code = HEAD + ''.join('mod ' + m + ''' { pub struct Policy { x: dtf_serialization::Scalar }
                impl dtf_seedworks::BusinessOperationValidator<T> for Policy {} }''' for m in ['left', 'right'])
        report = domain.analyze((code + 'fn post() { let l = left::Policy { x }; ' + ROOT +
                                 '.validator(&l).validator(&right::Policy { x }).without_state_assertions() }').encode())
        self.assertFalse(report['gaps'] or report['diagnostics'])
        self.assertEqual(report['operations'][0]['command'], ['crate::left::Policy', 'crate::right::Policy'])

    def test_prohibit_guessing_types_behind_factories_bindings_or_shadowed_names(self):
        for setup, arg in [('', 'ChargeValidator::new(x)'), ('let mut x = ChargeValidator(a);', 'x'),
                           ('let (x, y) = pair;', 'x'), ('let ChargeValidator = factory;', 'ChargeValidator(a)'),
                           ('use other::ChargeValidator;', 'ChargeValidator(a)'), ('', 'unknown'),
                           ('struct ChargeValidator;', 'ChargeValidator')]:
            with self.subTest(setup=setup, arg=arg):
                result = inspect(setup + ROOT + f'.validator(&{arg}).without_state_assertions()')
                self.assertEqual(len(result['gaps']), 1)
                self.assertEqual(result['operations'][0]['command'], ['?'])
        self.assertFalse(inspect('other.validator(&LimitAssertion);')['diagnostics'])

    def test_invalid_stages_keep_the_matrix_and_duplicate_after_skip(self):
        result = inspect(ROOT + '.without_command_validation().validator(&ChargeValidator(a))'
                         '.validator(&ChargeValidator(b)).without_state_assertions()')
        self.assertEqual([d['id'] for d in result['diagnostics']], ['QG017', 'QG025'])
        self.assertEqual(result['operations'][0]['skipped'], ['WithoutCommandValidation', 'WithoutStateAssertions'])
        result = inspect(ROOT + '.validator(&LimitAssertion).assertion(&ChargeValidator(a)).finish()')
        self.assertEqual([(d['id'], d['stage']) for d in result['diagnostics']], [('QG016', 'command'), ('QG016', 'state')])

    def test_only_complete_project_scan_warns_about_a_forgotten_marker(self):
        src = validators.SRC.parent / 'identity/BC-Journal/src/Journal.Domain'
        with tempfile.TemporaryDirectory() as work:
            root = Path(work) / 'src/Journal.Domain'
            root.mkdir(parents=True)
            for f in src.glob('*.rt'):
                (root / f.name).write_bytes(f.read_bytes())
            file = root / 'IJournal.rt'
            original = file.read_text(encoding='utf-8')
            def project(*flags):
                code, out, err = cli('--json', *flags, root)
                return code, [d for r in json.loads(out).values() for d in r['diagnostics']]
            self.assertEqual(project('--require-context'), (0, []))
            file.write_text(original.replace('.validator(&Advance)', '.without_command_validation()'), encoding='utf-8')
            self.assertEqual(project('--suite', 'domain'), (0, []))
            code, (issue,) = project('--require-context')
            self.assertEqual((code, issue['id'], issue['severity'], issue['rule']), (0, 'QG025W', 'warning', 'AdvanceValidator'))
            self.assertTrue(issue['help_uri'].endswith('/01-domain.md#qg-025'))
            code, issues = project('--require-context', '--project', 'Other.Domain')
            self.assertEqual((code, [d['id'] for d in issues]), (1, ['QG619']))
            file.write_text(original.replace('&Advance)', '&unknown)'), encoding='utf-8')
            self.assertEqual(project('--require-context'), (2, []))


if __name__ == '__main__':
    unittest.main()
