"""Compiled API methods and parser-only boundaries for QG-209."""

import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from parity.actors import SRC, inventory
from . import actor
from .syntax import Source, field, position


class Actors(unittest.TestCase):
    def cli(self, status, entry='Api::direct', file=SRC, as_json=True):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = actor.main([str(file), '--entry', entry] + (['--json'] if as_json else []))
        self.assertEqual(code, status, (out.getvalue(), err.getvalue()))
        if status == 2:
            self.assertTrue(err.getvalue())
            self.assertFalse(out.getvalue())
            return
        self.assertFalse(err.getvalue())
        return json.loads(out.getvalue()) if as_json else out.getvalue()

    def change(self, old, new, status=1, entry='Api::direct', raw=None):
        raw = raw or SRC.read_text(encoding='utf-8')
        self.assertIn(old, raw)
        with self.subTest(new=new), patch.object(Path, 'read_bytes', return_value=raw.replace(old, new, 1).encode()):
            report = self.cli(status, entry)
            self.assertEqual([d['id'] for d in report['diagnostics']], ['QG209'] if status else [])

    def test_compiled_method_inventory_and_catalog(self):
        cases = inventory()
        self.assertEqual(Counter(k for _, k, _ in cases.values()), {'допуск': 4, 'отказ': 12})
        functions = Source(SRC.read_bytes()).functions
        self.assertEqual(set(functions), {'Api::' + k.removeprefix('actor_') for k in cases})
        for key, (gates, policy, link) in cases.items():
            entry = 'Api::' + key.removeprefix('actor_')
            with self.subTest(entry=entry):
                self.assertEqual(gates, ('209',))
                at = position(field(functions[entry], 'name'))
                self.assertEqual(link, f"actors/lib.rt#L{at['line']}")
                report = self.cli(int(policy == 'отказ'), entry)
                self.assertEqual((report['entry'], report['path']), (entry, SRC.as_posix()))
                if policy == 'допуск':
                    self.assertEqual(report['diagnostics'], [])
                    continue
                d, = report['diagnostics']
                self.assertEqual((d['id'], d['severity'], d['entry'], d['rule']), ('QG209', 'error', entry, 'actor-source'))
                self.assertEqual((d['line'], d['column']), (at['line'], at['column']))
                self.assertTrue(d['help'].endswith('/03-application.md#qg-209'))
                self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])
        self.assertIn('Api::direct', self.cli(0, as_json=False))
        self.assertIn('error QG209: Api::from_body:', self.cli(1, 'Api::from_body', as_json=False))

    def test_immutable_header_and_injected_port(self):
        for prefix in ('let (authorization, _) = (body, 0);', 'self.authenticate = self.other;',
                       'let owner = self; owner.authenticate = owner.other;', 'replace!();'):
            self.change(actor.AUTH, prefix + actor.AUTH)
        for param in ('mut authorization: Option<&str>', 'authorization: Other', 'body: Option<&str>'):
            self.change('authorization: Option<&str>', param)
        self.change('authenticate: Authenticate,', 'authenticate: Other,')
        self.change(actor.PORT, actor.PORT.replace("&'static str", 'User'))
        self.change('pub struct Api', 'pub struct Api<Authenticate>')
        for alias in ('use fake::Option;', 'use fake::*;', 'use fake as dtf_seedworks;', 'use fake::Err;',
                      'extern crate fake as dtf_seedworks;', 'include!("hidden.rt");'):
            self.change(actor.PORT, alias + actor.PORT)

    def test_authentication_and_nonblank_check_must_dominate_construction(self):
        for other in ('authorization.unwrap()', 'authorization.and_then(self.authenticate).ok_or(403u16)?',
                      'body.and_then(self.authenticate).ok_or(401u16)?', 'forged()'):
            self.change('authorization.and_then(self.authenticate).ok_or(401u16)?', other)
        for guard in ('', '/* ' + actor.REJECT + ' */', 'let f = || { ' + actor.REJECT + ' };',
                      'if false { ' + actor.REJECT + ' }', actor.REJECT.replace('return ', ''),
                      actor.REJECT.replace('401', '403'), actor.REJECT.replace('subject', 'grant')):
            self.change(actor.REJECT, guard)
        self.change(actor.AUTH, '#[cfg(test)] ' + actor.AUTH)
        self.change(actor.AUTH, actor.AUTH.replace('.and_then', ' /* comment */\n.and_then'), 0)
        self.change(actor.REJECT, actor.REJECT.replace('return Err', 'return /* why */ Err'), 0)

    def test_command_is_real_unique_and_not_shadowed(self):
        self.change('use dtf_seedworks::', 'use fake::')
        self.change('use dtf_seedworks::', 'use crate::dtf_seedworks::')
        self.change('let command =', 'let mut command =')
        self.change('Ok(command)', 'let command = forged(); Ok(command)')
        self.change('Ok(command)', 'Ok(replacement)')
        self.change('Ok(command)', 'drop(command); Ok(replacement)')
        self.change(actor.AUTH, 'return Ok(replacement); ' + actor.AUTH)
        self.change(actor.AUTH, 'return Err(400); ' + actor.AUTH)
        for value in ('body', 'grant', 'alias', 'if flag { subject } else { body }'):
            self.change('subject: subject.to_string()', 'subject: ' + value + '.to_string()')
        for prefix in ('let Actor { subject } = request;', 'let (subject,) = (body,);', 'let r#subject = body;'):
            self.change('let command =', prefix + 'let command =')
        self.change('let command =', '{ let subject = "unused"; } let command =', 0)
        self.change('"Record" => {', 'subject => {', entry='Api::routed')
        self.change('"Record" => {', '"Record" if false => {', entry='Api::routed')

    def test_typed_route_requires_the_same_command_at_the_post_site(self):
        raw = SRC.read_text(encoding='utf-8').replace('use dtf_seedworks', 'use super::Controller; use dtf_seedworks')
        route = ('let reply = ::dtf_seedworks::handle_command(input, |input| { '
                 'match Controller.post(q, store, listener, input, command, &ct) { _ => Err(400u16) } '
                 '})?; Ok(reply)')
        self.change('Ok(command)', route, 0, raw=raw)
        for before, after in (('handle_command', 'handle_query'), ('dtf_seedworks', 'fake'), ('})?', '})'),
                              ('Controller.post', 'Controller.ignore'), ('Controller.post', 'other.post'),
                              ('input, command', 'command, input'), ('command, &ct', 'other, &ct'),
                              ('match Controller', 'drop(command); match Controller')):
            self.change('Ok(command)', route.replace(before, after), raw=raw)

    def test_no_vacuous_pass_on_invalid_or_missing_input(self):
        self.cli(2, file=SRC.parent)
        self.cli(2, file=SRC.with_name('absent.rt'))
        self.cli(2, entry='direct')
        self.cli(1, entry='Api::missing')
        for flags in ([], ['--entry', 'Api::missing', '--entry', 'Api::direct']):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
                actor.main([str(SRC), *flags])
            self.assertEqual(exc.exception.code, 2)
        raw = SRC.read_bytes()
        for blob, status in ((b'', 1), (b'\x80', 2), (b'fn broken(', 2), (b'// <auto-generated>\n' + raw, 1),
                             (raw + b'impl Api { fn direct(&self) {} }', 1), (b'struct Api; impl Api { fn direct() {} }', 1)):
            with self.subTest(blob=blob[:24]), patch.object(Path, 'read_bytes', return_value=blob):
                self.cli(status)


if __name__ == '__main__':
    unittest.main()
