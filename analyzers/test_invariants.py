"""QG-607: compiled clients and service-boundary controls independent of any service."""

import io
import json
import unittest
from collections import Counter, defaultdict
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from parity import invariants as clients
from . import invariants


def scan(files, context=None, commands=()):
    with TemporaryDirectory() as temp:
        root = Path(temp)
        for name, body in files.items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(body, encoding='utf-8')
        return invariants.analyze(root, context, commands)


def cli(root, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = invariants.main([str(root), *args, '--json'])
    return code, out.getvalue(), err.getvalue()


DECISION = 'use dtf_seedworks::Check; fn reject() -> Check { Check::Block("bad".to_string()) }'


class Boundaries(unittest.TestCase):
    def test_compiled_clients(self):
        cases = clients.inventory()
        self.assertEqual(Counter(value[1] for value in cases.values()), {'допуск': 8, 'отказ': 12})
        report = invariants.analyze(clients.SRC, commands=['Adjust'])
        self.assertEqual(report['files'], ['clean/inputs.rt', 'violations.rt'])
        self.assertEqual(report['commands'], ['Adjust', 'ReduceCommand'])
        details = defaultdict(list)
        for item in report['diagnostics']:
            self.assertEqual((item['id'], item['severity'], item['path']), ('QG607', 'error', 'violations.rt'))
            self.assertTrue(item['help_uri'].endswith('/07-crosscutting.md#qg-607'))
            self.assertGreater(item['column'], 0)
            name = item['function']
            if name:
                location = cases[name][2].split('#L')[1]
                self.assertGreaterEqual(item['line'], int(location))
            details[name.removeprefix('invariant_')].append(item['detail'])
        self.assertEqual(details, {
            **{name: ['direct rejection based on command data'] for name in ('controller', 'aliased', 'match')},
            'predicate': ['Model, Model -> Check', 'Check::Block'], 'callback': ['Model, Model -> Check', 'predicate'],
            'flat': ['commit'], 'finish': ['StateChecks::finish'],
            'staged': ['StateChecks::finish', 'StateStart::validate_state', 'AggregateOperation::without_command_validation',
                       'AggregateOperation::commit'], '': ['BusinessOperationSpecification'],
            'ufcs': ['BusinessOperationSpecification::is_satisfied_by'],
            'bound': ['BusinessOperationSpecification::is_satisfied_by'],
            'named': ['AmountValidator::validate'], 'warning': ['Check::Warn'],
        })
        self.assertEqual({name for name, (_, kind, _) in cases.items() if kind == 'отказ'},
                         {'invariant_' + key for key in details if key})

    def test_only_direct_domain_is_exempt(self):
        files = {f'{layer}/spec.rt': DECISION for layer in ('A.Domain', 'A.DomainServices', 'A.Application', 'A.Api',
                 'A.Storage', 'A.InternalContracts', 'Other.Domain', 'A.Api/A.Domain')}
        result = scan(files, 'A')
        self.assertEqual(result['excluded'], {'A.Domain/spec.rt': 'domain project'})
        self.assertEqual([i['path'] for i in result['diagnostics']], sorted(set(files) - {'A.Domain/spec.rt'}))
        self.assertEqual(len(scan(files)['diagnostics']), len(files))

    def test_standalone_validation_is_a_domain_decision_outside_domain(self):
        # Neutral local names exercise port identity, not QG607's independent *Specification heuristic.
        code = '''use dtf_seedworks as sw; use sw::*;
            trait Gate: ModelValidator<C,V> {} trait Rule: ResultSpecification<C,V,R> {}
            fn handle(r: &impl Rule, g: &dyn Gate) {
                ValidationReport::evaluate(&data,&rules); OutcomeReport::evaluate(&data,&rules);
                r.is_satisfied_by(&data); g.validate_model(model);
            }'''
        report = scan({'A.Domain/check.rt': code, 'A.Application/handle.rt': code,
                       'A.Api/foreign.rt': code.replace('dtf_seedworks', 'foreign')}, 'A')
        self.assertEqual([(i['path'], i['id'], i['rule'], i['detail']) for i in report['diagnostics']], [
            ('A.Application/handle.rt', 'QG607', 'domain-decision', method) for method in (
                'ValidationReport::evaluate', 'OutcomeReport::evaluate',
                'Rule::is_satisfied_by', 'Gate::validate_model')])

    def test_product_and_inline_exclusions(self):
        body = '#[cfg(test)] mod samples { ' + DECISION + ' } #[test] fn unit(){dtf_seedworks::Check::Warn(x);} fn main(){}'
        result = scan({'lib.rt': body, 'tests.rt': DECISION, 'A.Domain.Tests/lib.rt': DECISION,
                       'A.IntegrationTests/lib.rt': DECISION, 'generated.rt': '// <auto-generated>\n' + DECISION})
        self.assertEqual(result['files'], ['lib.rt'])
        self.assertEqual(result['diagnostics'], [])

    def test_legacy_only_at_execution_sites_in_non_domain_product_code(self):
        body = '''use dtf_seedworks::legacy::{self as l, validate_command as check};
            fn outside(o:&dyn l::NamedOperation<C,V>) {
                let rules=[l::Specification::State(&rule)]; let run=check; run(a,b,&rules);
                let op=l::ModelOperation::new(None); scope.register(name,&op); op.handle(m,c,s);
                let route=l::NamedAggregate::create_instance(m,s); let item=route.get(name).unwrap();
                item.handle(m,c,s); o.handle(m,c,s);
            }
            #[test] fn proof(){check(a,b,c);}'''
        report = scan({'X.Domain/x.rt': body, 'X.DomainServices/x.rt': body, 'X.Domain.Tests/x.rt': body,
                       'X.Api/x.rt': body.replace('dtf_seedworks', 'other')}, 'X')
        self.assertEqual([(i['path'], i['id'], i['line'], i['detail']) for i in report['diagnostics']], [
            ('X.DomainServices/x.rt', 'QG607', line, detail) for line, detail in
            [(3, 'legacy::validate_command'), (4, 'ModelOperation::handle'),
             (6, 'NamedOperation::handle'), (6, 'NamedOperation::handle')]])

    def test_scoped_marker_and_type_alias(self):
        body = '''use dtf_seedworks::CommandRequest as Write;
struct Adjust { n: i32 } impl Write for Adjust {} type Input = Adjust;
fn post(change: &Input) -> Result<(), u16> { if change.n <= 0 {return Err(400);} Ok(()) }'''
        result = scan({'lib.rt': body})
        self.assertEqual(result['commands'], ['Adjust'])
        self.assertEqual([(i['function'], i['rule']) for i in result['diagnostics']], [('post', 'command-guard')])

    def test_shadowing_and_non_rejection(self):
        body = '''struct SaveCommand { name: String } struct Query { name: String }
fn post(change: SaveCommand, search: Query) -> Result<usize,u16> {
    if change.name.is_empty() { return Ok(0); }
    let change = search; if change.name.is_empty() { return Err(404); } Ok(1)
}
struct Check; impl Check { fn Block(n: i32) -> i32 { n } }
fn serve() -> i32 { Check::Block(42) }'''
        result = scan({'api.rt': body})
        self.assertEqual(result['diagnostics'], [])

    def test_nested_closures_and_qualified_calls(self):
        body = '''fn handler(step: SaveCommand) {
    let work = || { if step.name.trim().is_empty() {return Result::Err(400);} Ok(()) };
    let later = || { ::dtf_seedworks::Check::Warn("deferred".to_string()) };
}'''
        self.assertEqual([(d['line'], d['rule']) for d in scan({'api.rt': body})['diagnostics']],
                         [(2, 'command-guard'), (3, 'domain-decision')])

    def test_missing_or_unreadable_inputs(self):
        for files, context in [({}, None), ({'tests.rt': DECISION}, None), ({'only.rt': 'fn {'}, None),
                               ({'A.Domain/lib.rt': DECISION}, 'A'), ({'api.rt': DECISION}, 'X'),
                               ({'api.rt': DECISION}, '../X')]:
            with self.subTest(files=files, context=context), self.assertRaises(ValueError):
                scan(files, context)

    def test_missing_command_is_not_a_pass(self):
        for args in [('--command', 'Missing'), ('--command', 'Bad::name'), ('--context', 'Missing')]:
            code, out, err = cli(clients.SRC, *args)
            self.assertEqual((code, out), (2, ''))
            self.assertTrue(err)

    def test_cli(self):
        for source, expected in [(clients.SRC, 1), (clients.SRC / 'clean', 0)]:
            code, out, err = cli(source, '--command', 'Adjust')
            self.assertEqual((code, err), (expected, ''))
            self.assertEqual(json.loads(out), invariants.analyze(source, commands=['Adjust']))


if __name__ == '__main__':
    unittest.main()
