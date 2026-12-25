"""CLI checks on the Rattle clients and file-local syntax boundary tests."""

import json
import re
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from parity.resilience import SRC, inventory
from . import __main__, health, resilience
from .syntax import Source, children, field, path, qualified, text, walk


HTTP = Path(__file__).resolve().parents[1] / 'http/src'


def scan(code):
    return list(resilience.diagnostics(Source(code.encode())))


def rules(code):
    return [d['rule'] for d in scan(code)]


class Clients(unittest.TestCase):
    def cli(self, status, *args):
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', '--json', *args],
                                cwd=Path(__file__).resolve().parents[1], encoding='utf-8', capture_output=True)
        self.assertEqual((result.returncode, result.stderr), (status, ''), result.stdout)
        return json.loads(result.stdout)

    def test_exact_diagnostics_in_resilience_and_all(self):
        expected = {
            'lib.rt': [('QG609', 'error', 'Transport::send', 13, 10), ('QG609', 'error', 'Transport::send', 19, 16)],
            'warnings.rt': [('QG611', 'warning', 'Pipeline::once', 9, 12),
                            ('QG611', 'warning', 'Pipeline::replayable', 16, 12),
                            ('QG613', 'warning', 'std::thread::sleep', 20, 5)],
            'accepted.rt': [],
            'blocked.rt': [('QG610', 'error', 'Client::connect', 6, 9),
                           ('QG610', 'error', 'Client::connect', 11, 5),
                           ('QG612', 'error', 'Completion::wait', 16, 13),
                           ('QG612', 'error', 'Completion::wait', 20, 11),
                           ('QG612', 'error', 'Completion::wait', 27, 13)],
            'hosted.rt': [], 'healthy.rt': [], 'missing_probe.rt': [], 'missing_health.rt': [], 'missing_map.rt': [],
        }
        for suite in ('resilience', 'all'):
            report = self.cli(1, '--suite', suite, SRC)
            self.assertEqual(set(report), {(SRC / name).as_posix() for name in expected})
            for path, entry in report.items():
                self.assertFalse(entry['gaps'] or entry['operations'] or entry.get('excluded'))
                rows = entry['diagnostics']
                self.assertEqual([(d['id'], d['severity'], d['rule'], d['line'], d['column']) for d in rows],
                                 expected[Path(path).name])
                for d in rows:
                    self.assertIn(d['rule'], d['message'])
                    self.assertTrue(d['help'].endswith('/07-crosscutting.md#qg-' + d['id'][2:]))
                    self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])

    def test_warnings_do_not_fail_and_accepted_clients_stay_clean(self):
        for suite in ('resilience', 'all'):
            report = self.cli(0, '--suite', suite, SRC / 'warnings.rt')
            self.assertEqual([d['id'] for d in next(iter(report.values()))['diagnostics']], ['QG611', 'QG611', 'QG613'])
        report = self.cli(0, '--suite', 'resilience', SRC / 'accepted.rt', 'parity/identity/BC-Journal/src',
                          'parity/compile/src/accepted.rt', 'crosscutting/src')
        for path, entry in report.items():
            self.assertFalse(entry['diagnostics'] or entry['gaps'] or entry.get('excluded'), path)

    def test_inventory_links_and_both_verdicts_per_gate(self):
        clients = inventory()
        self.assertEqual(len(clients), 22)
        rejected = {'res_direct_send': ('609',), 'res_qualified_send': ('609',), 'res_empty_pipeline': ('611',),
                    'res_retry_off': ('611',), 'res_backoff_loop': ('613',), 'res_raw_pg': ('610',),
                    'res_pg_pointer': ('610',), 'res_wait_in_async': ('612',), 'res_wait_qualified': ('612',),
                    'res_wait_after_submit': ('612',), 'res_no_health': ('614',), 'res_no_map': ('614',),
                    'res_no_probe': ('614',)}
        self.assertEqual({name: gates for name, (gates, kind, _) in clients.items() if kind == 'отказ'}, rejected)
        for name, (gates, kind, link) in clients.items():
            file, line = link.split('#L')
            source = (SRC.parents[1] / file).read_text(encoding='utf-8')
            self.assertRegex(source.splitlines()[int(line) - 1], r'^pub (?:async )?fn ' + name + r'[(<]')
            if gates == ('614',):
                continue  # Checked as separate application projects below.
            chunks = re.split(r'(?m)(?=^pub (?:async )?fn )', source)
            fn, = [c for c in chunks[1:] if re.match(r'^pub (?:async )?fn ' + name + r'[(<]', c)]
            self.assertEqual(tuple(d['id'][2:] for d in scan(chunks[0] + fn)), gates if kind == 'отказ' else (), name)
        for gate in ('609', '610', '611', '612', '613', '614'):
            self.assertEqual({kind for gates, kind, _ in clients.values() if gate in gates}, {'допуск', 'отказ'})

    def test_generated_header_skips_only_at_file_boundary(self):
        probe = b'fn f() { loop { std::thread::sleep(d); } }'
        for suite in ('resilience', 'all'):
            with patch.object(Path, 'read_bytes', return_value=b'// <auto-generated />\n' + probe):
                entry = __main__.inspect_file(SRC / 'lib.rt', suite)
                self.assertIn('resilience: generated header', entry['excluded'])
                self.assertFalse(entry['diagnostics'])
            with patch.object(Path, 'read_bytes', return_value=probe + b' // <auto-generated />'):
                entry = __main__.inspect_file(SRC / 'lib.rt', suite)
                self.assertEqual([d['id'] for d in entry['diagnostics']], ['QG613'])


