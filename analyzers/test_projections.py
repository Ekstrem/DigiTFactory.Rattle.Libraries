import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout

from parity import projections as clients
from . import projections


LIVE = clients.ROOT.parents[2] / 'postgres/src/live_projection.rt'
ROLE = 'CountsEventHandler'
VALUE = 'dtf_serialization::Scalar'
ERROR = 'dtf_postgres::Error'
FLAGS = [str(LIVE), '--context', 'Counts', '--handler', ROLE, '--value', VALUE, '--error', ERROR]


class ProjectionRoles(unittest.TestCase):
    def cli(self, flags):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = projections.main(flags)
            except SystemExit as exc:
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def edit(self, before, after):
        body = LIVE.read_text(encoding='utf-8')
        self.assertEqual(body.count(before), 1)
        return projections.analyze(body.replace(before, after).encode(), 'Counts', VALUE, ERROR, [ROLE])

    def test_clients(self):
        inventory = clients.inventory()
        handlers = clients.GOOD + clients.BAD
        flags = [str(clients.ROOT), '--context', 'Local', '--value', VALUE, '--error', 'dtf_serialization::Error']
        rc, out, err = self.cli(flags + [s for h in handlers for s in ('--handler', h)] + ['--json'])
        self.assertEqual((rc, err), (1, ''))
        result = json.loads(out)
        self.assertEqual(result['handlers'], list(handlers))
        self.assertEqual([d['handler'] for d in result['diagnostics']], list(clients.BAD))
        for d in result['diagnostics']:
            self.assertEqual(inventory['projection_' + d['handler']], (('304',), 'отказ', f"projections/cases.rt#L{d['line']}"))
            self.assertEqual((d['id'], d['severity'], d['column']), ('QG304', 'error', 12))
            self.assertTrue(d['help_uri'].endswith('/04-storage.md#qg-304'))
            self.assertTrue(d['formatted'].endswith(' | QG: ' + d['help_uri']))

    def test_live_and_roles(self):
        self.assertEqual(self.cli(FLAGS), (0, 'Projection roles OK: 1 in Counts\n', ''))
        for source, replaced in [('impl DomainEventHandler', '// impl DomainEventHandler'),
                                 ('impl DomainEventHandler', 'impl crate::dtf_seedworks::DomainEventHandler'),
                                 ('impl EventObserver', 'impl other::EventObserver'),
                                 ('impl BoundedContext', 'impl self::BoundedContext'),
                                 ('impl DomainEventHandler<Counts>', 'impl DomainEventHandler<&Counts>'),
                                 ('impl DomainEventHandler<Counts>', 'impl DomainEventHandler<other::Counts>'),
                                 ('impl EventObserver<Scalar, Error>', 'impl EventObserver<Scalar, String>')]:
            with self.subTest(change=replaced):
                self.assertEqual([d['handler'] for d in self.edit(source, replaced)], [ROLE])

    def test_receiver_and_arguments(self):
        for old, new in [('fn on_next', 'fn notify'), ('&mut self, event:', '&self, event:'),
                         ('&mut self, event:', '&mut self, bogus: i32, event:'),
                         ('event: &DomainEvent<Scalar>) -> Result', 'event: &mut DomainEvent<Scalar>) -> Result'),
                         ('event: &DomainEvent<Scalar>) -> Result', 'event: &DomainEvent<Counts>) -> Result'),
                         ('event: &DomainEvent<Scalar>) -> Result', 'event: &other::DomainEvent<Scalar>) -> Result')]:
            with self.subTest(change=new):
                self.assertEqual(len(self.edit(old, new)), 1)

    def test_ambiguity_fails_closed(self):
        for extra in ('struct ExtraEventHandler;', 'struct ExtraEventConsumer;', 'mod dtf_seedworks {}',
                      'use dtf_seedworks::*;', 'use other::EventObserver;', 'use local as dtf_seedworks;',
                      'type Other = Counts;', 'fn extra() { struct Nested; }', '#[cfg(test)]', 'generate!();'):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.edit('struct Counts;', extra + '\nstruct Counts;')

    def test_wrong_bus_and_missing_manifest(self):
        rc, out, err = self.cli(FLAGS[:-1] + ['dtf_serialization::Error'])
        self.assertEqual((rc, err), (1, ''))
        self.assertIn('error QG304:', out)
        for flags in [FLAGS[0:3], FLAGS + ['--handler', ROLE], FLAGS + ['--value', VALUE],
                      FLAGS + ['--handler', 'Absent'], FLAGS + ['--handler', 'Counts']]:
            self.assertEqual(self.cli(flags)[0], 2)
