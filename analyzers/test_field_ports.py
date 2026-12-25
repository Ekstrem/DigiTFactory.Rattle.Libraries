"""Exercise QG-111/112 on the same service fields accepted by QG-104."""

import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from parity import field_ports
from . import __main__, adapters, completion, publication
from .syntax import Source


class PortFields(unittest.TestCase):
    def test_exact_positions_and_per_case_inventory(self):
        reports = __main__.inspect_file(field_ports.SRC, 'services')
        self.assertFalse(reports['gaps'])
        diagnostics = reports['diagnostics']
        self.assertEqual([(d['id'], d['line'], d['column'], d['rule']) for d in diagnostics], [
            ('QG112', 23, 26, 'publish'), ('QG112', 28, 27, 'publish_durable'),
            ('QG111', 32, 26, 'publish_durable'), ('QG111', 36, 29, 'EventWriter::save'),
            ('QG111', 41, 22, 'EventWriter::save'), ('QG111', 45, 26, 'publish_durable'),
            ('QG112', 45, 42, 'publish_durable'),
            ('QG111', 76, 26, 'publish_async'), ('QG111', 80, 33, 'publish_required'),
            ('QG111', 85, 32, 'publish_async'), ('QG112', 90, 36, 'publish'),
            ('QG112', 94, 53, 'publish_async'), ('QG111', 99, 21, 'publish_required'),
            ('QG112', 99, 48, 'publish_required')])
        self.assertEqual([(d['line'], d['discarded']) for d in diagnostics if d['id'] == 'QG111' and d['line'] > 47],
                         [(76, 'durable_future'), (80, 'durable_future'), (85, 'durable'), (99, 'durable')])
        cases = field_ports.inventory()
        positions = [int(p.split('#L')[-1]) for _, _, p in cases.values()] + [1000]
        for i, (gates, kind, _) in enumerate(cases.values()):
            issues = [d['id'][2:] for d in diagnostics if positions[i] <= d['line'] < positions[i+1]]
            self.assertEqual(issues, list(gates) if kind == 'отказ' else [])

    def test_independent_port_fields_do_not_cross_owners(self):
        source = Source(b'''
            use dtf_seedworks::{AggregateResult, EventWriter, EventBusProducer};
            struct Sender<'a> { bus: &'a mut dyn EventBusProducer<T,E>, writer: &'a mut dyn EventWriter<T,E> }
            struct Other { bus: Fake, writer: Fake }
            impl Other {
                fn demo(&mut self, r: &AggregateResult<T>) {
                    let _ = self.bus.publish_durable(r.event().unwrap());
                    let _ = self.writer.save(r);
                }
            }
        ''')
        self.assertEqual(list(publication.diagnostics(source)), [])
        self.assertEqual(list(completion.diagnostics(source, Path('other.rt'))), [])

    def test_adapter_delegates_the_incoming_event_and_awaits_the_registry(self):
        code = field_ports.SRC.read_text(encoding='utf-8')
        direct = 'self.bus.publish_required::<Counts>(event).await'
        self.assertEqual(code.count(direct), 1)

        def issues(expr):
            return list(adapters.diagnostics(Source(code.replace(direct, expr).encode()), field_ports.SRC))

        for expr in (direct, 'self.bus.publish::<Counts>(event)', '(self.bus.publish_async::<Counts>(event)).await',
                     'Registry::publish_required::<Counts>(self.bus, event).await',
                     'let send = Registry::publish_async::<Counts>; let report = send(self.bus, event).await?; Ok(report)'):
            with self.subTest(expr=expr):
                self.assertEqual(issues(expr), [])
        for expr in (direct.removesuffix('.await'), direct.replace('event', 'other'),
                     'if should_send { ' + direct + ' } else { Ok(Vec::new()) }',
                     'let _ = ' + direct + '; ' + direct, 'other::Registry::publish_async::<Counts>(self.bus,event).await',
                     'Registry::new().publish_required::<Counts>(event).await'):
            with self.subTest(expr=expr):
                hit, = issues(expr)
                self.assertEqual((hit['id'], hit['invalid']), ('QG104', ['field_registry_adapter']))

    def test_registry_future_and_awaited_result_are_both_durable_not_queue_replies(self):
        for method in ('publish_async', 'publish_required'):
            source = Source(('''use dtf_eventbus::registry::Registry as Bus;
                async fn handler(bus: &Bus<V,E>, e: &DomainEvent<V>) {
                    bus.METHOD::<C>(e);
                    let send = Bus::METHOD::<C>; let pending = send(bus, e); drop(pending);
                    let pending = bus.METHOD::<C>(e); let reply = pending.await; std::mem::drop(reply);
                    let _ = Bus::METHOD::<C>(bus, e).await.map_err(convert);
                    let _ = bus.METHOD::<C>(e).await.map(count);
                    let _ = bus.METHOD::<C>(e).await?;
                    let f = bus.METHOD::<C>(e); handle(f.await);
                    return bus.METHOD::<C>(e).await;
                }
                fn transfer(bus: &Bus<V,E>) { pass_to_executor(bus.METHOD::<C>(e)); }
                #[test] fn probe(bus: &Bus<V,E>) { let _ = bus.METHOD::<C>(e); }
            ''').replace('METHOD', method).encode())
            for path in ('src/h.rt', 'src/X.IntegrationTests/h.rt'):
                with self.subTest(method=method, path=path):
                    hits = list(completion.diagnostics(source, Path(path)))
                    self.assertEqual([(h['line'], h['discarded']) for h in hits], [
                        (3, 'durable_future'), (4, 'durable_future'), (5, 'durable'), (6, 'durable'),
                        (7, 'durable'), (13, 'durable_future')])
                    self.assertEqual({(h['id'], h['severity'], h['rule']) for h in hits}, {('QG111', 'error', method)})

    def test_registry_producer_is_nominal_for_dot_ufcs_and_method_aliases(self):
        for imported in ('use dtf_eventbus::registry::Registry;', 'use dtf_eventbus::registry::*;',
                         'type Registry = dtf_eventbus::registry::Registry<V,E>;'):
            source = Source((imported + '''
                use dtf_seedworks::AggregateResult;
                async fn run(bus: &Registry, r: &AggregateResult<V>) {
                    let event = r.event().unwrap();
                    let _ = bus.publish::<C>(event);
                    let publish = Registry::publish_required::<C>; publish(bus, event).await?;
                    let other = Registry::new(); other.publish_async::<C>(event).await?;
                    if let Some(safe) = r.event() { bus.publish_required::<C>(safe).await?; }
                }''').encode())
            with self.subTest(imported=imported):
                self.assertEqual([(h['line'], h['rule']) for h in publication.diagnostics(source)],
                                 [(5, 'publish'), (6, 'publish_required'), (7, 'publish_async')])
                self.assertFalse(list(completion.diagnostics(source, Path('run.rt'))))

    def test_registry_lookalikes_and_wrong_receivers_are_not_producers(self):
        for imported in ('use other::Registry;', 'use dtf_serialization::Registry;', 'use crate::dtf_eventbus::registry::Registry;',
                         'use dtf_eventbus::registry::*; struct Registry;', 'struct Registry;',
                         'type Registry = Wrapper<dtf_eventbus::registry::Registry<V,E>>;'):
            source = Source((imported + '''
                use dtf_seedworks::{AggregateResult, EventBusProducer};
                struct Sender { bus: Registry }
                impl Sender {
                    async fn run(&self, bus: &Registry, r: &AggregateResult<V>, sync: &dyn EventBusProducer<V,E>) {
                        let _ = self.bus.publish::<C>(r.event().unwrap());
                        let _ = Registry::publish_async::<C>(bus, r.event().unwrap()).await;
                        let _ = bus.publish_required::<C>(r.event().unwrap());
                        let _ = sync.publish_async::<C>(r.event().unwrap());
                        let _ = sync.publish_required::<C>(r.event().unwrap()).await;
                    }
                }''').encode())
            with self.subTest(imported=imported):
                self.assertFalse(list(publication.diagnostics(source)))
                self.assertFalse(list(completion.diagnostics(source, Path('run.rt'))))

    def test_real_dispatch_package_with_all_services_gates(self):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(__main__.main(['--json', '--require-operations', str(field_ports.SRC.parents[1] / 'dispatch')]), 0)
        reports = json.loads(stdout.getvalue())
        self.assertEqual(len(reports), 7)
        self.assertTrue(any(r['operations'] for r in reports.values()))
        self.assertFalse(any(r['diagnostics'] or r['gaps'] for r in reports.values()))
        self.assertFalse(stderr.getvalue())


if __name__ == '__main__':
    unittest.main()
