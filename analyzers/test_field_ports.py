"""Exercise QG-111/112 on the same service fields accepted by QG-104."""

import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from parity import field_ports
from . import __main__, completion, publication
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
            ('QG112', 45, 42, 'publish_durable')])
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
