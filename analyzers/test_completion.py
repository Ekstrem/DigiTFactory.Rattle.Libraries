"""Delivery clients must compile; warnings alone must not change the CLI exit status."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from parity.completion import SRC, inventory
from . import __main__, completion, resilience
from .syntax import Source, field, text


def inspect(code, filename='handlers.rt'):
    with patch.object(Path, 'read_bytes', return_value=code.encode('utf-8')):
        return __main__.inspect_file(Path(filename), 'services')['diagnostics']


def lost(code):
    return [d['discarded'] for d in inspect(code)]


class Clients(unittest.TestCase):
    def cli(self, name, suite, code):
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', '--json', '--suite', suite,
                                 str(SRC / name)], cwd=SRC.parents[1], encoding='utf-8', capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (code, ''), result.stdout)
        row, = json.loads(result.stdout).values()
        self.assertFalse(row['operations'] or row['gaps'] or row.get('excluded'))
        return row['diagnostics']

    def test_exact_errors_and_warnings_are_independent(self):
        expected = {
            'lost.rt': ('110', [(6, 19, 'admission'), (12, 25, 'completion'), (21, 26, 'completion'),
                                (25, 17, 'completion'), (29, 21, 'future'), (33, 21, 'reply'), (37, 25, 'reply')]),
            'durable.rt': ('111', [(5, 17, 'durable'), (10, 24, 'durable'), (16, 21, 'durable'), (21, 46, 'worker')]),
            'blocking.rt': ('612', [(9, 33, None), (13, 11, None)]),
            'accepted.rt': ('110', []),
        }
        for name, (gate, rows) in expected.items():
            warning = gate == '110'
            for suite in ('services', 'resilience', 'all'):
                active = suite == 'all' or (suite == 'resilience') == (gate == '612')
                result = self.cli(name, suite, int(active and not warning))
                self.assertEqual([(d['line'], d['column'], d.get('discarded')) for d in result],
                                 rows if active else [], (name, suite))
                for d in result:
                    self.assertEqual((d['id'], d['severity']), ('QG' + gate, 'warning' if warning else 'error'))
                    doc = '07-crosscutting' if gate == '612' else '02-domainservices'
                    self.assertTrue(d['help'].endswith(f'/{doc}.md#qg-{gate}'))
                    self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])

    def test_every_registered_function_has_the_declared_verdict(self):
        clients = inventory()
        self.assertEqual(len(clients), 21)
        seen = set()
        for path in SRC.glob('*.rt'):
            source = Source(path.read_bytes())
            diagnostics = [*completion.diagnostics(source, path), *resilience.diagnostics(source)]
            for fn in source.functions.values():
                name = text(field(fn, 'name'))
                gates, kind, link = clients[name]
                self.assertEqual(link, f'completion/{path.name}#L{fn.start_point.row + 1}')
                inside = [d for d in diagnostics if fn.start_point.row < d['line'] <= fn.end_point.row + 1]
                self.assertEqual(tuple(d['id'][2:] for d in inside), () if kind == 'допуск' else gates, name)
                seen.add(name)
        self.assertEqual(seen, clients.keys())
        for gate in ('110', '111', '612'):
            self.assertEqual({kind for gates, kind, _ in clients.values() if gate in gates},
                             {'допуск', 'предупреждение' if gate == '110' else 'отказ'})

    def test_text_output_identifies_the_actual_call_and_canonical_rule(self):
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', str(SRC)],
                                cwd=SRC.parents[1], encoding='utf-8', capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (1, ''))
        lines = result.stdout.splitlines()
        self.assertEqual(len(lines), 13)
        for marker, gate, count in (('warning QG110', '110', 7), ('error QG111', '111', 4), ('error QG612', '612', 2)):
            hits = [line for line in lines if marker in line]
            self.assertEqual(len(hits), count)
            for line in hits:
                self.assertIn(' | QG: https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/Docs/qg/', line)
                self.assertEqual(line.count('#qg-' + gate), 2)
        self.assertIn('lost.rt:12:25: warning QG110: CommandQueue::submit:', result.stdout)
        self.assertIn('durable.rt:21:46: error QG111: EventWriter::save:', result.stdout)


class Discard(unittest.TestCase):
    def test_unwrap_or_try_is_not_completion(self):
        self.assertEqual(lost('''use dtf_eventbus::CommandQueue as Q;
            fn f(q: &Q<V,E>) {
                q.submit(r, ct)?; let _ = q.submit(r,ct).unwrap();
                let offer = Q::submit; let x = offer(q, r, ct).expect("busy");
                let alias = x; std::mem::drop(alias);
                _ = q.submit(r,ct).map_err(f);
                let _ = q.execute(db,id,v,ct,op)?.wait();
            }'''), ['completion', 'completion', 'completion', 'admission', 'reply'])

    def test_typed_parameters_and_providers_not_just_method_names(self):
        self.assertEqual(lost('''use dtf_eventbus::*;
            fn provider() -> Result<Completion<V,E>,E> { todo!() }
            fn forward(p: Completion<V,E>) -> Completion<V,E> { p }
            fn discard(p: Completion<V,E>) { drop(p); }
            fn ignore(_p: Completion<V,E>) {}
            fn unused_reference(p: &Completion<V,E>) {}
            fn client() { let _ = provider()?; let _ = forward(input); }
            fn fake(c: other::Completion<V,E>, q: other::CommandQueue<V,E>) {
                q.submit(r, ct); c.wait(); c.receive();
            }'''), ['completion'] * 4)

    def test_success_pattern_is_not_an_acknowledgement(self):
        self.assertEqual(lost('''use dtf_eventbus::CommandQueue;
            fn client(q: &CommandQueue<V,E>) {
                if let Ok(_) = q.submit(r, ct) { ack(); }
                let Ok(_) = q.submit(r, ct) else { return };
                match q.submit(r, ct) { Ok(c) => pass_on(c), Err(_) => failed() }
                match q.submit(r, ct) { Ok(c) => pass_on(c), _ => failed() }
            }'''), ['completion', 'completion'])

    def test_checking_success_of_admission_alone_is_not_waiting(self):
        self.assertEqual(lost('''use dtf_eventbus::CommandQueue as Q;
            fn f(q: &Q<V,E>) {
                if q.submit(r, ct).is_ok() { ack(); }
                let offer = q.submit(r, ct); if offer.is_err() { return } let pending = offer.unwrap();
                handle(pending.wait());
                let another = q.submit(r, ct); return another.err();
            }'''), ['completion', 'completion'])

    def test_only_the_dropped_command_or_future_is_marked(self):
        result = inspect('''use dtf_eventbus::*;
            async fn f(q: &CommandQueue<V,E>) {
                let p = q.submit(a,ct)?;
                let next = { q.submit(b,ct)? };
                let future = next.receive();
                let p = q.submit(c,ct)?;
                let _receipt = p.receive().await?;
                let _ = future;
            }''')
        self.assertEqual([(r['line'], r['discarded']) for r in result], [(3, 'completion'), (5, 'future')])

    def test_no_guessing_at_ownership_transfers_or_macros(self):
        self.assertFalse(inspect('''use dtf_eventbus::*;
            async fn f(q: &CommandQueue<V,E>, old: Completion<V,E>) {
                let p = q.submit(a,ct)?; inspect!(p);
                let future = old.receive(); hand_off(future);
                let second = q.submit(b,ct)?; let job = Job { second }; pass(job);
                match q.submit(c,ct)?.receive().await { Ok(x) => ok(x), Err(e) => error(e) }
                let third = q.submit(d,ct)?;
                return third.receive().await;
            }
            fn g(p: Completion<V,E>) { let drop = observer; drop(p); }'''))

    def test_durable_failures_in_a_writer_callback_are_not_observer_errors(self):
        code = '''use dtf_seedworks::*;
            fn bind<W>(writer: W, bus: &mut dyn EventBusProducer<V,E>) where W: EventWriter<V,E> {
                let save = move |e| { let _ = writer.save(e); Ok(()) };
                let _ = bus.publish(e);
                let _ = bus.publish_durable(e)?;
                let _ = bus.publish_durable(e).map_err(f);
                let _ = EventBusProducer::publish_durable(bus,e);
                let _ = other.save(e);
                return save;
            }'''
        self.assertEqual([(d['line'], d['rule']) for d in inspect(code)],
                         [(3, 'EventWriter::save'), (6, 'publish_durable'), (7, 'publish_durable')])

    def test_generated_and_test_exclusions_are_not_substring_matches(self):
        code = 'use dtf_eventbus::*; fn run(q: &CommandQueue<V,E>) { let _ = q.submit(r, ct); }'
        self.assertEqual(len(inspect(code, 'src/MyTestsHelper.rt')), 1)
        self.assertFalse(inspect(code, 'src/X.Domain.Tests/helpers.rt'))
        self.assertFalse(inspect(code, 'src/X.IntegrationTests/helpers.rt'))
        self.assertFalse(inspect('// <auto-generated />\n' + code))
        self.assertFalse(inspect(code.replace('fn run', '#[test] fn run')))
        self.assertEqual(len(inspect('use dtf_seedworks::*; fn f(w: &mut dyn EventWriter<V,E>) { w.save(e); }',
                                     'src/X.IntegrationTests/helpers.rt')), 1)

    def test_worker_must_relay_the_inner_durable_result(self):
        code = '''use dtf_seedworks::EventWriter; use std::thread::spawn as run;
            fn f<W: EventWriter<V,E>>(w: W) {
                run(move || { w.save(e) });
                let join = run(move || w.save(e)); let _ = join.join();
                let _ = run(move || w.save(e)).join().expect("panic");
                let _ = run(move || w.save(e)).join().expect("panic")?;
                observer::spawn(move || w.save(e));
                let unrelated = run(move || project(e)); drop(unrelated);
                return run(move || w.save(e));
            }'''
        self.assertEqual(lost(code), ['worker', 'joined', 'durable'])

    def test_match_guard_and_pattern_bound_handlers_do_not_discard(self):
        code = '''use dtf_seedworks::EventWriter;
            fn f(w: &mut dyn EventWriter<V,E>) {
                let r = w.save(e);
                match x { _ if r.is_err() => fail(), _ => ack() }
                if let Some(drop) = handler { drop(w.save(e)) }
                for drop in handlers { drop(w.save(e)); }
                match handler { Some(drop) => drop(w.save(e)), None => fail() }
                let (drop,) = (report,); drop(w.save(e));
            }
            fn g((drop,): (Handler,), w: &mut dyn EventWriter<V,E>) { drop(w.save(e)); }'''
        self.assertFalse(inspect(code))
        self.assertEqual(lost(code.replace('if r.is_err()', 'if other.is_err()')), ['durable'])

    def test_typed_closure_and_raw_pattern_shadowing(self):
        code = '''use dtf_seedworks::EventWriter;
            fn f(w: &mut dyn EventWriter<V,E>, x: Option<Other>) {
                if let Some(r#w) = x { w.save(e); }
                let cl = |w: &mut dyn EventWriter<V,E>| {
                    if let Some(w) = other { w.save(e); }
                    w.save(e);
                    let (w,) = (other,); w.save(e);
                };
                w.save(e);
            }'''
        self.assertEqual([d['line'] for d in inspect(code)], [6, 9])

    def test_patterns_and_shadowed_macro_do_not_consume_a_write(self):
        for code in ('if let Some(r) = other { handle(r) }', 'let (r,) = other; handle(r);',
                     'let Job { r } = j; handle(r);', 'let r = other; log!(r);', 'let c = |r| do_it(r);'):
            with self.subTest(code=code):
                self.assertEqual(lost('use dtf_seedworks::*; fn f(w: &mut dyn EventWriter<V,E>) {'
                                      'let r = w.save(e); ' + code + '}'), ['durable'])

    def test_alias_lifetimes_and_block_boundaries(self):
        code = '''use dtf_seedworks::*; use dtf_eventbus::Completion;
            type B<'a> = &'a Completion<V,E>;
            struct W;
            fn f(w: &mut W, b: B<'_>, pair: (Completion<V,E>,)) { w.save(e); }
            fn consumer() { type W = dyn EventWriter<V,E>; let w: &mut W = input(); w.save(e); }
            fn g(w: &mut W) { w.save(e); }'''
        self.assertEqual([(d['line'], d['rule']) for d in inspect(code)], [(5, 'EventWriter::save')])
        for kind in ('static', 'const'):
            self.assertFalse(inspect('use dtf_seedworks::*; ' + kind + ' drop: fn(Result<(),E>) = record; '
                                     'fn f(w: &mut dyn EventWriter<V,E>) { drop(w.save(e)); }'))

    def test_error_conversion_does_not_hide_unhandled_reply(self):
        self.assertEqual(lost('''use dtf_eventbus::CommandQueue as Q;
            async fn f(q: &Q<V,E>) {
                let _ = q.submit(r,ct).map_err(E::from)?.wait();
                let c = q.submit(r,ct).inspect_err(log).map_err(convert)?;
                let _ = c.receive().await;
            }'''), ['reply', 'reply'])

    def test_shutdown_and_start_are_nominal_not_a_substring(self):
        code = '''use dtf_eventbus::CommandQueue as Queue;
            async fn client() {
                let q = Queue::<V,E>::start(n,s,p,r).expect("valid");
                let c = q.submit(r,ct)?; c.wait()?;
                Queue::shutdown(q);
                let other = other::Queue::<V,E>::start(n,s,p,r).unwrap(); other.shutdown();
                let q = Queue::<V,E>::start(n,s,p,r)?; let worker = move || q.shutdown();
                let q = other; q.shutdown();
            }'''
        self.assertEqual([(d['line'], d['rule']) for d in resilience.diagnostics(Source(code.encode()))],
                         [(4, 'Completion::wait'), (5, 'CommandQueue::shutdown')])