class Hosted(unittest.TestCase):
    def test_only_the_pg_constructor_including_aliases_and_pointer(self):
        code = '''use dtf_postgres as pg;
            type Db = pg::Client;
            fn f() {
                let open = Db::connect; let alias = open; alias(dsn);
                Db::connect(dsn); pg::Client::connect(dsn);
                let open = other::connect; open(dsn);
                other::Client::connect(dsn); policy.connect(dsn, ct);
                pg::connect::ConnectPolicy::connect(&p, dsn, ct);
            }'''
        self.assertEqual(rules(code), ['Client::connect'] * 3)
        self.assertEqual(rules('use dtf_postgres::*; fn run() { Client::connect(dsn); }'), ['Client::connect'])
        self.assertFalse(scan('mod dtf_postgres {} fn f() { dtf_postgres::Client::connect(dsn); }'))

    def test_wait_requires_a_typed_completion_and_async_body(self):
        src = '''use dtf_eventbus::{Completion as Reply, CommandQueue as Queue};
            async fn f(c: Reply<V,E>, q: &Queue<V,E>, t: other::Completion<V,E>) {
                c.wait(); q.execute(r,k,v,ct,op)?.wait(); Queue::submit(q, r, ct).unwrap().wait();
                let wait = Reply::<V,E>::wait; wait(c);
                t.wait(); attempt.wait(d); c.receive().await;
                let worker = move || c.wait(); fn worker2(c: Reply<V,E>) { c.wait(); }
                let c = t; c.wait();
            }
            fn g(c: Reply<V,E>) { c.wait(); async move { c.wait(); }; }
            fn h() { let run = async |x: Reply<V,E>| x.wait(); }'''
        self.assertEqual([d['line'] for d in scan(src)], [3, 3, 3, 4, 9, 10])

    def test_result_unwrap_and_receiver_shadowing(self):
        src = '''use dtf_eventbus::*;
            fn helper() -> Result<Completion<V,E>, E> { todo!() }
            async fn client(input: Result<Completion<V,E>, E>, c: Completion<V,E>) {
                input?.wait(); helper().expect("admitted").wait();
                for c in other_handles { c.wait(); }
                if let Some(c) = x { c.wait(); }
                { struct Completion; Completion::wait(c); }
                let w = || c.wait();
            }'''
        self.assertEqual(rules(src), ['Completion::wait'] * 2)

    def test_generated_client_file_is_excluded(self):
        with patch.object(Path, 'read_bytes', return_value=b'// <auto-generated />\n' + (SRC / 'blocked.rt').read_bytes()):
            report = __main__.inspect_file(SRC / 'blocked.rt', 'resilience')
        self.assertTrue(report['excluded'])
        self.assertFalse(report['diagnostics'])


