"""Exercise the PostgreSQL composition module and the graph separately and together."""

import io
import json
import sys
import unittest
from contextlib import redirect_stdout, redirect_stderr
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory

from . import composition
from .test_dependencies import _attr, _crate, _lines


TARGET = '//postgres:live_program'
SOURCE = Path(__file__).resolve().parents[1] / 'postgres/src/liveprogram.rt'
PROGRAM = SOURCE.read_text(encoding='utf-8')
BUS = '//eventbus:dtf_eventbus'
PG = '//postgres:dtf_postgres'
DEPS = {BUS, PG, '//serialization:dtf_serialization', '//seedworks:dtf_seedworks',
        '@rattle//library/core:core', '@rattle//library/std:std'}
PARAMS = dict(command='deliver', query='find', context='Counts', handler='CountsEventHandler',
              value='dtf_serialization::Scalar', schema='Composed', view='ReadModel.ComposedCounts.Amount')
SHARED = PROGRAM.replace('"ReadModel"', '"Composed"')
SHARED_VIEW = 'Composed.ComposedCounts.Amount'


def run(rows, *extra, program=None, **overrides):
    out, err = io.StringIO(), io.StringIO()
    with TemporaryDirectory() as temp, redirect_stdout(out), redirect_stderr(err):
        file = Path(temp) / 'dump.jsonl'
        file.write_text(''.join(_lines(rows)), encoding='utf-8')
        module = SOURCE
        if program is not None:  # Synthetic CLI test only; never edit the compiled fixture.
            (Path(temp) / 'MODULE.bazel').touch()
            module = Path(temp) / 'postgres/src/liveprogram.rt'
            module.parent.mkdir(parents=True)
            module.write_text(program, encoding='utf-8')
        flags = [opt for key, value in dict(PARAMS, **overrides).items() for opt in ('--' + key, value)]
        code = composition.main([str(module), str(file), '--target', TARGET, *flags, *extra])
    return code, out.getvalue(), err.getvalue()


def check_query(rows):
    # Execute on the actual Bazel query in CI, not a reconstruction from BUILD.
    code, out, err = run(rows, '--json', '--deny-warnings')
    if code or err or json.loads(out)['diagnostics'] or {
            name.replace('@@rattle+//', '@rattle//') for name in json.loads(out)['dependencies']} != DEPS:
        raise ValueError('Unexpected product graph or wiring: ' + out + err)
    for changed in ({'schema': 'ReadModel'}, {'view': SHARED_VIEW}):
        code, out, err = run(rows, '--json', **changed)
        if code != 1 or err or [d['id'] for d in json.loads(out)['diagnostics']] != ['QG404']:
            raise ValueError(f'Manifest alone cannot establish a shared schema: {out}{err}')
    for old, new, gate in [(BUS, '', 'QG405'), (PG, '', 'QG404'), (BUS, '//broker:dtf_eventbus', 'QG405'),
                          ('', '@other//rabbitmq:client', 'QG405'), ('', '//service:other', 'QG405')]:
        changed = deepcopy(rows)
        edges = _attr(changed, TARGET)['stringListValue']
        if old:
            edges.remove(next(dep for dep in edges if dep.lstrip('@') == old))
        if new:
            edges.append(new)
        code, out, err = run(changed, '--json')
        if code != 1 or err or [d['id'] for d in json.loads(out)['diagnostics']] != [gate]:
            raise ValueError(f'Expected {gate} for {old} -> {new}: {out}{err}')
    bad = deepcopy(rows)
    for target in (TARGET, TARGET + '.tests'):
        _attr(bad, target, 'root')['stringValue'] = '//postgres:src/live_projection.rt'
    for changed in (bad, [row for row in rows if row['rule']['name'].lstrip('@') != TARGET + '.tests']):
        code, out, err = run(changed)
        if code != 2 or out or not err:
            raise ValueError('Substituted root or missing test companion accepted')


