"""Check real clients and independent parse-only edge cases."""

import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr

from parity.decisions import CLIENT, JOINT, NEGATIVE, TERMINALS, inventory
from .__main__ import main
from .domain import analyze, inspect_source
from .syntax import Source


def cli(path, suite):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(['--json', '--suite', suite, str(path)])
    if code != 1 or err.getvalue():
        raise AssertionError((path, code, err.getvalue(), out.getvalue()))
    result, = json.loads(out.getvalue()).values()
    if result['gaps']:
        raise AssertionError(result)
    for d in result['diagnostics']:
        section = '02-domainservices' if d['id'].startswith('QG1') else '01-domain'
        if d['severity'] != 'error' or not d['help'].endswith('/' + section + '.md#qg-' + d['id'][2:]):
            raise AssertionError(d)
    return result


def hits(result):
    return [(d['id'], d['line'], d['column'], d['operation']) for d in result['diagnostics']]


class Clients(unittest.TestCase):
    def test_domain_clients_exact_locations_including_helper_and_notifier_scope(self):
        self.assertEqual(len(inventory()), 24)
        report = cli(CLIENT, 'domain')
        self.assertEqual(hits(report), [
            ('QG025', 31, 54, 'chained_duplicate'), ('QG023', 78, 5, 'finish_helper'),
            ('QG017', 84, 9, 'Hidden::handle'), ('QG023', 84, 9, 'Hidden::handle'),
            ('QG017', 91, 9, 'Existing::handle'), ('QG023', 91, 9, 'Existing::handle'),
            ('QG017', 109, 9, 'Lookalike::handle'), ('QG023', 109, 9, 'Lookalike::handle'),
            ('QG023', 116, 9, 'ResultHelper::from_existing'), ('QG007', 156, 8, 'force_durable')])
        self.assertIn('helper', report['diagnostics'][2]['message'])
        self.assertIn('Commit', report['diagnostics'][4]['message'])
        self.assertIn('from_existing', report['diagnostics'][-2]['message'])
        self.assertIn('must return dtf_seedworks::AggregateResult', report['diagnostics'][-1]['message'])
        self.assertEqual([(r['operation'], r['command'], r['state'], r['skipped'])
                          for r in report['operations'][:5]], [
            ('staged_both', ['command'], ['state'], []),
            ('staged_command', ['command'], [], ['WithoutStateAssertions']),
            ('staged_state', [], ['state'], ['WithoutCommandValidation']),
            ('staged_skip', [], [], ['WithoutCommandValidation', 'WithoutStateAssertions', 'WithoutValidation']),
            ('chained_duplicate', ['command', 'command'], [], ['WithoutStateAssertions'])])
        self.assertNotIn('Notifier::handle', [r['operation'] for r in report['operations']])

    def test_typed_result_creation_accepts_only_genuine_terminals(self):
        text = (NEGATIVE / 'accepted.rt').read_text(encoding='utf-8')
        report = analyze(text.encode())
        self.assertEqual((report['gaps'], report['diagnostics']), ([], []))
        validator, assertion = ['crate::NewerValidator'], ['crate::NamedAssertion']
        self.assertEqual([(r['operation'], r['command'], r['state'], r['skipped'])
                          for r in report['operations'] if r['operation'] in TERMINALS], [
            ('typed_rules', validator, assertion, []),
            ('result_state', [], assertion, ['WithoutCommandValidation']),
            ('result_command', validator, [], ['WithoutStateAssertions']),
            ('result_skip', [], [], ['WithoutCommandValidation', 'WithoutStateAssertions', 'WithoutValidation'])])
        # A helper forwarding a ready result must trigger QG023 even outside aggregate scope.
        for name in TERMINALS:
            start = text.index('pub fn ' + name + '(')
            end = text.index('\n}', start) + 2
            other = f'pub fn {name}(ready: AggregateResult<Scalar>) -> AggregateResult<Scalar> {{ ready }}'
            bad = analyze((text[:start] + other + text[end:]).encode())
            self.assertFalse(bad['gaps'])
            self.assertEqual([(d['id'], d['operation']) for d in bad['diagnostics']], [('QG023', name)])

    def test_services_clients_exact_locations_and_durable_bypass(self):
        report = cli(CLIENT, 'services')
        self.assertEqual(hits(report), [
            ('QG103', 60, 16, 'missing_port::Notifier'), ('QG103', 71, 16, 'missing_aggregate::Notifier'),
            ('QG112', 133, 25, 'force_event'), ('QG112', 138, 25, 'force_local'),
            ('QG112', 143, 25, 'force_optional'), ('QG112', 148, 25, 'indirect_type'),
            ('QG112', 153, 25, 'indirect_instance'), ('QG112', 158, 33, 'force_durable')])
        self.assertEqual(report['diagnostics'][-1]['rule'], 'publish_durable')

    def test_analyzer_output_on_independently_rejected_compiler_clients(self):
        for name, gates in JOINT.items():
            with self.subTest(name=name):
                path = NEGATIVE / (name + '.rt')
                marked, = [i for i, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1)
                           if line.endswith('// reject')]
                report = cli(path, 'domain')
                self.assertEqual([(d['id'], d['line']) for d in report['diagnostics']],
                                 [('QG' + gate, marked) for gate in gates])
                reasons = {'state_before_command': 'missing command stage before validate_state',
                           'no_command_before_skip': 'missing command stage before without_state_assertions',
                           'finish_before_state': 'missing state stage before finish',
                           'discard_command': 'WithoutValidation cannot discard registered stages'}
                if name in reasons:
                    self.assertEqual(report['diagnostics'][0]['message'], reasons[name])
                if name == 'duplicate_and_discard':
                    self.assertIn('CommandSpecs = [deny, deny]', report['diagnostics'][1]['message'])
                    self.assertIn('Skipped = [WithoutValidation]', report['diagnostics'][1]['message'])
                    self.assertEqual(report['diagnostics'][1]['column'], 84)
                if name == 'custom_result':
                    self.assertIn('CustomAggregateResult', report['diagnostics'][0]['message'])
                if name.startswith('legacy_') or name.endswith('_constructor'):
                    self.assertIn('direct AggregateResult', report['diagnostics'][-1]['message'])


