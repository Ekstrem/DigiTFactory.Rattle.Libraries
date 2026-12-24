"""Parser-only QG-112 cases, separate from the clients built by Rattle."""

import unittest

from .publication import diagnostics
from .syntax import Source


HEADER = '''use dtf_seedworks::{AggregateResult, DomainEvent, EventBusProducer};
fn send(bus: &mut dyn EventBusProducer<Scalar, ()>, result: &AggregateResult<Scalar>,
        fallback: &DomainEvent<Scalar>) {
'''


def scan(code):
    return list(diagnostics(Source(code.encode('utf-8'))))


def body(code):
    return scan(HEADER + code + '\n}')


class Publication(unittest.TestCase):
    def test_one_error_per_published_argument_with_byte_coordinates(self):
        prefix = '    /* отказ */ bus.publish('
        hits = body(prefix + '''result.event().unwrap());
    let e = result.event().expect("accepted");
    let _ = bus.publish_durable(
        e
    ).unwrap();''')
        self.assertEqual([(h['line'], h['column'], h['rule']) for h in hits], [
            (4, len(prefix.encode('utf-8')) + 1, 'publish'), (7, 9, 'publish_durable')])
        for hit in hits:
            self.assertEqual((hit['id'], hit['severity'], hit['operation']), ('QG112', 'error', 'send'))
            self.assertIn('match Some(event)', hit['message'])
            self.assertEqual(hit['help'], 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
                             '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/02-domainservices.md#qg-112')

    def test_forced_extractions_and_option_adapters(self):
        for expression in ('result.event().expect("accepted")', 'result.event().as_ref().expect("ok")',
                           'result.event().unwrap_or(fallback)', 'result.event().unwrap_or_else(|| fallback)',
                           'result.event().ok_or(Rejected).unwrap()', 'Option::unwrap(result.event())',
                           'unsafe { result.event().unwrap_unchecked() }'):
            with self.subTest(expression=expression):
                self.assertEqual(len(body(f'bus.publish({expression});')), 1)

    def test_immutable_aliases_before_and_after_extraction(self):
        hits = body('''let output = &mut *bus;
            let r = result;
            let option = r.event();
            output.publish(option.unwrap());
            let publishable: &DomainEvent<Scalar> = option.expect("ok");
            let alias = publishable;
            output.publish_durable(alias);''')
        self.assertEqual([h['rule'] for h in hits], ['publish', 'publish_durable'])

    def test_explicit_types_commit_and_bus_construction(self):
        hits = scan('''use dtf_seedworks::{AggregateResult as Decision, commit as save, EventBusProducer};
            use dtf_eventbus::InMemoryBus as Memory;
            fn send() {
                let mut bus = Memory::<Scalar, ()>::new();
                let r: Decision<Scalar> = unknown();
                bus.publish(r.event().unwrap());
                let result = save(old, new, checks, rules);
                bus.publish(result.event().expect("ok"));
                bus.publish(dtf_seedworks::commit::<Scalar>(a, b, c, d).event().unwrap());
            }''')
        self.assertEqual([h['operation'] for h in hits], ['send'] * 3)

    def test_bound_receivers(self):
        for signature in ('fn send<B: Producer<Scalar, ()> + ?Sized>(bus: &mut B, r: &R)',
                          'fn send<B>(bus: &mut B, r: &R) where B: Send + Producer<Scalar, ()>',
                          'fn send(bus: &mut impl Producer<Scalar, ()>, r: &R)',
                          'fn send(bus: &mut dtf_eventbus::InMemoryBus<\'_, Scalar, ()>, r: &R)'):
            with self.subTest(signature=signature):
                hits = scan('''use dtf_seedworks::EventBusProducer as Producer;
                    type R = dtf_seedworks::AggregateResult<Scalar>;
                    ''' + signature + ' { bus.publish_durable(r.event().unwrap()); }')
                self.assertEqual([h['rule'] for h in hits], ['publish_durable'])

    def test_ufcs_selects_the_second_argument_and_preserves_qualified_owner(self):
        hits = scan('''mod domain {
            use dtf_seedworks::*;
            impl Sender {
                fn send<B: EventBusProducer<Scalar, ()>>(b: &mut B, r: &AggregateResult<Scalar>) {
                    EventBusProducer::publish(b,
                        r.event().unwrap());
                    <B as dtf_seedworks::EventBusProducer<Scalar, ()>>::publish_durable(b,
                        AggregateResult::event(r).expect("ok"));
                }
            }
        }''')
        self.assertEqual([(h['operation'], h['line'], h['column'], h['rule']) for h in hits], [
            ('domain::Sender::send', 6, 25, 'publish'), ('domain::Sender::send', 8, 25, 'publish_durable')])

    def test_method_references_and_typed_local_closures(self):
        hits = body('''let property = AggregateResult::<Scalar>::event;
            bus.publish(property(result).unwrap());
            let property = |r: &AggregateResult<Scalar>| r.event().unwrap();
            bus.publish(property(result));
            let read = |r: &AggregateResult<Scalar>| { r.event() };
            bus.publish_durable(read(result).expect("accepted"));''')
        self.assertEqual([h['line'] for h in hits], [5, 7, 9])

    def test_checked_branches_and_typed_events_do_not_use_a_shadowed_initializer(self):
        self.assertFalse(body('''let event = result.event().unwrap();
            if let Some(event) = result.event() { bus.publish(event); }
            match result.event() { Some(event) => { bus.publish_durable(event); }, None => () }
            let Some(event) = result.event() else { return; };
            bus.publish(event);
            bus.publish(fallback);
            bus.publish(result.event()?);
            bus.publish_durable(result.event().ok_or(Rejected)?);'''))

    def test_selecting_by_name_is_not_enough_without_forced_publication(self):
        self.assertFalse(body('''let read = match name { "Event" => || result.event(), _ => return };
            if let Some(event) = read() { bus.publish(event); }
            let unrelated = match name { "Event" => || other.event(), _ => return };
            bus.publish(unrelated().unwrap());'''))
        self.assertEqual(len(body('''let read = match name { "Alias" => || result.event(), _ => return };
            bus.publish(read().unwrap());''')), 1)

    def test_no_forced_event_flows_to_a_known_producer(self):
        self.assertFalse(body('''// bus.publish(result.event().unwrap());
            let s = "bus.publish_durable(result.event().unwrap())";
            audit(result.event().unwrap());
            bus.other(result.event().unwrap());
            bus.publish(result.event()); // compiler rejects the Option itself
            bus.publish_durable(fallback).expect("write");
            bus.publish(other::commit(a, b, c, d).event().unwrap());
            bus.publish(other::AggregateResult::event(result).unwrap());
            other::EventBusProducer::publish(bus, result.event().unwrap());
            { let bus = another(); bus.publish(result.event().unwrap()); }
            { let result = another(); bus.publish(result.event().unwrap()); }
            let property = |r: &other::AggregateResult<Scalar>| r.event().unwrap();
            bus.publish(property(result));'''))

    def test_same_spelling_does_not_identify_a_library_type(self):
        for types in ('use other::EventBusProducer; use dtf_seedworks::AggregateResult;',
                      'use dtf_seedworks::EventBusProducer; use other::AggregateResult;',
                      'use dtf_seedworks::*; struct AggregateResult;',
                      'use dtf_seedworks::*; trait EventBusProducer {}', ''):
            with self.subTest(types=types):
                self.assertFalse(scan(types + '''
                    fn send(bus: &mut dyn EventBusProducer<Scalar, ()>, r: &AggregateResult<Scalar>) {
                        bus.publish(r.event().unwrap());
                    }'''))

    def test_local_types_and_reassignments_do_not_inherit_the_outer_origin(self):
        self.assertFalse(body('''{
                struct AggregateResult;
                let other: AggregateResult = load();
                bus.publish(other.event().unwrap());
            }
            let mut event = result.event().unwrap();
            event = fallback;
            bus.publish(event);'''))

    def test_cast_and_local_commit_alias_do_not_hide_the_extraction(self):
        hits = body('''let save = dtf_seedworks::commit;
            let r = save(old, next, command, state);
            let e = r.event().unwrap() as &DomainEvent<Scalar>;
            bus.publish(e);''')
        self.assertEqual([(h['line'], h['rule']) for h in hits], [(7, 'publish')])

    def test_type_arguments_are_not_bounds_and_imports_do_not_leak_into_modules(self):
        self.assertFalse(scan('''use dtf_seedworks::*;
            fn send<B: Other<EventBusProducer<Scalar, ()>>>(bus: &mut B, r: &AggregateResult<Scalar>) {
                bus.publish(r.event().unwrap());
            }
            mod local {
                fn send(bus: &mut dyn EventBusProducer<Scalar, ()>, r: &AggregateResult<Scalar>) {
                    bus.publish(r.event().unwrap());
                }
            }'''))


if __name__ == '__main__':
    unittest.main()