class Health(unittest.TestCase):
    def cli(self, project, *args, status=0):
        result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers.health', str(project), *args],
                                cwd=SRC.parents[2], encoding='utf-8', capture_output=True)
        self.assertEqual(result.returncode, status, result.stderr + result.stdout)
        if not status:
            self.assertFalse(result.stderr)
        return result.stdout

    def test_independent_health_projects_check_warning_location_and_severity(self):
        with TemporaryDirectory() as name:
            target = Path(name) / 'app.rt'
            for fixture, missing, line, col in [('missing_health', ['add_dependency', 'map_health_checks'], 4, 5),
                                                ('missing_map', ['map_health_checks'], 5, 18),
                                                ('missing_probe', ['add_dependency'], 5, 19), ('healthy', [], 7, 19)]:
                target.write_bytes((SRC / (fixture + '.rt')).read_bytes())
                report = json.loads(self.cli(name, '--require-app', '--json'))
                self.assertEqual(report['app'], [{'path': 'app.rt', 'line': line, 'column': col}])
                if not missing:
                    self.assertFalse(report['diagnostics'])
                    continue
                d, = report['diagnostics']
                self.assertEqual((d['missing'], d['id'], d['severity']), (missing, 'QG614', 'warning'))
                self.assertEqual((d['path'], d['line'], d['column']), ('app.rt', line, col))
                self.assertIn(f'app.rt:{line}:{col}: warning QG614: ' + d['formatted'], self.cli(name))

    def test_journal_requires_actual_registration_and_handler_across_files(self):
        api = SRC.parents[1] / 'identity/BC-Journal/src/Journal.Api'
        report = json.loads(self.cli(api, '--require-app', '--json'))
        self.assertFalse(report['diagnostics'])
        self.assertEqual([report[k][0]['path'] for k in ('app', 'add_dependency', 'map_health_checks')],
                         ['lib.rt', 'Program.rt', 'Program.rt'])
        with TemporaryDirectory() as tmp:
            for p in api.glob('*.rt'):
                (Path(tmp) / p.name).write_bytes(p.read_bytes())
            for method in ('add_dependency', 'map_health_checks'):
                data = (api / 'Program.rt').read_bytes().replace(method.encode(), b'other')
                (Path(tmp) / 'Program.rt').write_bytes(data)
                finding, = health.analyze(Path(tmp))['diagnostics']
                self.assertEqual(finding['missing'], [method])

    def test_aliases_ufcs_generated_and_foreign_receivers(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            (root / 'lib.rt').write_text('''use dtf_crosscutting::routing::Routes as App;
                fn build(h: other::HealthChecks) {
                    App::new(); App::new(); h.add_dependency(n,t,p); h.map_health_checks(m,p,ct);
                }''', encoding='utf-8')
            handlers = '''use dtf_crosscutting::health::HealthChecks as Checks;
                fn handle(checks: &mut Checks<E>) {
                    Checks::add_dependency(checks,n,t,p); Checks::map_health_checks(checks,m,p,ct);
                }'''
            (root / 'other.rt').write_text('// <auto-generated />\n' + handlers, encoding='utf-8')
            d, = health.analyze(root)['diagnostics']
            self.assertEqual(d['missing'], ['add_dependency', 'map_health_checks'])
            (root / 'other.rt').write_text(handlers, encoding='utf-8')
            self.assertFalse(health.analyze(root)['diagnostics'])

    def test_wrong_project_nested_package_or_parse_failure_is_not_a_pass(self):
        with TemporaryDirectory() as name:
            root = Path(name)
            self.cli(root, status=2)
            (root / 'lib.rt').write_text('fn f() { other::Routes::new(); }', encoding='utf-8')
            self.assertIn('outside Routes profile', self.cli(root))
            self.cli(root, '--require-app', status=2)
            (root / 'lib.rt').write_text('fn broken(', encoding='utf-8')
            self.cli(root, status=2)
            (root / 'lib.rt').write_bytes((SRC / 'healthy.rt').read_bytes())
            (root / 'other').mkdir()
            (root / 'other/BUILD.bazel').touch()
            self.cli(root, status=2)


class Transport(unittest.TestCase):
    def test_bound_receivers_ufcs_and_aliases(self):
        code = '''use dtf_crosscutting::http::{self as net, Transport as Wire};
            fn f<T>(wire: &mut T, raw: &mut dyn Wire<Error = E>, port: &mut impl Wire) where T: Send + Wire {
                let alias = &mut *wire;
                alias.send(req, a); raw.send(req, a); port.send(req, a);
                <T as Wire>::send(wire, req, a); T::send(wire, req, a);
                net::Transport::send(raw, req, a);
            }'''
        self.assertEqual(rules(code), ['Transport::send'] * 6)

    def test_adapter_delegation_is_not_a_client_bypass(self):
        code = '''use dtf_crosscutting::http::*;
            struct Adapter<T: Transport> { inner: T }
            impl<T: Transport> Transport for Adapter<T> {
                fn send(&mut self, req: &Request, a: &Attempt) { self.inner.send(req, a); Transport::send(inner, req, a); }
            }
            impl<T: Transport> Adapter<T> { fn bypass(&mut self) { self.inner.send(req, a); } }
            fn client<T: Transport>(wire: &mut Adapter<T>) { wire.send(req, a); }'''
        self.assertEqual([(d['rule'], d['line']) for d in scan(code)], [('Transport::send', 6), ('Transport::send', 7)])

    def test_no_inference_from_method_name_nested_type_or_shadowed_parameter(self):
        code = '''use dtf_crosscutting::http::Transport;
            fn f<T: Transport>(wire: &mut T, bus: &mut other::Transport, queue: Vec<T>) {
                bus.send(req, a); other::Transport::send(bus, req, a); queue.send(req, a);
                let wire = bus; wire.send(req, a); wire.send(req);
            }
            mod local { trait Transport {} fn g<T: Transport>(wire: T) { wire.send(req, a); } }'''
        self.assertFalse(scan(code))

    def test_same_spelling_does_not_identify_a_library(self):
        self.assertFalse(scan('impl Wire; fn f(w: Wire) { w.send(req, a); }'))
        self.assertFalse(scan('''mod dtf_crosscutting { pub mod http { pub trait Transport {} } }
            fn f() { dtf_crosscutting::http::Transport::send(wire, req, a); }'''))

    def test_generic_field_and_inherent_send(self):
        code = '''use dtf_crosscutting::http::Transport;
            struct Gateway<T> { wire: T }
            impl<U: Transport> Gateway<U> { fn go(&mut self) { self.wire.send(req, a); } }
            struct Bus;
            impl Transport for Bus { fn send(&mut self, r: &Request, a: &Attempt) {} }
            impl Bus { fn send(&mut self, topic: u8, value: &str) {} }
            fn f(mut bus: Bus) {
                bus.send(0, "hello"); Bus::send(&mut bus, 1, "hello");
                <Bus as Transport>::send(&mut bus, req, a);
            }'''
        self.assertEqual([(d['id'], d['line']) for d in scan(code)], [('QG609', 3), ('QG609', 9)])


class ConcreteHttps(unittest.TestCase):
    def test_adapter_surface_and_shared_policy_wiring(self):
        # Inspect the implementation's API, not as application code: the private
        # transport itself must use FFI. No exemption based on a client's filename.
        source = Source((HTTP / 'lib.rt').read_bytes())
        file = resilience.FileTypes(source)
        public = {qualified(n) for n in walk(source.tree.root_node)
                  if any(c.type == 'visibility_modifier' and text(c) == 'pub' for c in children(n))}
        self.assertEqual(public, {'Client', 'Trust', 'ContentType', 'ConfigError', 'Error',
                                  'resilient', 'configured', 'Client::once', 'Client::replayable'})
        traits = [(file.nominal(field(n, 'trait')), file.nominal(field(n, 'type')))
                  for n in walk(source.tree.root_node) if n.type == 'impl_item' and field(n, 'trait')]
        self.assertEqual([owner for trait, owner in traits if trait == resilience.TRANSPORT], ['Tls'])
        self.assertNotIn('Client', [owner for _, owner in traits])  # No Default / From constructor either.
        inner, = children(field(file.structs['Client'], 'body'))
        self.assertEqual(''.join(text(inner).split()), 'inner:http::Client<Tls,SystemClock>')
        self.assertEqual(file.nominal(field(inner, 'type')), 'dtf_crosscutting::http::Client')

        def body(name):
            return children(field(source.functions[name], 'body'))

        for name, result in [('resilient', 'configured(origin,trust,options,ContentType::Binary,None)'),
                             ('Client::once', 'self.inner.once(method,path,body,ct)'),
                             ('Client::replayable', 'self.inner.replayable(method,path,body,ct)')]:
            if name == 'resilient':
                call, = body(name)
            else:
                guard, call = body(name)
                self.assertEqual(''.join(text(guard).split()), 'ifpath.len()>8192{returnErr(http::Error::InvalidPath);}')
            self.assertEqual(''.join(text(call).split()), result)
        configured = body('configured')
        init, = [n for n in configured if path(field(n, 'pattern')) == 'inner']
        self.assertEqual(''.join(text(field(init, 'value')).split()),
                         'http::resilient(origin,tls,options).map_err(ConfigError::Policy)?')
        self.assertEqual(''.join(text(configured[-1]).split()), 'Ok(Client{inner})')
        factory, = [field(c, 'function') for c in walk(init)
                    if c.type == 'call_expression' and path(field(c, 'function'))]
        self.assertEqual(file.free_function(factory), 'dtf_crosscutting::http::resilient')

    def test_live_client_and_in_memory_mutations(self):
        data = (HTTP / 'live.rt').read_bytes()
        source = Source(data)
        file = resilience.FileTypes(source)
        calls = {file.free_function(field(c, 'function')) for c in source.calls}
        self.assertTrue({'dtf_http::resilient', 'dtf_http::configured'} <= calls)
        self.assertFalse(list(resilience.diagnostics(source, file)))

        # Keep the real receivers, but move the synchronous exchange into async.
        exchange = source.functions['typed_exchange']
        at = exchange.start_byte
        blocked = Source(data[:at] + b'async ' + data[at:])
        self.assertEqual({(d['id'], d['rule']) for d in resilience.diagnostics(blocked)},
                         {('QG612', 'dtf_http::Client::' + op) for op in ('once', 'replayable')})
        at = field(exchange, 'body').start_byte + 1
        bypass = (b'unsafe { curl_sys::curl_easy_perform(h); } '
                  b'dtf_crosscutting::resilience::Pipeline::new().once(ct, work);')
        changed = Source(data[:at] + bypass + data[at:])
        self.assertEqual([(d['id'], d['rule']) for d in resilience.diagnostics(changed)],
                         [('QG609', 'curl_easy_perform'), ('QG611', 'Pipeline::once')])

    def test_both_factories_allow_zero_retry_and_sync_calls(self):
        code = '''use dtf_crosscutting::http::{Options, Method};
            use dtf_http::{self as net, Trust, ContentType};
            fn client(ct: &dtf_seedworks::Cancellation) {
                let options = Options { retries: 0, ..Options::default() };
                let mut a = net::resilient("https://svc.test", Trust::System, options).unwrap();
                a.once(Method::Post, "records", &[], ct);
                let mut b = net::configured("https://svc.test", Trust::Pem(ca), options, ContentType::Json, None)?;
                net::Client::replayable(&mut b, Method::Get, "records", &[], ct);
            }'''
        self.assertFalse(scan(code))

    def test_all_native_entry_points_in_application_code_are_errors(self):
        code = '''unsafe extern "C" { fn dtf_http_init() -> i32; }
fn client() { unsafe {
    let open = dtf_http_init; open();
    dtf_http_start(m, json, ms, uri, body, pem, bearer);
    dtf_http_step(h, ms);
    dtf_http_size(h);
    dtf_http_copy(h, dst);
    dtf_http_close(h);
    curl_sys::curl_easy_perform(h);
    curl_multi_perform(multi, running);
} }'''
        expected = ['dtf_http_init', 'dtf_http_start', 'dtf_http_step', 'dtf_http_size', 'dtf_http_copy',
                    'dtf_http_close', 'curl_easy_perform', 'curl_multi_perform']
        for suite in ('resilience', 'all'):
            with patch.object(Path, 'read_bytes', return_value=code.encode()):
                report = __main__.inspect_file(SRC / 'lib.rt', suite)
            self.assertEqual([(d['id'], d['severity'], d['rule'], d['line']) for d in report['diagnostics']],
                             [('QG609', 'error', rule, line) for line, rule in enumerate(expected, 3)])
            self.assertEqual([d['column'] for d in report['diagnostics']], [31, 5, 5, 5, 5, 5, 15, 5])

    def test_ffi_imports_link_names_and_short_function_pointers(self):
        code = '''use curl_sys::{self as native, curl_easy_perform as perform};
            mod ffi { extern "C" {
                pub fn dtf_http_step(h: H, ms: i32) -> i32;
                #[link_name = "curl_multi_perform"] pub fn tick(h: H, n: N);
            } }
            use crate::ffi::{dtf_http_step as step, tick};
            fn run() { unsafe {
                perform(h); native::curl_multi_perform(m, n);
                let call = step; let alias = call; alias(h, ms);
                tick(h, n); ffi::dtf_http_step(h, ms);
            } }'''
        self.assertEqual(rules(code), ['curl_easy_perform', 'curl_multi_perform', 'dtf_http_step',
                                       'curl_multi_perform', 'dtf_http_step'])

    def test_external_symbols_and_block_local_substitutes_have_different_scopes(self):
        code = '''mod curl_sys { extern "C" { pub fn curl_easy_perform(h: H); } }
            extern "C" { #[link_name = "dtf_http_step"] fn advance(h: H, ms: i32); }
            fn mock() { fn advance(h: H, ms: i32) {} advance(h, ms); }
            fn run() { unsafe { advance(h, ms); curl_sys::curl_easy_perform(h); } }'''
        self.assertEqual([(d['rule'], d['line']) for d in scan(code)],
                         [('dtf_http_step', 4), ('curl_easy_perform', 4)])

    def test_lookalikes_shadowing_and_unused_symbols_are_not_native_calls(self):
        code = '''mod curl_sys { pub fn curl_easy_perform(h: H) {} }
            fn dtf_http_init() {}
            extern "C" { #[link_name = "other"] fn curl_multi_perform(h: H, n: N); }
            fn run(dtf_http_step: F) {
                dtf_http_init(); curl_sys::curl_easy_perform(h); curl_multi_perform(h, n);
                dtf_http_step(h, ms); other::curl_easy_perform(h); o.dtf_http_close(h);
                let dtf_http_copy = other; dtf_http_copy(h, dst);
                if let Some(dtf_http_size) = opt { dtf_http_size(h); }
                let mut go = dtf_http_start; go = other; go(m, json, ms, uri, body, pem, token);
                let unused = dtf_http_close; let s = "dtf_http_init()";
                // curl_easy_perform(h);
            }'''
        self.assertFalse(scan(code))

    def test_only_concrete_blocking_http_in_async(self):
        code = '''use dtf_http::{self as net, Client as Web, resilient as build};
            type Https = Web;
            struct Service { client: Https }
            impl Service { async fn run(&mut self, c: &mut Web) {
                self.client.once(m,p,b,ct);
                let go = Https::replayable; go(c,m,p,b,ct);
                let open = build; let mut a = open(o,t,opts).map_err(convert)?; a.once(m,p,b,ct);
                net::configured(o,t,opts,ty,jwt).expect("valid").replayable(m,p,b,ct);
                let worker = move || c.once(m,p,b,ct);
                let c = other; c.once(m,p,b,ct);
            } }
            fn run(c: &mut net::Client) { async move { c.once(m,p,b,ct); }; }
            mod api { use dtf_http::*; async fn get() { resilient(o,t,opts).unwrap().once(m,p,b,ct); } }'''
        self.assertEqual([(d['id'], d['severity'], d['rule'], d['line']) for d in scan(code)],
                         [('QG612', 'error', 'dtf_http::Client::' + method, line)
                          for line, method in [(5, 'once'), (6, 'replayable'), (7, 'once'),
                                               (8, 'replayable'), (12, 'once'), (13, 'once')]])

    def test_generic_and_local_client_and_factory_names_are_not_concrete_https(self):
        self.assertFalse(scan('''use dtf_crosscutting::http as net;
            use dtf_http::{resilient, Client};
            async fn run<T: net::Transport>(generic: net::Client<T,C>, resilient: F) {
                generic.once(m,p,b,ct); net::resilient(o,t,opts)?.once(m,p,b,ct);
                net::with_clock(o,t,opts,c)?.replayable(m,p,b,ct);
                resilient(o,t,opts)?.once(m,p,b,ct);
                { struct Client; Client::once(c,m,p,b,ct); }
                local::Client::replayable(c,m,p,b,ct);
            }'''))
        self.assertFalse(scan('''mod dtf_http { pub struct Client; }
            async fn run(c: dtf_http::Client) { c.once(m,p,b,ct); dtf_http::configured(o,t,p,ty,b)?.once(m,p,b,ct); }'''))
        self.assertFalse(scan('''use crate::dtf_http::Client;
            async fn run(c: Client) { c.once(m,p,b,ct); crate::dtf_http::resilient(o,t,p)?.once(m,p,b,ct); }'''))
        self.assertFalse(scan('''use dtf_http::*; use dtf_crosscutting::http::*;
            async fn run(c: Client) { c.once(m,p,b,ct); resilient(o,t,p)?.once(m,p,b,ct); }'''))

    def test_function_aliases_do_not_hide_raw_send_or_an_empty_pipeline(self):
        code = '''use dtf_crosscutting::{http::Transport, resilience::{Pipeline, Retry}};
            fn run<T: Transport>(wire: &mut T) {
                let send = T::send; send(wire, req, attempt);
                let create = Pipeline::new; let set = Pipeline::with_retry;
                let retry = Retry::new; let read = Pipeline::replayable; let write = Pipeline::once;
                read(&mut set(create(), retry(0,d)), ct, op);
                write(&mut set(create(), retry(2,d)), ct, op);
                read(&mut set(create(), retry(2,d)), ct, op);
                let read = other::Pipeline::replayable; read(&mut create(), ct, op);
            }'''
        self.assertEqual([(d['id'], d['rule'], d['line']) for d in scan(code)],
                         [('QG609', 'Transport::send', 3), ('QG611', 'Pipeline::replayable', 6),
                          ('QG611', 'Pipeline::once', 7)])


class Pipeline(unittest.TestCase):
    def test_fresh_constructor_local_alias_and_ufcs(self):
        code = '''use dtf_crosscutting::resilience as policy;
            type P = policy::Pipeline<SystemClock>;
            fn f() {
                P::new().once(ct, work);
                let policy = policy::Pipeline::<SystemClock>::with_clock(clock);
                let mut alias = policy;
                P::replayable(&mut alias, ct, work);
            }'''
        self.assertEqual(rules(code), ['Pipeline::once', 'Pipeline::replayable'])

    def test_last_retry_wins_and_once_never_retries(self):
        code = '''use dtf_crosscutting::resilience::{Pipeline as P, Retry as R};
            fn f() {
                let count = 0_u32; let off = R::new(count, d);
                P::new().with_retry(R::new(3, d)).with_retry(off).replayable(ct, work);
                P::new().with_retry(R::new(0x0, d)).with_retry(R::new(1, d)).replayable(ct, work);
                P::with_retry(P::new(), R::new(0x0, d)).replayable(ct, work);
                P::new().with_retry(R::new(3, d)).once(ct, write);
            }'''
        self.assertEqual(rules(code), ['Pipeline::replayable', 'Pipeline::replayable', 'Pipeline::once'])

    def test_configured_external_reassigned_and_unrelated_policies_are_not_known_empty(self):
        self.assertFalse(scan('''use dtf_crosscutting::resilience::*;
            fn f(p: &mut Pipeline<C>) {
                p.once(ct, write); other::Pipeline::new().once(ct, write);
                Pipeline::new().with_retry(Retry::new(n, d)).replayable(ct, read);
                Pipeline::new().with_breaker(b).with_retry(Retry::new(0, d)).once(ct, write);
                Pipeline::with_clock(c).with_timeout(d)?.once(ct, write);
                let mut p = Pipeline::new(); p = p.with_breaker(b); p.replayable(ct, read);
                let pending = Pipeline::new();
                { struct Pipeline; Pipeline::new().once(ct, write); }
            }'''))


class Loops(unittest.TestCase):
    def test_exact_sleep_target_one_warning_per_nearest_loop(self):
        code = '''use std::thread::{self as t, sleep as pause};
            fn f() {
                for _ in jobs { t::sleep(d); pause(d); }
                while ready() { if retry { std::thread::sleep(d); } }
                loop { loop { pause(d); } }
                let nap = pause; loop { nap(d); }
            }'''
        self.assertEqual([(d['line'], d['column']) for d in scan(code)], [(3, 17), (4, 17), (5, 24), (6, 34)])

    def test_not_a_retry_loop_or_not_std_sleep(self):
        self.assertFalse(scan('''use std::thread::sleep;
            fn f() {
                sleep(d);
                for _ in once(sleep(d)) { token.wait(d); clock.sleep(d); other::sleep(d); }
                for sleep in jobs { sleep(d); }
                loop { let sleep = custom; sleep(d); let deferred = || std::thread::sleep(d); }
                while ready() { fn delay() { std::thread::sleep(d); } delay(); }
                let s = "loop { std::thread::sleep(d); }";
                // while true { sleep(d); }
            }'''))
        self.assertFalse(scan('''mod std { pub mod thread { pub fn sleep(d: Duration) {} } }
            fn f() { loop { std::thread::sleep(d); } }'''))