def check_link(rows):
    # This additional CI contract is specific to the hosted PostgreSQL fixture.
    roots = {}
    crates = composition.dependencies._rules(_lines(rows), {'//postgres': 'Composition'}, roots=roots)
    if roots.get('//postgres:live.crate') != 'src/live.rt' or TARGET not in crates['//postgres:live.crate']:
        raise ValueError('Expected the hosted live binary to link the checked program')


class Composition(unittest.TestCase):
    def mutate(self, gate, edits, program=PROGRAM, **overrides):
        for before, after in edits:
            with self.subTest(before=before, after=after):
                self.assertEqual(program.count(before), 1)
                rows = composition.analyze(program.replace(before, after).encode(), DEPS, **dict(PARAMS, **overrides))
                self.assertEqual([d['id'] for d in rows], [gate])
                self.assertEqual(rows[0]['severity'], 'error')
                self.assertGreater(rows[0]['column'], 0)
                self.assertTrue(rows[0]['help_uri'].endswith('/05-api.md#qg-' + gate[2:]))
                self.assertTrue(rows[0]['formatted'].endswith(' | QG: ' + rows[0]['help_uri']))

    def test_graph(self):
        rows = _crate(TARGET, DEPS, 'src/liveprogram.rt') + _crate(PG, [], 'src/lib.rt')
        check_query(rows)
        self.assertIn('Composition OK:', run(rows)[1])
        self.assertEqual(run(rows, '--query', 'other')[0], 2)
        _attr(rows, TARGET)['stringListValue'].append('//bus:alias')
        self.assertIn('error QG405:', run(rows)[1])

    def test_foreign_binary_links_to_crate_but_owns_tests(self):
        name = '//postgres:live'
        root = _crate(TARGET, DEPS, 'src/liveprogram.rt') + _crate(PG, [], 'src/lib.rt')
        crate, tests = _crate(name, [TARGET, PG], 'src/live.rt')
        crate['rule']['name'] += '.crate'
        link = {'type': 'RULE', 'rule': {'name': name, 'ruleClass': '_hosted_binary', 'attribute': [
            {'name': 'crate', 'type': 'LABEL', 'stringValue': name + '.crate'}]}}
        for kind in ('_conditional_binary', '_hosted_binary'):
            link['rule']['ruleClass'] = kind
            self.assertEqual(run([crate, tests, link] + root)[0], 0)
            check_link([crate, tests, link] + root)
        for absent in ([crate, tests], [link, tests], [link, crate]):
            self.assertEqual(run(absent + root)[0], 2)
        _attr([crate], name + '.crate')['stringListValue'].remove(TARGET)
        with self.assertRaisesRegex(ValueError, 'link the checked program'):
            check_link([crate, tests, link] + root)
        _attr([link], name, 'crate')['stringValue'] = TARGET
        self.assertEqual(run(root + [link, tests, crate])[0], 2)

    def test_compiled_program_and_explicit_aliases(self):
        for text in (PROGRAM, PROGRAM.replace('ConnectPolicy', 'Policy').replace('ConnectError, Policy,',
                     'ConnectError, ConnectPolicy as Policy,'), PROGRAM.replace('let mut store', 'let mut journal')
                     .replace('&mut store', '&mut journal').replace('let mut view', 'let mut mv').replace('view.get(id', 'mv.get(id'),
                     PROGRAM.replace('dsn: &str', 'endpoint: &str', 1).replace('read_store(dsn,', 'read_store(endpoint,'),
                     PROGRAM.replace('::dtf_eventbus::publish_projected', '::dtf_eventbus::/*RabbitMQ*/publish_projected')):
            self.assertEqual(composition.analyze(text.encode(), DEPS, **PARAMS), [])
            shared = text.replace('"ReadModel"', '"Composed"')
            rows = composition.analyze(shared.encode(), DEPS, **dict(PARAMS, view=SHARED_VIEW))
            self.assertEqual([d['id'] for d in rows], ['QG310'])

    def test_store_bindings(self):
        self.mutate('QG404', [('"Composed"', '"Other"'), ('"ComposedCounts"', '"Other"'),
                              ('"Amount"', '"Version"'), ('"ReadModel"', '"Elsewhere"'),
                              ('event_store(dsn,', 'event_store("untrusted",'), ('Number, ct)', 'Number, &Cancellation::new())'),
                              ('codec, ct)?', 'codec, &Cancellation::new())?'), ('view.get(id, ct)', 'view.get([0; 16], ct)'),
                              ('view.get(id, ct)', 'Ok(None)'), ('open_view(policy, dsn, ct)', 'open_view(policy, "", ct)'),
                              ('Serializer::create_default', 'other::Serializer::create_default')])

    def test_only_exact_quoted_schema_names_collide(self):
        for writer, reader, expected in [('Composed', 'Composed2', []), ('ComposedX', 'Composed', []),
                                         ('Composed', 'composed', []), ('ComposedCounts', 'ReadModel', []),
                                         ('Amount', 'ReadModel', []), ('_Log', '_Log', ['QG310'])]:
            with self.subTest(writer=writer, reader=reader):
                source = PROGRAM.replace('"Composed"', f'"{writer}"').replace('"ReadModel"', f'"{reader}"')
                params = dict(PARAMS, schema=writer, view=reader + '.ComposedCounts.Amount')
                rows = composition.analyze(source.encode(), DEPS, **params)
                self.assertEqual([d['id'] for d in rows], expected)

    def test_shared_schema_requires_connected_factories(self):
        self.mutate('QG404', [('event_store(dsn,', 'event_store("",'), ('read_store(dsn,', 'read_store("",'),
                              ('read_store(dsn,', 'read_store(::dsn,'),
                              ('open_view(policy, dsn, ct)', 'open_view(policy, "", ct)'),
                              ('event_store(dsn, "Composed"', 'event_store(dsn, schema_name'),
                              ('read_store(dsn, "Composed"', 'read_store(dsn, schema_name')], SHARED, view=SHARED_VIEW)
        self.mutate('QG405', [('::dtf_eventbus::publish_projected', '::other::publish_projected')],
                    SHARED, view=SHARED_VIEW)
        self.mutate('QG406', [('dsn: dsn.to_string()', 'dsn: String::new()'),
                              ('&self.policy, &self.dsn, &ct', '&self.policy, "", &ct'),
                              ('&mut store, &mut handler', '&mut other, &mut handler')], SHARED, view=SHARED_VIEW)

    def test_actual_collision_does_not_hide_other_errors(self):
        for source in (SHARED, PROGRAM.replace('"Composed"', '"ReadModel"')):
            rows = composition.analyze(source.encode(), DEPS, **PARAMS)  # Original manifest is now stale.
            self.assertEqual([d['id'] for d in rows], ['QG310', 'QG404'])
        rows = _crate(TARGET, DEPS | {'//bus:alias'}, 'src/liveprogram.rt') + _crate(PG, [], 'src/lib.rt')
        code, out, err = run(rows, '--json', program=SHARED, view=SHARED_VIEW)
        self.assertEqual((code, err), (1, ''))
        self.assertEqual([d['id'] for d in json.loads(out)['diagnostics']], ['QG310', 'QG405'])

    def test_shared_schema_cli(self):
        rows = _crate(TARGET, DEPS, 'src/liveprogram.rt') + _crate(PG, [], 'src/lib.rt')
        base = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        doc = '/Docs/qg/04-storage.md#qg-310'
        for extra, expected in (([], 0), (['--deny-warnings'], 1)):
            code, out, err = run(rows, '--json', *extra, program=SHARED, view=SHARED_VIEW)
            self.assertEqual((code, err), (expected, ''))
            warning, = json.loads(out)['diagnostics']
            self.assertEqual((warning['id'], warning['severity']), ('QG310', 'warning'))
            line = SHARED.splitlines()[warning['line'] - 1]
            self.assertIn('read_store(', line)
            self.assertEqual(warning['column'], line.index('"Composed"') + 1)
            self.assertIn('"Composed"', warning['message'])
            self.assertEqual(warning['help_uri'], base + 'master' + doc)
            self.assertEqual(warning['help'], base + '86813b39ba50c00189b926cfbf6f0d57c764bc05' + doc)
            self.assertEqual(warning['formatted'], warning['message'] + ' | QG: ' + warning['help_uri'])
            code, out, err = run(rows, *extra, program=SHARED, view=SHARED_VIEW)
            self.assertEqual((code, err), (expected, ''))
            self.assertTrue(out.endswith(f": warning QG310: {warning['formatted']} ({warning['help']})\n"))

    def test_bus_and_receipt(self):
        self.mutate('QG405', [('::dtf_eventbus::publish_projected', '::other::publish_projected'),
                              ('::dtf_eventbus::publish_projected', 'crate::dtf_eventbus::publish_projected'),
                              ('::dtf_eventbus::publish_projected', 'return ::dtf_eventbus::publish_projected'),
                              ('use dtf_postgres::Error;', 'use dtf_postgres::Error; use rabbit_mq::Channel as C;'),
                              ('struct Counts;', 'struct Counts; struct MassTransit;'),
                              ('wrong_context, event).map_err(OpenError::Store)', 'wrong_context, event).or(Ok(Vec::new()))'),
                              ('fn wrong_context() -> Error {', 'fn wrong_context() -> Error { let _x = ::dtf_eventbus::publish_projected;')])

    def test_projection_and_connection(self):
        self.mutate('QG406', [('(&Counts,', '(&Other,'), ('&mut store, &mut handler', '&mut other, &mut handler'),
                              ('&mut handler, wrong_context', '&mut other, wrong_context'),
                              ('wrong_context, event)', 'wrong_context, &event.clone())'),
                              ('policy: *policy', 'policy: *other'), ('dsn: dsn.to_string()', 'dsn: String::new()'),
                              ('impl DomainEventHandler<Counts>', 'impl DomainEventHandler<Other>'),
                              ('::dtf_eventbus::with_scope', 'other::with_scope'),
                              ('view.get(event.id(), &ct)', 'view.get([0; 16], &ct)'),
                              ('view.upsert_if_newer', 'view.upsert'), ('|view| {', '|view| { return Ok(());'),
                              ('id: event.id(), version:', 'id: [0; 16], version:'),
                              ('&mut store, &mut handler', '&mutstore, &muthandler'),
                              ('&self.policy, &self.dsn, &ct', '&self.policy, "", &ct')])

    def test_untrusted_or_unlisted(self):
        for extra in ('type Value = i32;', 'mod dtf_eventbus {}', 'use other as dtf_eventbus;', 'use dtf_seedworks::*;',
                      'fn hidden() {}', '#[cfg(test)] fn hidden() {}', 'fn deliver() {}', 'struct OtherEventHandler;'):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                composition.analyze((PROGRAM + '\n' + extra).encode(), DEPS, **PARAMS)
        for field, wrong in [('schema', ''), ('view', 'Read.Amount'), ('value', ''), ('context', 'Bogus'),
                             ('handler', 'Missing'), ('command', 'find'), ('query', 'absent')]:
            with self.subTest(field=field), self.assertRaises(ValueError):
                composition.analyze(PROGRAM.encode(), DEPS, **{**PARAMS, field: wrong})


if __name__ == '__main__':
    graph = [json.loads(line) for line in Path(sys.argv[1]).read_text(encoding='utf-8').splitlines()]
    check_link(graph)
    check_query(graph)
    print('Composition query OK: six direct dependencies, five edge substitutions and two malformed dumps rejected')
