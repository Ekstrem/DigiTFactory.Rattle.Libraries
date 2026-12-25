"""Compiled QG-203/213 clients, plus parser-only substitutions of syntax and origin."""

import unittest
from collections import Counter
from pathlib import Path

from parity import handler_logic as clients
from .domain import inspect_source
from .handler_logic import diagnostics
from .syntax import Source, children, field, path


def inspect(code, name='entry'):
    source = Source(code.encode())
    return list(diagnostics(source, source.functions[name]))


def hits(code):
    return [(d['id'], d['rule']) for d in inspect(code)]


class Clients(unittest.TestCase):
    def test_compiled_legacy_probe_is_not_a_new_command_or_coverage_witness(self):
        # Feed the client built in //compat/results:decisions to both product profiles.
        # Its counters are test instrumentation, not a pure domain validator.
        src = Source((Path(__file__).resolve().parents[1] / 'compat/results/src/legacy.rt').read_bytes())
        domain = inspect_source(src, domain_project=True)
        self.assertEqual(domain['gaps'], [])
        self.assertEqual([op['operation'] for op in domain['operations']], ['Custom::handle'])
        self.assertEqual([d['operation'] for d in domain['diagnostics'] if d['id'] == 'QG023'],
                         ['specifications', 'dispatch', 'dispatch'])
        for fn, expected in [('specifications', [('QG203', ['legacy::validate_command'])]),
                             ('dispatch', [('QG203', ['NamedOperation::handle'])]), ('print_legacy', [])]:
            self.assertEqual([(d['id'], d['reasons']) for d in diagnostics(src, src.functions[fn])], expected)

    def test_inventory_and_exact_diagnostics_for_each_handler(self):
        inventory = clients.inventory()
        self.assertEqual(len(inventory), 35)
        self.assertEqual(Counter((ids, verdict) for ids, verdict, _ in inventory.values()), {
            (('203', '213'), 'допуск'): 10, (('203',), 'отказ'): 13,
            (('213',), 'отказ'): 11, (('203', '213'), 'отказ'): 1,
        })
        rules = []
        for module, expected in clients.CASES.items():
            source = Source((clients.SRC / (module + '.rt')).read_bytes())
            public = {path(field(item, 'name')): item for item in children(source.tree.root_node)
                      if item.type == 'function_item' and any(c.type == 'visibility_modifier' for c in children(item))}
            self.assertEqual(tuple(public), expected)
            for name, fn in public.items():
                with self.subTest(name=name):
                    ids, verdict, ref = inventory['logic_' + name]
                    self.assertEqual(ref, f'handler_logic/{module}.rt#L{fn.start_point.row + 1}')
                    out = list(diagnostics(source, fn))
                    actual = [d['id'][2:] for d in out]
                    more = ['213'] if name in ('chained', 'decide_here') else []
                    self.assertEqual(actual, list(ids) + more if verdict == 'отказ' else [])
                    for d in out:
                        self.assertEqual((d['handler'], d['severity']), (name, 'error'))
                        self.assertTrue(d['help'].endswith('/03-application.md#qg-' + d['id'][2:]))
                        self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])
                        if d['id'] == 'QG203':
                            self.assertEqual((d['line'], d['column']), (fn.start_point.row + 1, 8))
                            self.assertTrue(d['reasons'])
                        else:
                            rules.append((d['line'], d['column'], d['rule']))
        self.assertEqual(rules, [
            (7, 25, 'Model::empty'), (11, 16, 'Model::new'), (15, 27, 'Model::from_key'),
            (20, 14, 'Model::candidate'), (24, 11, 'Model::with'), (29, 5, 'Model::candidate'),
            (33, 9, 'Model::candidate'), (33, 24, 'Model::with'), (44, 5, 'LedgerRoot'),
            (48, 5, 'LedgerState'), (52, 24, 'LedgerAnemicModel::create_instance'),
            (61, 13, 'LedgerBuilder::build'), (65, 20, 'Model::candidate'), (65, 35, 'Model::with'),
        ])

    def test_original_journal_command_and_filter(self):
        source = Source((clients.SRC.parent / 'identity/BC-Journal/src/Journal.Application/handlers.rt').read_bytes())
        for name in ('record', 'query'):
            self.assertEqual(list(diagnostics(source, source.functions[name])), [])


