"""QG-403 on the real Journal API. Mutations never write to the fixture."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from parity.identity import SRC
from . import actions
from .syntax import Source, field, position


API = SRC / 'Journal.Api'
PROGRAM = API / 'Program.rt'
ENTRY = 'Program::dispatch'
COMMAND = '::dtf_seedworks::handle_command'
QUERY = '::dtf_seedworks::handle_query'
WRITE = 'Write.post(self.queue, self.store, self.listener, input, command, &ct)'
READ = 'Read.post(&mut *reader, input.id, Search { minimum: input.minimum }, &ct)'
DISPATCH = 'self.dispatch(method, path, authorization, body)'
EXTRA = '(Find { id, minimum }, |_| Err::<Found, u16>(400))'
ROW = 'Ok::<Found, u16>(Found::from(RecordReadModel::from(row)))'


def deferred(port, replacement):
    raw = PROGRAM.read_text(encoding='utf-8')
    start = raw.index('let reply = ' + port)
    statement = raw[start:raw.index('})?;', start) + 4]
    invocation = statement.removeprefix('let reply = ').removesuffix('?;')
    return 'Program', statement, f'let _ = || {invocation}; let reply = {replacement};'


# These substitutions also lend themselves to a rustc metadata preflight on a
# scratch copy. They include valid Rust outside this intentionally closed profile.
ACCEPT = (
    ('Program', COMMAND, ':: /* gap */ dtf_seedworks /* comment */ ::handle_command'),
    ('Program', 'match Write.post', 'match /* Read.post() */ Write\n . /* another */ post'),
    ('Program', 'let minimum =', f'let _ = "{QUERY} Read.post"; let minimum ='),
    ('Program', 'Record { id, expected, amount }', 'Record { amount: amount, id: id, expected, }'),
    ('Program', 'Find { id, minimum }', 'Find { minimum, id: id }'),
    ('Program', 'reply.amount, reply.version', 'reply /* field */ .amount, /* more */ reply.version'),
    ('Program', 'Conflict)) => Err(409)', 'Conflict)) => Err(422)'),
    ('lib', 'routes.register(&Write, Write::route())?;', 'routes.register(&Write, /* register */ Write::route())?;'),
    ('QueryController', 'view, id, body.minimum', 'view, /* id */ id, body . minimum'),
)
REJECT = (
    ('Program', COMMAND, 'dtf_seedworks::handle_command'),
    ('Program', QUERY, '(::dtf_seedworks::handle_query)'),
    ('Program', QUERY, '::dtf_seedworks::handle_query::<Find, u16>'),
    ('Program', COMMAND, '::dtf_seedworks::r#handle_command'),
    ('Program', f'let reply = {COMMAND}', f'use {COMMAND} as send; let reply = send'),
    ('Program', f'let reply = {QUERY}(Find {{ id, minimum }}, |input|',
                f'let send = {QUERY}; let reply = send(Find {{ id, minimum }}, |input: Find|'),
    ('Program', f'let reply = {QUERY}', f'let _ = {QUERY}{EXTRA}; let reply = {QUERY}'),
    ('Program', f'let reply = {QUERY}', f'let _ = || {QUERY}{EXTRA}; let reply = {QUERY}'),
    ('Program', f'let reply = {QUERY}', f'use {QUERY} as send; let _ = send{EXTRA}; let reply = {QUERY}'),
    ('Program', f'let reply = {QUERY}', 'if false { return Err(400); } let reply = ' + QUERY),
    ('Program', 'match operation {', 'return Err(400); match operation {'),
    ('Program', 'match operation {', 'match "Find" {'),
    ('Program', '"Record" => {', '"Record" if false => {'),
    ('Program', '"Find" => {', '"Other" => {'),
    ('Program', '"Find" => {', '"Find" => Err(400), "Find" => {'),
    ('Program', '"Record" => {', '"Record" => { return Ok(String::new());'),
    ('Program', 'let operation = target.route.operation_id;', 'let operation = "Record";'),
    ('Program', 'target.parameter("id")', 'target.parameter("amount")'),
    ('Program', 'from_utf8(body)', 'from_utf8(b"{}")'),
    ('Program', 'fields.get(&key.to_string())', 'fields.get(&"amount".to_string())'),
    ('Program', 'number(&fields, "expected")', 'number(&fields, "amount")'),
    ('Program', 'let input = Record', 'let (amount,) = (123,); let input = Record'),
    ('Program', 'Record { id, expected, amount }', 'Record { id, expected, amount: 0 }'),
    ('Program', 'Find { id, minimum }', 'Find { id: [0; 16], minimum }'),
    ('Program', 'Find { id, minimum }', 'Find { id, minimum: minimum + 1 }'),
    ('Program', 'handle_command(input,', 'handle_command(Record { id, expected, amount: 1 },'),
    ('Program', 'match Write.post', 'let input = Record { id, expected, amount: 0 }; match Write.post'),
    ('Program', 'match Write.post', 'return Err(400u16); match Write.post'),
    ('Program', WRITE, WRITE.replace('input,', 'Record { id, expected, amount: 0 },')),
    ('Program', WRITE, 'Write::post(&Write, self.queue, self.store, self.listener, input, command, &ct)'),
    ('Program', WRITE, 'if false { ' + WRITE + ' } else { return Err(400u16); }'),
    ('Program', 'let mut reader', 'let r#input = Find { id, minimum: 0 }; let mut reader'),
    ('Program', 'let row =', f'let _ = {READ}; let row ='),
    ('Program', 'let row =', f'let _ = || {READ}; let row ='),
    ('Program', f'let row = {READ}', f'let _ = || {READ}; let row = Err::<Option<dtf_seedworks::Row<i32>>, ()>(())'),
    ('Program', 'let row =', 'let get = Read::post; let _ = get(&Read, &mut *reader, input.id, '
                               'Search { minimum: input.minimum }, &ct); let row ='),
    ('Program', READ, READ.replace('input.id', 'id')),
    ('Program', READ, READ.replace('input.minimum', 'minimum')),
    ('Program', READ, READ.replace('input.minimum', '-1')),
    ('Program', READ, f'(|| {READ})()'),
    ('Program', READ, f'if false {{ {READ} }} else {{ Ok(None) }}'),
    ('Program', 'receipt.result.candidate().key().version', '0'),
    deferred(COMMAND, 'Recorded { version: 0 }'),
    deferred(QUERY, 'Found { amount: 0, version: 0 }'),
    ('Program', ROW, 'Ok::<Found, u16>(Found { amount: 0, version: 0 })'),
    ('Program', 'reply.amount, reply.version', 'reply.amount, 0'),
    ('Program', 'reply.amount, reply.version', f'{{ let _ = {QUERY}{EXTRA}; reply.amount }}, reply.version'),
    ('Program', 'match self.dispatch', f'let _ = {DISPATCH}; match self.dispatch'),
    ('Program', DISPATCH, 'self.dispatch(path, method, authorization, body)'),
    ('Program', 'body: data.into_bytes()', 'body: Vec::new()'),
    ('Program', 'routes: routes()?', 'routes: Routes::new()'),
    ('Program', 'use super::{Read,', 'use super::{QueryController::QueryController as Read,'),
    ('lib', 'routes.register(&Read, Read::route())?;', ''),
    ('lib', 'routes.register(&Read, Read::route())?;', 'routes.register(&Read, Write::route())?;'),
    ('CommandController', 'operation_id: "Record"', 'operation_id: "Find"'),
    ('CommandController', 'provider, input, metadata', 'provider, Record { amount: 0, ..input }, metadata'),
    ('QueryController', 'view, id, body.minimum', 'view, id, 42'),
    ('QueryController', 'journal_application::query', 'let _ = journal_application::query(view, id, body.minimum, ct); '
                                                    'journal_application::query'),
)


def mutation(module, old, new):
    file = API / (module + '.rt')
    raw = file.read_text(encoding='utf-8')
    if raw.count(old) != 1:
        raise AssertionError(f'not a unique mutation site in {module}: {old}')
    return file, raw.replace(old, new, 1).encode()


class Actions(unittest.TestCase):
    def cli(self, status, file=PROGRAM, entry=ENTRY, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = actions.main([str(file), '--entry', entry] + (['--json'] if as_json else []))
        self.assertEqual(code, status, (out.getvalue(), err.getvalue()))
        if status == 2:
            self.assertTrue(err.getvalue())
            self.assertFalse(out.getvalue())
            return
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def check(self, file, blob, status):
        read = Path.read_bytes
        with patch.object(Path, 'read_bytes', lambda p: blob if p == file else read(p)):
            report = self.cli(status)
            if status != 2:
                self.assertEqual([d['id'] for d in report['diagnostics']], ['QG403'] if status else [])
            return report

    def test_journal_and_catalog(self):
        self.assertEqual(self.cli(0), dict(path=PROGRAM.as_posix(), entry=ENTRY, diagnostics=[]))
        self.assertIn(ENTRY, self.cli(0, as_json=False))
        self.assertIn('error QG403: Program::handle:', self.cli(1, entry='Program::handle', as_json=False))
        d, = self.check(*mutation('Program', COMMAND, QUERY), 1)['diagnostics']
        at = position(field(Source(PROGRAM.read_bytes()).functions[ENTRY], 'name'))
        self.assertEqual((d['line'], d['column']), (at['line'], at['column']))
        self.assertEqual((d['severity'], d['entry'], d['rule']), ('error', ENTRY, 'action-send'))
        self.assertTrue(d['help'].endswith('/05-api.md#qg-403'))
        self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])

    def test_real_api_mutations(self):
        for status, cases in ((0, ACCEPT), (1, REJECT)):
            for case in cases:
                with self.subTest(case=case):
                    self.check(*mutation(*case), status)

    def test_parser_boundaries_and_disguised_sites(self):
        for module, old, new in (
            ('Program', COMMAND, f'/* {COMMAND} */ fake::handle_command'),
            ('Program', QUERY, 'crate::dtf_seedworks::handle_query'),
            ('Program', QUERY, COMMAND),
            ('Program', QUERY, '::dtf_seedworks::other::handle_query'),
            ('Program', 'match Write.post', 'match Fake.post'),
            ('Program', 'Read.post', 'super::Read.post'),
            ('Program', 'Read.post', '/* Read.post */ fake'),
            ('Program', 'match Write.post', 'match Write.ignore'),
            ('Program', 'let row =', '#[cfg(test)] let row ='),
            ('Program', 'let input =', 'let mut input ='),
            ('Program', 'let mut reader', 'use fake::Read; let mut reader'),
            ('Program', 'let input =', 'let input = forged(); let input ='),
            ('Program', 'let row =', 'hidden!(); let row ='),
            ('Program', 'handle_command(input, |input|', 'handle_command(input, async |input|'),
            ('Program', 'handle_command(input, |input|', 'handle_command(input, |other|'),
            ('Program', 'fn dispatch(', 'fn other('),
            ('Program', 'pub fn handle(', 'pub async fn handle('),
            ('Program', 'match self.dispatch', 'return Response { status: 200, body: Vec::new() }; match self.dispatch'),
            ('Program', 'match operation {', 'let operation = "Find"; match operation {'),
            ('Program', 'use super::', 'use fake::*; use super::'),
            ('Program', 'use super::', 'use fake as dtf_seedworks; use super::'),
            ('Program', 'use super::', 'use fake::format; use super::'),
            ('Program', 'use super::', 'use fake::'),
            ('Program', 'use journal_contracts::', 'use crate::journal_contracts::'),
            ('lib', 'CommandController as Write', 'CommandController as Other'),
            ('lib', 'pub use CommandController::', 'pub use ::CommandController::'),
            ('lib', 'pub use Program::', 'use Program::'),
            ('lib', 'mod Program;', '#[path="fake.rt"] mod Program;'),
            ('QueryController', 'journal_application::query', 'fake::query'),
            ('CommandController', 'journal_application::record', 'fake::record'),
        ):
            with self.subTest(module=module, new=new):
                self.check(*mutation(module, old, new), 1)

    def test_missing_ambiguous_malformed_and_cli_usage(self):
        self.cli(2, file=API)
        self.cli(2, file=API / 'missing.rt')
        self.cli(2, entry='dispatch')
        self.cli(1, entry='Program::missing')
        for argv in ([], ['--entry', ENTRY, '--entry', ENTRY]):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                actions.main([str(PROGRAM), *argv])
            self.assertEqual(exc.exception.code, 2)
        raw = PROGRAM.read_bytes()
        for blob, status in ((b'', 1), (b'\xff', 2), (b'fn broken(', 2), (b'// <auto-generated>\n' + raw, 1),
                             (raw + b'impl Program { fn dispatch(&self) {} }', 1)):
            with self.subTest(blob=blob[:24]):
                self.check(PROGRAM, blob, status)
        self.check(API / 'lib.rt', b'mod {', 2)
        exists = Path.is_file
        with patch.object(Path, 'is_file', lambda p: p.name != 'QueryController.rt' and exists(p)):
            self.cli(1)


if __name__ == '__main__':
    unittest.main()
