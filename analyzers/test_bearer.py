import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from . import bearer


SOURCE = (Path(__file__).resolve().parents[1] / 'bearer/src/livehost.rt').read_text(encoding='utf-8')
PROFILE = dict(issuer='https://issuer.example', audience='records', path='/records', post='records.write', get='records.read')


class BearerTests(unittest.TestCase):
    def test_strict_host_and_different_policy(self):
        self.assertEqual(bearer.analyze(SOURCE.encode(), **PROFILE), [])
        alternate = {**PROFILE, 'path': '/api/v1/items', 'audience': 'items', 'get': 'view:items'}
        data = SOURCE.replace('/records', alternate['path']).replace('"records"', '"items"').replace('records.read', 'view:items')
        data = data.replace('gate.protect(', 'gate /* checked */ .protect(\n')
        self.assertEqual(bearer.analyze(data.encode(), **alternate), [])
        for key in ('issuer', 'audience', 'path', 'post', 'get'):
            self.assertTrue(bearer.analyze(SOURCE.encode(), **{**PROFILE, key: PROFILE[key] + 'x'}))

    def mutations(self, rule, replacements):
        for old, new in replacements:
            with self.subTest(old=old, new=new):
                self.assertEqual(SOURCE.count(old), 1)
                issue, = bearer.analyze(SOURCE.replace(old, new).encode(), **PROFILE)
                self.assertEqual((issue['id'], issue['severity'], issue['rule']), ('QG408', 'warning', rule))
                self.assertTrue(issue['help'].endswith('/05-api.md#qg-408'))
                self.assertTrue(issue['formatted'].endswith(' | QG: ' + issue['help_uri']))
                self.assertGreater(issue['line'], 0)

    def test_registration(self):
        self.mutations('bindings', [('use dtf_bearer', 'use local'), ('use dtf_seedworks', 'use dtf_bearer::*; use dtf_seedworks'),
                                    ('pub trait Actions', 'mod extra; pub trait Actions'), ('pub fn build', '#[cfg(test)] pub fn build')])
        self.mutations('entry', [('pub fn build', 'pub fn other'), ('pub fn build', 'fn other() {} pub fn build')])
        self.mutations('registration', [('rs256(public_key,', 'rs256(&[], '), ('https://issuer.example', 'https://other.example'),
                                        ('"records"', '"other"'), ('Gate::new(verifier, health)', 'Gate::new(verifier, HealthChecks::new())'),
                                        ('health.add_dependency', 'let _ = || health.add_dependency'),
                                        ('probe).expect', '&mut |_| Ok(true)).expect')])

    def test_protected_dispatch(self):
        handle = SOURCE[SOURCE.index('pub fn handle'):]
        self.mutations('authorization', [('readiness(method, path', 'readiness(method, "/hc"'), ('return reply;', 'let _ = reply;'),
                                         (handle, handle.split('{', 1)[0] + '{' + handle + ' panic!() }'),
                                         ('match (method, path)', 'match ("GET", path)'), ('records.write', 'records.read'),
                                         ('gate.protect(authorization, "records.read"', 'gate.protect(None, "records.read"'),
                                         ('app.find(user, body)', 'app.record(user, body)'), ('app.record(user, body)', 'app.record(user, &[])'),
                                         ('status: 404', 'status: 200'), ('status: 405', 'status: 200'),
                                         ('gate.protect(authorization, "records.write"', 'gate.protect(authorization, "records.write "'),
                                         ('if let Some(reply)', 'if false { return unreachable!(); } if let Some(reply)')])

    def test_invalid_configuration_or_syntax_is_not_a_warning(self):
        for key, value in [('issuer', 'http://example'), ('issuer', 'https://a"'), ('audience', ''),
                           ('path', '/health'), ('path', '/hc'), ('path', '//a'), ('get', 'records.write'), ('post', 'a b')]:
            with self.assertRaises(ValueError):
                bearer.analyze(SOURCE.encode(), **{**PROFILE, key: value})
        for data in (b'', b'fn missing(', b'\xff'):
            with self.assertRaises(ValueError):
                bearer.analyze(data, **PROFILE)

    def test_warning_cli(self):
        with TemporaryDirectory() as root:
            file = Path(root) / 'host.rt'
            argv = [str(file), *(s for k, v in PROFILE.items() for s in ('--' + k, v))]
            for content, flags, status in [(SOURCE, [], 0), (SOURCE.replace('405', '200'), [], 0),
                                            (SOURCE.replace('405', '200'), ['--deny-warnings'], 1), ('fn (', [], 2)]:
                file.write_text(content, encoding='utf-8')
                out, err = io.StringIO(), io.StringIO()
                with redirect_stdout(out), redirect_stderr(err):
                    self.assertEqual(bearer.main(argv + flags + ['--json']), status)
                self.assertEqual(bool(err.getvalue()), status == 2)
                if status != 2:
                    self.assertEqual(bool(json.loads(out.getvalue())['diagnostics']), content != SOURCE)