class Logic(unittest.TestCase):
    def test_name_convention_is_not_a_substring_or_an_unused_import(self):
        for name in ('Validator', 'OrderValidator', 'r#PriceValidator'):
            self.assertEqual(inspect('fn entry(v: &' + name + '){}')[0]['reasons'], ['Validator'])
        self.assertEqual(inspect('fn entry(ports:Ports){ports.costValidator.approve();}')[0]['reasons'], ['Validator'])
        self.assertEqual(hits('use common::OrderValidator; fn entry(v: &ValidatorSettings) {\n'
                              ' // OrderValidator\n let _ = "OrderValidator"; }'), [])
        for alias in ('use domain::AmountValidator as Gate;', 'type Gate = domain::AmountValidator;',
                      'type Gate = Allow; type Allow = domain::AmountValidator;'):
            self.assertEqual(hits(alias + ' fn entry(v: &Gate){}'), [('QG203', 'handler-logic')])

    def test_only_direct_input_conditions_and_aliases(self):
        for cmd in ('if amount <= 2 {}', 'if flag && rec.enabled {}', 'if !rec.enabled {}',
                    'if rec.title.trim().is_empty() {}', 'while rec.amount > y {}', 'match rec.amount { _=>{} }',
                    'match other { _ if rec.enabled => {}, _=>{} }', 'if let Some(limit) = rec.max {}'):
            with self.subTest(cmd=cmd):
                out = inspect('fn entry(input: Record){let rec = &input;let amount = input.amount;' + cmd + '}')
                self.assertEqual([d['reasons'] for d in out], [['input-branch']])
        for cmd in ('if let Err(e) = provider.issue(input.id) {}', 'if call(input.amount).is_err() {}',
                    'if result.status == 409 {}', 'if ct.is_cancelled() {}', 'if answer.is_ok() {}',
                    'match route(input.enabled) { Ok(_) => {}, Err(_) => {} }',
                    'rows.filter(|row| if input.limit > 1 {row.n > 0} else {true});',
                    'let input = reply; if input.enabled {}', 'rows.iter().all(|input| if input.ok {true}else{false});'):
            with self.subTest(cmd=cmd):
                self.assertEqual(hits('fn entry(input: Record, result: Reply, ct: &Cancellation){' + cmd + '}'), [])

    def test_one_error_for_all_visible_reasons_even_in_closure(self):
        out = inspect('use dtf_seedworks::*; fn entry(request: CommandRequest, v: &RequestValidator) {'
                      ' if request.enabled { queue.execute(move |old| commit(old,old,rules,Rules::skip())); }}')
        self.assertEqual([d['reasons'] for d in out], [['Validator', 'commit', 'input-branch']])
        self.assertEqual(hits('fn entry(){fn helper(){dtf_seedworks::commit(a,b,c,d);} helper();}'), [])
        self.assertEqual(hits('fn entry(){macro_call!(dtf_seedworks::Model::empty(id));}'), [])

    def test_selected_function_not_entire_file_or_name_suffix(self):
        code = 'fn OtherHandler(gate: &LimitValidator){} fn run(){}'
        self.assertEqual(inspect(code, 'run'), [])
        self.assertEqual(inspect(code, 'OtherHandler')[0]['handler'], 'OtherHandler')

    def test_local_and_foreign_function_or_type_hide_imports(self):
        for cmd in ('let commit = enqueue; commit(r);', 'let commit = || true;commit();',
                    'use audit::commit; commit(a,b,c,d);', 'use audit::Model; Model::empty(42);',
                    'struct Model; Model::empty(42);', 'crate::dtf_seedworks::commit(a,b,c,d);',
                    'let send = out.commit; send();'):
            self.assertEqual(hits('use dtf_seedworks::{Model,commit}; fn entry(){' + cmd + '}'), [])
        self.assertEqual(hits('mod dtf_seedworks { pub struct Model; pub fn commit(){} }'
                              'fn entry(){dtf_seedworks::Model::empty(42); dtf_seedworks::commit();}'), [])
        self.assertEqual(hits('use dtf_seedworks::*; struct Model; fn commit(){}'
                              'fn entry(m:Model){m.candidate(cmd); Model::new(id,c,v);commit();}'), [])
        self.assertEqual(hits('use dtf_seedworks::Model; fn entry<Model>(m: Model){ m.with(1); }'), [])

    def test_rules_and_predicates_require_evidence(self):
        for code in ('fn entry(gate:&dyn Spec<V>){gate.failure();}',
                     'fn entry(gate:&impl Spec<V>){gate.is_satisfied_by(a,b);}',
                     'fn entry<R: Spec<V>+Send>(gate:&R){R::failure(gate);}',
                     'fn entry(){Spec::is_satisfied_by(&gate,a,b);}',
                     'fn entry(rule:fn(&Model<V>,&Model<V>)->Check){rule(a,b);}',
                     'fn entry(rule:impl Fn(&Model<V>,&Model<V>)->Check){rule(a,b);}',
                     'fn entry(rule:&dyn Fn(&Model<V>,&Model<V>)->Check){rule(a,b);}',
                     'fn entry(){Check::Warn(reason); Check::Block(reason);}',
                     'fn entry(){let r=Rules::skip();r.and(check);}'):
            with self.subTest(code=code):
                src = 'use dtf_seedworks::{BusinessOperationSpecification as Spec, Model, Check, Rules};' + code
                self.assertEqual(hits(src), [('QG203', 'handler-logic')])
                self.assertEqual(hits(src.replace('dtf_seedworks', 'foreign')), [])
        self.assertEqual(hits('use dtf_seedworks::*; fn local(x:i32, y:i32)->Check{Check::Pass}'
                              'fn entry(){local(1,2);}'), [])
        self.assertEqual(hits('use dtf_seedworks::*; struct Rule; impl BusinessOperationSpecification<V> for Rule{}'
                              'impl Rule{fn failure(&self)->u8{0}} fn entry(){Rule.failure();}'), [])

    def test_validation_report_evaluation_is_logic_not_model_construction(self):
        for report, args in [('ValidationReport', 'C,V,R'), ('OutcomeReport', 'C,V')]:
            for src in ('use dtf_seedworks::*; fn entry(){let check=RegisteredRule::new(&rule); '
                        + report + '::evaluate(&data,&[&check]);}',
                        'use dtf_seedworks as sw; use sw::' + report + ' as Report; '
                        'fn entry(){Report::evaluate(&data,&rules);}',
                        'use dtf_seedworks as sw; use sw::*; fn entry(){let eval=' + report +
                        '::<' + args + '>::evaluate; eval(&data,&rules);}'):
                with self.subTest(src=src):
                    issue, = inspect(src)
                    self.assertEqual((issue['id'], issue['reasons']), ('QG203', [report + '::evaluate']))
                    self.assertEqual(hits(src.replace('dtf_seedworks', 'foreign')), [])
        self.assertEqual(hits('use dtf_seedworks::*; fn entry(){let old=Model::empty(id); '
                              'ValidationReport::evaluate(&data,&rules);}'),
                         [('QG203', 'handler-logic'), ('QG213', 'Model::empty')])

    def test_legacy_execution_requires_the_actual_module_or_operation_port(self):
        for src, reason in (
                ('fn entry(){::dtf_seedworks::legacy::validate_command(a,b,c);}', 'legacy::validate_command'),
                ('use dtf_seedworks::*; fn entry(){legacy::validate_command(a,b,c);}', 'legacy::validate_command'),
                ('use dtf_seedworks as sw; use sw::legacy::validate_command as run; '
                 'fn entry(){let f = run::<V>; f(a,b,c);}', 'legacy::validate_command'),
                ('use dtf_seedworks::legacy::*; fn entry(){validate_command(a,b,c);}', 'legacy::validate_command'),
                ('use dtf_seedworks::legacy as l; type Op = l::ModelOperation<C,V>; '
                 'fn entry(){let f=Op::new; let o=f(None); o.handle(m,c,s);}', 'ModelOperation::handle'),
                ('use dtf_seedworks::legacy::*; fn entry(){let f=NamedOperation::handle; f(&x,m,c,s);}',
                 'NamedOperation::handle'),
                ('use dtf_seedworks::legacy::*; fn entry(){<T as NamedOperation<C,V>>::handle(&x,m,c,s);}',
                 'NamedOperation::handle'),
                ('use dtf_seedworks::legacy::*; trait Gate: NamedOperation<C,V> {} '
                 'fn entry<T: Gate + Send>(o:&T){o.handle(m,c,s);}', 'Gate::handle'),
                ('use dtf_seedworks::legacy::*; struct Local; impl NamedOperation<C,V> for Local {} '
                 'fn entry(){Local.handle(m,c,s);}', 'Local::handle')):
            with self.subTest(src=src):
                issue, = inspect(src)
                self.assertEqual((issue['id'], issue['reasons']), ('QG203', [reason]))
                self.assertEqual(hits(src.replace('dtf_seedworks', 'foreign')), [])

    def test_lookup_and_registry_are_not_execution_or_model_construction(self):
        header = 'use dtf_seedworks as sw; use sw::legacy::*; '
        setup = '''let mut scope = Scope::new(vec![]); let op = ModelOperation::new(None);
            scope.register("post", &op); let agg = NamedAggregate::create_instance(m, &scope);'''
        self.assertEqual(hits(header + 'fn entry(){' + setup + 'agg.get("post"); agg.operations(); '
                              'let rules=[Specification::Command(&gate),Specification::State(&rule)];}'), [])
        self.assertEqual(hits(header + 'fn entry(){use Specification::*; let item = State(&rule);}'), [])
        check, = inspect(header + 'fn entry(){let x=Specification::State(&gate); x.is_satisfied_by(a,b);}')
        self.assertEqual(check['reasons'], ['Specification::is_satisfied_by'])
        for lookup in ('agg.get(key).unwrap()', 'let found=agg.get(key); let x=found.expect("registered"); x',
                       'scope.operations().get(key).unwrap()', 'agg.operations().get(key).copied().unwrap()',
                       'table.get(key)?', 'port.operations().get(key)?'):
            with self.subTest(lookup=lookup):
                src = (header + 'fn entry(table:&Operations<C,V>, port:&dyn BoundedContextScope<C,V>)->Option<()> {'
                       + setup + lookup + '.handle(m,c,s); Some(())}')
                issue, = inspect(src)
                self.assertEqual((issue['id'], issue['reasons']), ('QG203', ['NamedOperation::handle']))
                self.assertEqual(hits(src.replace('dtf_seedworks', 'foreign')), [])

    def test_only_the_item_extracted_from_the_named_operation_lookup_is_a_decision(self):
        for stmt in ('let op=found.ok_or(e)?;op.handle(m,c,s);', 'let Some(op)=found else{return Err(e);};'
                     'op.handle(m,c,s);', 'if let Some(op)=found{op.handle(m,c,s);}',
                     'match found{Some(op)=>{op.handle(m,c,s);},None=>{}}'):
            with self.subTest(stmt=stmt):
                src = ('use dtf_seedworks::legacy::*; fn entry(r:&NamedAggregate<C,V>)->Result<(),E>{'
                       'let found=r.get(key);' + stmt + 'Ok(())}')
                self.assertEqual(hits(src), [('QG203', 'handler-logic')])
                self.assertEqual(hits(src.replace('r.get', 'other.get')), [])
                self.assertEqual(hits(src.replace('op.handle', 'let op = other; op.handle')), [])

    def test_legacy_names_are_neither_root_exports_nor_evidence_by_spelling(self):
        calls = 'fn entry(o:&dyn NamedOperation<C,V>){validate_command(a,b,c); o.handle(m,c,s);}'
        for prefix in ('use dtf_seedworks::*;', 'use other as dtf_seedworks; use dtf_seedworks::legacy::*;',
                       'mod dtf_seedworks {} use dtf_seedworks::legacy::*;', 'use crate::dtf_seedworks::legacy::*;',
                       'use dtf_seedworks::legacy::*; trait NamedOperation {} fn validate_command(){}',
                       'use dtf_seedworks::legacy::*; use other::{validate_command, NamedOperation};'):
            with self.subTest(prefix=prefix):
                self.assertEqual(hits(prefix + calls), [])
        for snippet in ('fn validate_command(){} validate_command();', 'let validate_command=foreign;validate_command();',
                        'if let Some(validate_command)=f{validate_command();}', 'other.get(k).unwrap().handle(m,c,s);',
                        'queue.handle(m,c,s); queue.validate_command(a,b,c);', 'let run=validate_command;'):
            self.assertEqual(hits('use dtf_seedworks::legacy::*; fn entry(){' + snippet + '}'), [])
        self.assertEqual(hits('''use dtf_seedworks::legacy::*; struct Local; impl NamedOperation<C,V> for Local {}
            impl Local { fn handle(&self) {} } fn entry(){Local.handle();}'''), [])

    def test_validation_methods_require_their_own_port_or_supertrait(self):
        for marker, method in [('ResultSpecification<C,V,R>', 'is_satisfied_by'),
                               ('ResultValidator<C,V,R>', 'is_satisfied_by'),
                               ('ResultAssertion<C,V,R>', 'is_satisfied_by'),
                               ('ModelValidator<C,V>', 'validate_model'),
                               ('EntityValidator<C,V>', 'validate_model'),
                               ('OperationValidator<C,V>', 'validate_model')]:
            with self.subTest(marker=marker):
                src = ('use dtf_seedworks as sw; use sw::*; trait Gate: ' + marker + ' {} '
                       'trait Rule where Self: Gate {} struct Local; impl Rule for Local {} '
                       'fn entry<T: Rule>(r: &T){r.' + method + '(data); Local.' + method + '(data);}')
                issue, = inspect(src)
                self.assertEqual((issue['id'], issue['reasons']), ('QG203', ['Local::' + method, 'Rule::' + method]))
                self.assertEqual(hits(src.replace('dtf_seedworks', 'foreign')), [])
        self.assertEqual(inspect('use dtf_seedworks::ResultSpecification as Spec; '
                                 'fn entry(r:&dyn Spec<C,V,R>){let a=r; a.is_satisfied_by(data);}')[0]['reasons'],
                         ['ResultSpecification::is_satisfied_by'])
        self.assertEqual(inspect('use dtf_seedworks::*; fn entry(){'
                                 '<Gate as ModelValidator<C,V>>::validate_model(&g,model);}')[0]['reasons'],
                         ['ModelValidator::validate_model', 'Validator'])

    def test_multiple_validation_bounds_do_not_hide_context_model_construction(self):
        logic, construction = inspect('''use dtf_seedworks::*;
            trait Gate: ModelValidator<C,V> {} trait Rule: ResultSpecification<C,V,R> {}
            fn entry<T: Gate + ContextModel<C,K,V> + Rule>(r: &T) {
                r.is_satisfied_by(data); T::create(); r.validate_model(model);
            }''')
        self.assertEqual((logic['id'], logic['reasons']), ('QG203', ['Gate::validate_model', 'Rule::is_satisfied_by']))
        self.assertEqual((construction['id'], construction['rule']), ('QG213', 'ContextModel::create'))

    def test_no_validation_logic_from_shadows_accessors_or_unrelated_methods(self):
        calls = 'fn entry(){ValidationReport::evaluate(&data,&rules); ResultSpecification::is_satisfied_by(r,data);}'
        for prefix in ('use foreign as dtf_seedworks; use dtf_seedworks::*;',
                       'mod dtf_seedworks {} use dtf_seedworks::*;', 'use crate::dtf_seedworks::*;',
                       'use dtf_seedworks::*; use other::{ValidationReport, ResultSpecification};',
                       'use dtf_seedworks::*; struct ValidationReport; trait ResultSpecification {}'):
            self.assertEqual(hits(prefix + calls), [])
        generic = calls.replace('entry()', 'entry<ValidationReport,ResultSpecification>()')
        self.assertEqual(hits('use dtf_seedworks::*;' + generic), [])
        self.assertEqual(hits('use dtf_seedworks::*; fn entry(){struct OutcomeReport; OutcomeReport::evaluate();}'), [])
        self.assertEqual(hits('''use dtf_seedworks::*;
            struct Check; impl ResultSpecification<C,V,R> for Check {}
            impl Check { fn is_satisfied_by(&self, x: X) {} }
            struct Rule; impl ModelValidator<C,V> for Rule {}
            impl Rule { fn validate_model(&self, x: X) {} }
            fn entry(c: &Check, r: &Rule, report: &ValidationReport<C,V,R>) {
                c.is_satisfied_by(x); c.reason(); c.domain_result(); c.failure(); c.validate_model(x);
                r.validate_model(x); r.is_satisfied_by(x); report.evaluate();
            }'''), [])

    def test_all_typed_stages_and_method_owner_shadows(self):
        out = inspect('use dtf_seedworks::AggregateOperation as Start; fn entry(){'
                      'let stage=Start::commit(old,next).validator(rule);stage.assertion(a).finish();}')
        self.assertEqual(out[0]['reasons'], ['AggregateOperation::commit', 'AggregateOperation::validator',
                                             'CommandChecks::assertion', 'StateChecks::finish'])
        for call in ('let stage = StateStart::validate_state(first,check); stage.finish();',
                     'let stage = AggregateOperation::commit(old,next); stage.without_validation();',
                     'let end = StateChecks::finish; end(stage);',
                     'AggregateOperation::commit(old,next).without_command_validation().without_state_assertions();'):
            source = 'use dtf_seedworks::*; fn entry(){' + call + '}'
            self.assertEqual(hits(source), [('QG203', 'handler-logic')])
            self.assertEqual(hits(source.replace('dtf_seedworks', 'foreign')), [])


