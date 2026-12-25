"""Verify the explicit module graph and guard both sides of the decorator exception."""

import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from parity.notifiers import SRC, inventory
from . import __main__, construction, domain_types, notifiers
from .syntax import Source


def scan(files):
    sources = {Path(file): Source(code.encode()) for file, code in files.items()}
    notices = notifiers.scan(sources)
    types = domain_types.scan(sources)
    return {file.as_posix(): (notices[file], list(construction.diagnostics(
        source, False, set(), types[file], notices[file]))) for file, source in sources.items()}


def inspect(code):
    info, domain = scan({'service.rt': code})['service.rt']
    return [d['id'] for d in info.diagnostics + domain]


class Clients(unittest.TestCase):
    def cli(self, suite, *files, expected=1, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = __main__.main(['--suite', suite, *(['--json'] if as_json else []), *map(str, files or [SRC])])
        self.assertEqual((code, err.getvalue()), (expected, ''))
        if not as_json:
            return out.getvalue()
        report = json.loads(out.getvalue())
        self.assertFalse(any(row['gaps'] for row in report.values()))
        return {Path(file).name: row['diagnostics'] for file, row in report.items()}

    def test_exact_errors_for_services_domain_and_combined_scans(self):
        shape = [(line, col, prefix + 'Notifier') for line, col, prefix in (
            (2, 8, ''), (7, 12, 'port_only::'), (16, 12, 'aggregate_only::'), (28, 12, 'foreign::'),
            (42, 12, 'suffix::'))]
        methods = [(27, 8, 'Notifier::unobserved'), (31, 8, 'Notifier::reversed'), (36, 8, 'Notifier::stored'),
                   (41, 8, 'Notifier::other_method'), (46, 8, 'Notifier::duplicate'), (52, 8, 'Notifier::synthetic'),
                   (70, 12, 'shadow::Notifier::apply')]
        domain = [(28, 9, 'Notifier::unobserved'), (33, 9, 'Notifier::reversed'), (38, 9, 'Notifier::stored'),
                  (43, 9, 'Notifier::other_method'), (49, 9, 'Notifier::duplicate'), (72, 13, 'shadow::Notifier::apply')]
        for suite in ('domain', 'services', 'all'):
            expected = []
            if suite != 'domain':
                for module, rows in [('incomplete', shape), ('changed', methods)]:
                    expected.extend((module + '.rt', line, col, 'QG103', module + '::' + name) for line, col, name in rows)
            if suite != 'services':
                expected.extend(('changed.rt', line, col, gate, name) for line, col, name in domain
                                for gate in ('QG017', 'QG023'))
            report = self.cli(suite)
            self.assertEqual(len(report), 8)
            self.assertEqual(sorted(expected), sorted((file, d['line'], d['column'], d['id'], d['operation'])
                                                      for file, rows in report.items() for d in rows))
            text = self.cli(suite, as_json=False)
            for file, rows in report.items():
                for d in rows:
                    self.assertEqual(d['severity'], 'error')
                    self.assertIn(f"{file}:{d['line']}:{d['column']}: error {d['id']}:", text)
                    self.assertIn(d['formatted'] + ' (' + d['help'] + ')', text)
                    if d['id'] == 'QG103':
                        self.assertEqual(d['rule'], 'Notifier')
                        self.assertTrue(d['help_uri'].endswith('/02-domainservices.md#qg-103'))

    def test_inventory_and_actual_witnesses_are_in_one_to_one_correspondence(self):
        clients = inventory()
        self.assertEqual(Counter(row[1] for row in clients.values()), {'допуск': 5, 'отказ': 12})
        report = self.cli('all')
        for name, (gates, kind, link) in clients.items():
            file, line = link.split('#L')
            hits = [d for d in report[Path(file).name] if d['line'] == int(line)]
            if kind == 'отказ':
                self.assertEqual([d['id'] for d in hits], ['QG103'], name)
                op = hits[0]['operation'].removeprefix('changed::')
                self.assertCountEqual([d['id'][2:] for d in report[Path(file).name]
                                       if d['operation'].removeprefix('changed::') == op], gates, name)
            else:
                self.assertFalse(hits, name)
        parsed = scan({p.name: p.read_text(encoding='utf-8') for p in SRC.glob('*.rt')})
        self.assertEqual(sorted((file, expr.start_point.row + 1) for file, (info, _) in parsed.items()
                                for expr in info.delegated), [('accepted.rt', 13), ('accepted.rt', 30), ('relay.rt', 9)])

    def test_scanning_only_the_type_does_not_read_siblings_or_assume_ports(self):
        files = [SRC / name for name in ('Notifier.rt', 'relay.rt', 'subscription.rt', 'aliases.rt', 'lib.rt')]
        self.cli('all', *reversed(files), expected=0)
        for removed in files[1:]:
            with self.subTest(removed=removed.name):
                report = self.cli('services', *(p for p in files if p != removed))
                issue, = report['Notifier.rt']
                self.assertEqual((issue['id'], issue['line']), ('QG103', 4))


class Scope(unittest.TestCase):
    MODULE = '''use dtf_seedworks::{ResultNotifier as Events, AggregateResult as Result};
        struct Notifier;
        impl Events for Notifier {}
        impl LedgerAggregate for Notifier {
            fn change(&mut self, a: P, b: P) -> Result<T> {
                let outcome = self.inner.change(a,b);
                self.observers().observe(outcome)
            }
        }'''

    def test_aggregate_alias_and_independent_local_and_external_name_paths(self):
        self.assertFalse(inspect(self.MODULE))
        self.assertFalse(inspect(self.MODULE.replace('LedgerAggregate', 'crate::LedgerAggregate')))
        self.assertFalse(inspect('use crate::LedgerAggregate::LedgerAggregate;' + self.MODULE))
        for fake in ('crate::dtf_seedworks', 'other', 'super::dtf_seedworks'):
            code = self.MODULE.replace('use dtf_seedworks::{ResultNotifier as Events, AggregateResult as Result};',
                                       f'use {fake}::ResultNotifier as Events; use dtf_seedworks::AggregateResult as Result;')
            self.assertEqual(inspect(code), ['QG103', 'QG017', 'QG023'], fake)

    def test_only_a_direct_observation_of_the_delegated_call_may_replace_commit(self):
        for before, after in [('(a,b)', '(b,a)'), ('(a,b)', '(a,a)'), ('(a,b)', '(a,f(b))'),
                              ('self.inner.change', 'self.proxy.change'), ('self.inner.change', 'self.inner.other'),
                              ('let outcome', 'let mut outcome'), ('let outcome', 'callback(); let outcome'),
                              ('observe(outcome)', 'observe(other)'), ('observe(outcome)', 'observe(wrap(outcome))'),
                              ('self.observers()', 'self.other()'), ('self.observers()', 'other.observers()'),
                              ('self.observers()', 'if enabled { return stored; } self.observers()')]:
            with self.subTest(change=after):
                self.assertIn(before, self.MODULE)
                hits = inspect(self.MODULE.replace(before, after))
                self.assertEqual(hits[:3], ['QG103', 'QG017', 'QG023'])

    def test_supertraits_count_for_ports_not_unrelated_generic_bounds(self):
        prefix = 'use dtf_seedworks::ResultNotifier; struct Notifier; impl Combined for Notifier {} '
        for clause in (': LedgerAggregate + ResultNotifier', ' where Self: LedgerAggregate + ResultNotifier'):
            self.assertFalse(inspect(prefix + 'trait Combined' + clause + ' {}'))
        self.assertEqual(inspect(prefix + 'trait Combined<T>: LedgerAggregate where T: ResultNotifier {}'), ['QG103'])
        self.assertEqual(inspect(prefix + 'trait Combined: ResultNotifier {}'), ['QG103'])

    def test_no_borrowing_a_port_from_an_unrelated_module_or_another_crate(self):
        for files in [
                {'a.rt': 'struct Notifier; impl LedgerAggregate for Notifier {}',
                 'b.rt': 'struct Notifier; impl dtf_seedworks::ResultNotifier for Notifier {}'},
                {'lib.rt': 'mod a; mod b;', 'a.rt': 'struct Notifier; impl LedgerAggregate for Notifier {}',
                 'b.rt': 'struct Notifier; impl dtf_seedworks::ResultNotifier for Notifier {}'}]:
            actual = sorted((file, d['id']) for file, (info, _) in scan(files).items() for d in info.diagnostics)
            self.assertEqual(actual, [('a.rt', 'QG103'), ('b.rt', 'QG103')])

    def test_generated_declarations_do_not_lend_an_implementation_to_product_code(self):
        files = {'lib.rt': 'mod checks; struct Notifier; impl LedgerAggregate for Notifier {}',
                 'checks.rt': 'impl dtf_seedworks::ResultNotifier for super::Notifier {}'}
        self.assertFalse(scan(files)['lib.rt'][0].diagnostics)
        files['checks.rt'] = '// <auto-generated />\n' + files['checks.rt']
        self.assertEqual([d['id'] for d in scan(files)['lib.rt'][0].diagnostics], ['QG103'])

    def test_provenance_of_split_implementation_is_checked_after_reexport(self):
        files = {f.name: f.read_text(encoding='utf-8') for f in SRC.glob('*.rt')}
        for token, change in [('dtf_seedworks::ResultNotifier', 'other::ResultNotifier'),
                              ("= Local<'a>", "= LocalCopy<'a>")]:
            mutated = {**files, 'aliases.rt': files['aliases.rt'].replace(token, change)}
            result = scan(mutated)
            self.assertEqual([d['id'] for d in result['Notifier.rt'][0].diagnostics], ['QG103'])
            self.assertEqual([d['id'] for d in result['relay.rt'][1]], ['QG017', 'QG023'])

    def test_impl_of_a_reference_or_generic_parameter_is_not_a_port_on_the_owner(self):
        head = 'struct Notifier; impl LedgerAggregate for Notifier {} '
        for tail in ('impl dtf_seedworks::ResultNotifier for &Notifier {}',
                     'impl<Notifier> dtf_seedworks::ResultNotifier for Notifier {}',
                     'type Alias = Box<Notifier>; impl dtf_seedworks::ResultNotifier for Alias {}'):
            self.assertEqual(inspect(head + tail), ['QG103'])

    def test_competing_declarations_are_incomplete_not_a_passing_port(self):
        with self.assertRaisesRegex(ValueError, 'ambiguous notifier declaration'):
            notifiers.single(Source(b'struct Notifier; struct Notifier;'))
