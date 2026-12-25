"""Check real handler bindings, compiled counterexamples and supported syntax boundaries."""

import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from parity.application import COMMANDS, EXCEPTIONS, QUERIES, SRC, inventory
from . import application


FILE = SRC.parent / 'identity/BC-Journal/src/Journal.Application/handlers.rt'
SERVICES, CONTRACTS = 'journal_services', 'journal_contracts'
BINDING = '=Record:JournalProvider:record'
ARGS = ['--command', 'record' + BINDING, '--query', 'query']


class Handlers(unittest.TestCase):
    def cli(self, status, args=ARGS, file=FILE, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        cmd = [str(file), '--services-crate', SERVICES, '--contracts-crate', CONTRACTS, *args]
        with redirect_stdout(out), redirect_stderr(err):
            result = application.main(cmd + (['--json'] if as_json else []))
        self.assertEqual(result, status, (out.getvalue(), err.getvalue()))
        if status == 2:
            self.assertTrue(err.getvalue())
            self.assertFalse(out.getvalue())
            return None
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def replace(self, old, new, *expected):
        text = FILE.read_text(encoding='utf-8')
        self.assertEqual(text.count(old), 1, old)
        with self.subTest(new=new), patch.object(Path, 'read_bytes', return_value=text.replace(old, new).encode()):
            report = self.cli(1 if expected else 0)
            self.assertEqual([d['id'] for d in report['diagnostics']], ['QG' + n for n in expected])
            self.assertEqual(len(report['handlers']), 2 - int(bool(expected)))

    def test_journal_inventory_and_external_port(self):
        self.assertEqual(self.cli(0)['handlers'], [
            {'entry': 'query', 'role': 'query', 'binding': []},
            {'entry': 'record', 'role': 'command', 'binding': ['Record', 'JournalProvider', 'record']}])
        self.assertIn('Application handler syntax passed (2 entries)', self.cli(0, as_json=False))
        for prefix in ('crate::', 'self::', 'super::', 'another::'):
            self.replace('use journal_services', 'use ' + prefix + 'journal_services', '210')
            self.replace('use journal_contracts', 'use ' + prefix + 'journal_contracts', '202')
        self.replace('use journal_services::', 'use journal_services as ports; use ports::')

    def test_full_compiled_inventory_including_same_site_and_warning(self):
        clients = inventory()
        self.assertEqual(Counter(k for _, k, _ in clients.values()), {'допуск': 6, 'отказ': 22, 'предупреждение': 1})
        args = []
        for group, flag, suffix in ((COMMANDS, '--command', BINDING), (QUERIES, '--query', ''),
                                    (EXCEPTIONS, '--no-aggregate', '=cache_only')):
            for name in group:
                args.extend((flag, 'handler_' + name + suffix))
        file = SRC / 'handlers.rt'
        actual = self.cli(1, args, file)
        passed = {key for key, (_, kind, _) in clients.items() if kind != 'отказ'}
        self.assertEqual([h['entry'] for h in actual['handlers']], sorted(passed))
        wanted = []
        for key, (numbers, kind, link) in sorted(clients.items()):
            line = int(link.split('#L')[-1])
            for code in (() if kind == 'допуск' else ('210W',) if kind == 'предупреждение' else numbers):
                wanted.append((key, 'QG' + code, line, 14 if key == 'handler_blocked' else 8))
        self.assertEqual([(d['entry'], d['id'], d['line'], d['column']) for d in actual['diagnostics']], wanted)
        self.assertEqual(len(wanted), 27)
        rendered = self.cli(1, args, file, False)
        for d in actual['diagnostics']:
            self.assertIn(d['severity'] + ' ' + d['id'] + ': ' + d['formatted'] + ' (' + d['help'] + ')', rendered)
            self.assertTrue(d['help_uri'].endswith('/03-application.md#qg-' + d['id'][2:5]))
            self.assertEqual(d['severity'], 'warning' if d['id'] == 'QG210W' else 'error')

    def test_command_list_is_independent_and_roles_are_exclusive(self):
        for before, after, code in [('JournalProvider', 'OtherProvider', '210'), ('Record', 'Write', '202'),
                                    (':record', ':other', '202')]:
            row, = self.cli(1, ['--command', ARGS[1].replace(before, after), *ARGS[2:]])['diagnostics']
            self.assertEqual((row['entry'], row['id']), ('record', 'QG' + code))
        for args in ([], ARGS * 2, ARGS + ['--query', 'record'], ARGS + ['--no-aggregate', 'record=override'],
                     ['--command', 'record=Record'], ['--no-aggregate', 'x='], ['--query', 'nested::call']):
            self.cli(2, args)
        self.assertEqual([i['id'] for i in self.cli(1, ARGS[:2])['diagnostics']], ['QG202', 'QG212'])
        self.assertEqual([i['id'] for i in self.cli(1, ARGS[2:])['diagnostics']], ['QG202', 'QG211'])
        self.replace('pub fn record', 'pub(crate) fn record', '202')
        self.replace('pub fn query', 'fn query', '204')
        self.assertEqual([i['id'] for i in self.cli(1, ARGS + ['--query', 'missing'])['diagnostics']], ['QG204'])

    def test_must_return_the_receipt_of_the_injected_provider(self):
        for before, after in [('pending.wait()', 'Ok(other.wait()?)'), ('pending.wait()', 'other.wait()'),
                              ('let pending', 'let mut pending'), ('let pending', 'return Err(e); let pending'),
                              ('let pending', 'let pending: Other = fake(); let pending'),
                              ('provider.record', 'other.record'), ('provider.record', 'provider.reset'),
                              ('input, metadata, ct)?', 'input, metadata, ct).expect("ok")'),
                              ('input, metadata, ct)?', 'metadata, input, ct)?'), ('Receipt<Field>', 'Other<Field>'),
                              ('DeliveryError<E>', 'Error<E>'), ('metadata: Command', 'metadata: Another'),
                              ('pending.wait()', 'pending.wait().map_err(hide)')]:
            self.replace(before, after, '202')
        self.replace('provider.record(', 'JournalProvider::record(provider, ')
        self.replace('provider.record(', 'foreign::JournalProvider::record(provider, ', '202')

    def test_domain_checks_and_read_port_are_run_on_the_actual_entries(self):
        self.replace('let pending =', 'if input.amount > 12 { return Err(error); } let pending =', '202', '203')
        self.replace('let pending =', 'dtf_seedworks::legacy::validate_command(a,b,rules); let pending =', '202', '203')
        self.replace('let pending =', 'dtf_seedworks::legacy::ModelOperation::new(None).handle(m,c,s); let pending =',
                     '202', '203')
        self.replace('let pending =', 'let _x = dtf_seedworks::Model::empty(input.id); let pending =', '202', '213')
        self.replace('view.get(id, ct)', 'view.get(id, &Cancellation::new())', '204')
        self.replace('view.get(id, ct)', 'unrelated.get(id, ct)', '204')
        self.replace('view.get(id, ct)', 'view.get(id, ct).map_err(other)', '204')
        self.replace('view: &mut', 'p: JournalProvider, view: &mut', '211')

    def test_crud_dependencies_in_application_entries(self):
        self.replace('view: &mut', 'db: &mut dyn dtf_seedworks::Transaction<E>, view: &mut', '204')
        self.replace('view: &mut', 'db: &mut dyn other::Transaction<E>, view: &mut')
        self.replace('R: ModelRepository<Field, E>', 'R: dtf_seedworks::QueryRepository<C,V,M,E>', '212')
        # A no-aggregate exception is only for local actions, not a route to direct persistence.
        local = b'pub fn refresh<E>(db: &mut dyn dtf_seedworks::UnitOfWork<C,V,M,E>) {}'
        with patch.object(Path, 'read_bytes', return_value=local):
            self.assertEqual([d['id'] for d in self.cli(1, ['--no-aggregate', 'refresh=cache_only'])['diagnostics']],
                             ['QG210'])

    def test_no_aggregate_is_explicit_local_only_and_non_fatal(self):
        args = ['--no-aggregate', 'refresh=local_cache']
        local = b'pub fn refresh(cache: &mut bool) { *cache = false; }'
        with patch.object(Path, 'read_bytes', return_value=local):
            row, = self.cli(0, args)['diagnostics']
            self.assertEqual((row['id'], row['severity']), ('QG210W', 'warning'))
            self.assertIn('local_cache', row['message'])
            self.assertEqual(self.cli(1, ['--command', 'refresh' + BINDING])['diagnostics'][0]['id'], 'QG210')
        for body in ('other::save();', 'journal_services::submit();', 'port.apply();'):
            with patch.object(Path, 'read_bytes', return_value=f'pub fn refresh() {{ {body} }}'.encode()):
                self.assertEqual([d['id'] for d in self.cli(1, args)['diagnostics']], ['QG210'])

    def test_invalid_module_is_never_an_empty_pass(self):
        self.cli(2, file=FILE.parent)
        raw = FILE.read_bytes()
        for blob in (b'', b'fn broken(', b'\x80', b'// <auto-generated>\n' + raw, raw + raw,
                     b'use crate::x::*;' + raw, b'pub use a::run;' + raw, b'use y::bad as journal_services;' + raw,
                     b'#[test] pub fn query() {}', raw + b'#[cfg(test)] fn fake() {}',
                     raw.replace(b'let pending', b'run!(); let pending'), raw.replace(b'let pending', b'fn nested(){} let pending'),
                     raw.replace(b'record<E:', b'record<JournalProvider, E:'), raw + b'mod other;'):
            with self.subTest(blob=blob[:25]), patch.object(Path, 'read_bytes', return_value=blob):
                self.cli(2)
        for name in ('std', SERVICES, 'self', 'bad::root'):
            with self.assertRaises(ValueError):
                application.analyze(FILE, SERVICES, name, queries=['query'])