class Assembly(unittest.TestCase):
    def test_seedworks_glob_and_aliases_including_function_item(self):
        for expr in ('Model::<V>::empty(id)', '<Model<V>>::empty(id)', 'let f=Model::empty;f(id)',
                     'let old = load(repo,id,version,ct)?; old.candidate(cmd)', 'let old = load(r,id,v,c).unwrap();'
                     ' old.candidate(cmd)', 'let next = receipt.candidate(); next.candidate(cmd)',
                     'let old = receipt.before().clone(); old.with("k",None)'):
            with self.subTest(expr=expr):
                src = 'use dtf_seedworks::*; fn entry(receipt:&AggregateResult<V>){' + expr + ';}'
                self.assertEqual([code for code, _ in hits(src)], ['QG213'])
                self.assertEqual(hits(src.replace('dtf_seedworks', 'outside')), [])
        self.assertEqual(hits('use dtf_seedworks as sw; type Snapshot = sw::Model<V>; fn entry(){'
                              'type Alias = Snapshot; let old = Alias::empty(id); old.with("key", None); }'),
                         [('QG213', 'Model::empty'), ('QG213', 'Model::with')])

    def test_named_state_construction_and_builder_methods_exclude_response_ports(self):
        for expr in ('OrderRoot::new(id)', 'OrderRoot::create(id)', 'OrderState::restore(x)',
                     'OrderState { amount:1 }', 'OrderAnemicModel(id)', 'b.with_root(id)',
                     'b.with_state(state)', 'OrderStateBuilder::build(b)', 'let run=b;run.build()'):
            with self.subTest(expr=expr):
                src = 'fn entry(b:OrderStateBuilder){' + expr + ';}'
                self.assertEqual([code for code, _ in hits(src)], ['QG213'])
        self.assertEqual(hits('fn entry(b:HttpResponseBuilder){ b.build(); OrderStateDto { value: 1 }; }'), [])
        self.assertEqual(hits('fn entry(b:Response){ b.with_state(1); b.with_root(1); b.build(); }'), [])
        self.assertEqual(hits('fn entry(x:&OrderState){ x.get(); }'), [])
        self.assertEqual(hits('fn entry(b:OrderStateBuilder){ b.with_root(root).with_state(state).build(); }'),
                         [('QG213', 'OrderStateBuilder::' + step) for step in ('with_root', 'with_state', 'build')])

    def test_direct_markers_and_known_builder_return_types_in_any_order(self):
        for trait in ('AggregateRoot', 'AnemicModel<Guid,Value>'):
            src = ('struct Builder; struct Versioned(id); impl Builder { fn build(self)->Versioned{todo!()} }'
                   'impl dtf_seedworks::' + trait + ' for Versioned {}'
                   'fn entry(b: Builder){Versioned(id); b.build();}')
            self.assertEqual(hits(src), [('QG213', 'Versioned'), ('QG213', 'Builder::build')])
            self.assertEqual(hits(src.replace('dtf_seedworks', 'outside')), [])