HEADER = '''use dtf_seedworks::{AggregateResult as R, AggregateOperation as Op, Rules, commit};
fn rule() {}
'''


def scan(body):
    return analyze((HEADER + body).encode('utf-8'))


class Construction(unittest.TestCase):
    def test_legacy_is_not_a_terminal_or_a_specification_severity_error(self):
        code = HEADER + '''use dtf_seedworks::legacy::{self as old, validate_command as run};
            impl OrderAggregate for A {
                fn save(&self) -> R<V> { let r = run(a,b,rules); r.unwrap() }
            }
            pub fn post(op:&dyn old::NamedOperation<C,V>) -> R<V> { op.handle(a,b,c) }
            fn helper() -> R<V> { run(a,b,&[]).expect("rules") }
            pub fn wrapped() -> Result<R<V>, E> { run(a,b,rules) }
            fn private() -> Result<R<V>, E> { let f = run; f(a,b,rules) }
            pub fn deferred() { let f = || run(a,b,rules); }
            pub fn hidden() -> R<V> {
                let _ = old::ModelOperation::new(None).handle(a,b,c);
                Op::commit(a,b).validate_command(&rule).without_state_assertions()
            }'''
        report = inspect_source(Source(code.encode()), domain_project=True)
        self.assertEqual(report['gaps'], [])
        self.assertEqual([(r['operation'], r['command']) for r in report['operations']], [('hidden', ['rule'])])
        self.assertEqual([(d['operation'], d['id']) for d in report['diagnostics']], [
            ('A::save', 'QG017'), ('A::save', 'QG023'), ('post', 'QG017'), ('post', 'QG023'),
            ('helper', 'QG023'), ('wrapped', 'QG007'), ('wrapped', 'QG023'), ('private', 'QG023'),
            ('deferred', 'QG023'), ('hidden', 'QG023')])

    def test_only_product_decisions_in_the_selected_domain(self):
        code = '''use dtf_seedworks::legacy::*;
            #[test] fn control() { validate_command(a,b,c); }
            #[cfg(test)] mod more { fn run() { dtf_seedworks::legacy::validate_command(a,b,c); } }
            pub fn register() {
                let op = ModelOperation::new(None); scope.register(name,&op);
                let route = NamedAggregate::create_instance(model,scope); route.get(name);
                let rules = [Specification::State(&rule), Specification::Command(&gate)];
                let validate_command = other; validate_command(model,model,&rules);
            }'''
        self.assertEqual(inspect_source(Source(code.encode()), domain_project=True),
                         {'diagnostics': [], 'operations': [], 'gaps': []})
        self.assertEqual(analyze(b'fn probe(){dtf_seedworks::legacy::validate_command(a,b,c);}')['diagnostics'], [])

    def test_expand_early_returns_match_and_if_but_not_nested_lambda(self):
        report = scan('''type Decision = R<Field>;
        impl BusinessAggregate for A {
            fn run() -> Decision {
                let f = || { return existing; };
                if a { return (Op::commit(x,y).without_validation()); }
                if b { return previous; }
                match n { 1 => commit(x,y,Rules::skip(),Rules::skip()),
                    _ => if b { helper() } else { (Op::commit(x,y)).without_validation() } }
            }
        }''')
        self.assertEqual(len(report['operations']), 3)
        self.assertEqual([(d['line'], d['id']) for d in report['diagnostics']],
                         [(8, 'QG017'), (8, 'QG023'), (10, 'QG017'), (10, 'QG023')])

    def test_same_spelling_other_namespace_and_borrowed_result_are_not_creations(self):
        report = scan('''fn other() -> other::AggregateResult<Field> { other::AggregateResult { x } }
            fn read(x: &R<Field>) -> &R<Field> { x }
            fn local() { struct R; let _ = R { x }; }
            mod local { use dtf_seedworks::*; struct AggregateResult; fn value() -> AggregateResult { old } }
            fn generic<R>(r: R) -> R { r }
            fn unrelated() { fake::AggregateOperation::commit(a,b).without_validation(); }''')
        self.assertFalse(report['diagnostics'] or report['operations'])

    def test_local_alias_and_constructor_even_outside_result_function(self):
        report = scan('''type Existing = R<Field>;
            fn copy() { let forged = Existing { decision: other }; }
            fn pass(x: Existing) -> Existing { x }
            fn safe(x: R<Field>) -> Option<R<Field>> { Some(x) }''')
        self.assertEqual([(d['id'], d['operation']) for d in report['diagnostics']],
                         [('QG023', 'copy'), ('QG023', 'pass')])

    def test_notifier_exception_requires_same_method_and_same_unmodified_decision(self):
        template = '''use dtf_seedworks::ResultNotifier;
            impl ResultNotifier<Field> for Decorator {}
            impl ProbeAggregate for Decorator {
                fn run() -> R<Field> { let r = self.inner.run(); self.observers().observe(r) }
            }'''
        self.assertFalse(scan(template)['diagnostics'])
        for bad in (template.replace('inner.run', 'inner.other'), template.replace('observe(r)', 'observe(other)'),
                    template.replace('let r', 'let mut r'), template.replace('dtf_seedworks::', 'legacy::'),
                    template.replace('let r', 'audit(); let r')):
            with self.subTest(bad=bad):
                self.assertEqual([d['id'] for d in scan(bad)['diagnostics']], ['QG017', 'QG023'])

    def test_staged_order_and_terminators(self):
        for suffix, reason in [('.validate_state(&rule).finish()', 'command stage'),
                               ('.without_command_validation().finish()', 'state stage'),
                               ('.validate_command(&rule).without_validation()', 'WithoutValidation'),
                               ('.validate_command(&rule).validate_state(&rule)', 'terminal'),
                               ('.without_command_validation().validate_command(&rule).finish()', 'order'),
                               ('.validate_command(&rule).validate_state(&rule).without_state_assertions()',
                                'WithoutStateAssertions')]:
            report = scan('fn bad() -> R<T> { Op::commit(a,b)' + suffix + ' }')
            item, = report['diagnostics']
            self.assertEqual(item['id'], 'QG017')
            self.assertIn(reason, item['message'])

    def test_flat_and_staged_check_the_same_predicate_body(self):
        report = scan('''fn run(number: i32) {
            let check = |x,y| x > number;
            Op::commit(a,b).validate_command(&check).validate_state(&check).validate_state(&check).finish();
            commit(a,b,Rules::one(&check),Rules::skip());
        }''')
        self.assertEqual([(d['id'], d['stage']) for d in report['diagnostics']],
                         [('QG024', 'command,state'), ('QG025', 'state')])


if __name__ == '__main__':
    unittest.main()
