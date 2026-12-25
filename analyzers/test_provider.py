"""Independent provider profile, completion controls and substitutions on the actual Journal client."""

import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from parity.providers import SRC, ENTRIES, inventory
from . import __main__, provider


JOURNAL = SRC.parent / 'identity/BC-Journal/src/Journal.DomainServices/provider.rt'
ENTRY = 'submit=Record:record:expected'
DOMAIN, CONTRACTS = 'journal_domain', 'journal_contracts'


class ProviderTests(unittest.TestCase):
    def cli(self, file, entries, status, *, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        args = [str(file), '--domain-crate', DOMAIN, '--contracts-crate', CONTRACTS]
        for entry in entries:
            args.extend(['--entry', entry])
        with redirect_stdout(out), redirect_stderr(err):
            code = provider.main([*args, '--json'] if as_json else args)
        self.assertEqual(code, status, (out.getvalue(), err.getvalue()))
        if code == 2:
            self.assertTrue(err.getvalue())
            self.assertEqual(out.getvalue(), '')
            return None
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def changed(self, original, replacement, expected):
        code = JOURNAL.read_text(encoding='utf-8')
        self.assertIn(original, code)
        with self.subTest(change=replacement), patch.object(Path, 'read_bytes', return_value=code.replace(
                original, replacement).encode()):
            report = self.cli(JOURNAL, [ENTRY], 1 if expected else 0)
            self.assertEqual([x['id'] for x in report['diagnostics']], expected)
            self.assertEqual(len(report['providers']), int(not expected))

    def test_journal_requires_exact_request_operation_and_version_policy(self):
        row = self.cli(JOURNAL, [ENTRY], 0)
        self.assertEqual(row['providers'], [{'entry': 'submit', 'request': 'Record', 'operation': 'record',
                                             'version': 'expected'}])
        self.assertEqual(row['diagnostics'], [])
        for part, wrong, gate in [('Record', 'Other', '109'), ('record:', 'wrong:', '101'), ('expected', 'latest', '102')]:
            issue, = self.cli(JOURNAL, [ENTRY.replace(part, wrong)], 1)['diagnostics']
            self.assertEqual(issue['id'], 'QG' + gate)
        self.assertIn('provider syntax passed (1 entries)', self.cli(JOURNAL, [ENTRY], 0, as_json=False))

    def test_all_buildable_clients_have_the_expected_diagnostics(self):
        clients = inventory()
        self.assertEqual(Counter(row[1] for row in clients.values()), {'допуск': 5, 'отказ': 13, 'предупреждение': 2})
        entries = ['provider_' + key + '=Record:record:' + ('latest' if key == 'latest' else 'expected') for key in ENTRIES]
        file = SRC / 'entries.rt'
        result = self.cli(file, entries, 1)
        self.assertEqual([x['entry'] for x in result['providers']], ['provider_expected', 'provider_latest', 'provider_qualified'])
        actual = [(d['entry'], d['id'], d['line'], d['column']) for d in result['diagnostics']]
        self.assertEqual(actual, sorted((name, 'QG' + gates[0], int(origin.split('#L')[-1]), 8)
                                        for name, (gates, kind, origin) in clients.items()
                                        if kind == 'отказ' and 'entries.rt' in origin))
        self.assertEqual(len(actual), 12)
        rendered = self.cli(file, entries, 1, as_json=False)
        for row in result['diagnostics']:
            self.assertEqual(row['severity'], 'error')
            self.assertTrue(row['help_uri'].endswith('/02-domainservices.md#qg-' + row['id'][2:]))
            self.assertIn(row['formatted'] + ' (' + row['help'] + ')', rendered)

    def test_admission_completion_and_blocking_are_distinct(self):
        for suite, expected in (
                ('services', [('QG110', 'admission', 16, 15), ('QG110', 'completion', 22, 23)]),
                ('resilience', [('QG612', None, 30, 13)])):
            self.assertFalse(__main__.inspect_file(SRC / 'entries.rt', suite)['diagnostics'])
            rows = __main__.inspect_file(SRC / 'delivery.rt', suite)['diagnostics']
            self.assertEqual([(r['id'], r.get('discarded'), r['line'], r['column']) for r in rows], expected)

    def test_local_imports_do_not_prove_external_delegation(self):
        self.changed('use journal_domain', 'use self::journal_domain', ['QG101'])
        self.changed('use journal_contracts', 'use crate::journal_contracts', ['QG109'])
        self.changed('AggregateProvider::new', 'other::AggregateProvider::new', ['QG105'])
        self.changed('dyn ModelRepository', 'dyn other::ModelRepository', ['QG109'])
        self.changed('CommandQueue<Field', 'other::CommandQueue<Field', ['QG109'])
        self.changed('Version::Expected', 'crate::dtf_seedworks::Version::Expected', ['QG102'])

    def test_extra_control_flow_is_not_an_initialization_or_delegation_witness(self):
        self.changed('let provider =', 'if flag { return fallback(); } let provider =', ['QG101'])
        self.changed('let provider =', 'let mut provider =', ['QG101'])
        self.changed('provider.execute', 'other.execute', ['QG101'])
        self.changed('record(old, metadata, input.amount)', 'wrap(record(old, metadata, input.amount))', ['QG101'])
        self.changed('record(old, metadata, input.amount)', 'record(old, metadata, changed(input.amount))', ['QG101'])
        self.changed('record(old, metadata', 'record(another, metadata', ['QG101'])
        self.changed('pub fn submit', 'pub async fn submit', ['QG101'])
        self.changed('Completion<Field', 'Receipt<Field', ['QG101'])

    def test_fresh_load_and_substitute_registration_do_not_count(self):
        self.changed('new(queue, repo, listener)', 'new(queue, fake(), listener)', ['QG109'])
        self.changed('new(queue, repo, listener)', 'new(queue, repo, &mut |_| {})', ['QG105'])
        self.changed('new(queue, repo, listener)', 'new(queue, repo, other)', ['QG105'])
        self.changed('FnMut(&AggregateResult', 'FnMut(&OtherResult', ['QG105'])
        self.changed('input.id, Version', 'input.other, Version', ['QG102'])
        self.changed('input.expected)', 'metadata.version)', ['QG102'])
        self.changed('ct, |old|', '&Cancellation::new(), |old|', ['QG102'])

    def test_renaming_locals_does_not_change_the_contract(self):
        for original, replacement in [('listener', 'observe'), ('provider', 'ready'), ('input', 'command'),
                                      ('old', 'before'), ('repo', 'storage')]:
            self.changed(original, replacement, [])

    def test_one_missing_or_extra_command_stops_acceptance(self):
        report = self.cli(JOURNAL, [ENTRY, 'other=Record:record:latest'], 1)
        self.assertEqual([(d['entry'], d['id']) for d in report['diagnostics']], [('other', 'QG101')])
        report = self.cli(JOURNAL, ['other=Record:record:latest'], 1)
        self.assertEqual([d['entry'] for d in report['diagnostics']], ['other', 'submit'])
        self.changed('pub fn submit', 'pub(crate) fn submit', ['QG101'])

    def test_unsupported_sources_are_not_silent_successes(self):
        self.cli(JOURNAL.parent, [ENTRY], 2)
        self.cli(JOURNAL, [ENTRY, ENTRY], 2)
        self.cli(JOURNAL, ['submit=Record:record:any'], 2)
        original = JOURNAL.read_bytes()
        for data in (b'', b'fn incomplete(', b'// <auto-generated />\n' + original, original + original,
                     b'mod other;\n' + original, b'create_provider!();', b'#[cfg(test)]\npub fn submit(){}',
                     original.replace(b'let provider', b'#[cfg(real)] let provider'),
                     original.replace(b'<E: Send', b'<AggregateProvider, E: Send'),
                     original.replace(b'let provider', b'use other::thing; let provider'),
                     original.replace(b'let provider', b'run!(); let provider'),
                     original + b'pub use other::entry;', original + b'use other::*;',
                     original + b'fn hidden() {}', original + b'use crate::evil as dtf_eventbus;',
                     original + b'use another::record;', original + b'use other::FnMut;'):
            with self.subTest(source=data[:20]), patch.object(Path, 'read_bytes', return_value=data):
                self.cli(JOURNAL, [ENTRY], 2)

    def test_domain_and_contracts_must_be_distinct_external_crates(self):
        for domain, dto in [('crate', CONTRACTS), (DOMAIN, DOMAIN), ('dtf_seedworks', CONTRACTS),
                            ('journal::domain', CONTRACTS), (DOMAIN, 'dtf_eventbus')]:
            with self.assertRaises(ValueError):
                provider.analyze(JOURNAL, domain, dto, [ENTRY])

    def test_provider_is_not_any_method_named_execute(self):
        for typ, args, expected in [('dtf_eventbus::AggregateProvider', 'a,b,c,d', ['admission']),
                                    ('dtf_eventbus::AggregateProvider', 'a,b,c,d,e', []),
                                    ('dtf_eventbus::CommandQueue', 'a,b,c,d', []),
                                    ('local::AggregateProvider', 'a,b,c,d', [])]:
            code = f'fn run(p: {typ}) {{ let _ = p.execute({args}); }}'
            with self.subTest(typ=typ, args=args), patch.object(Path, 'read_bytes', return_value=code.encode()):
                rows = __main__.inspect_file(Path('service.rt'), 'services')['diagnostics']
                self.assertEqual([issue['discarded'] for issue in rows], expected)
