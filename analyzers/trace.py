"""QG-601: join the reviewed Journal trace to a fresh Bazel graph, ASTs and native results.

This is a closed technical profile, not a Markdown parser. A manifest is data,
never a source of file names, syntax patterns, commands or test exemptions.
"""

import argparse
import json
import re
import sys
from pathlib import Path

from . import actions, actor, application, coverage, dependencies, dto, naming, provider, reachability, read_models
from .actions import _form, _require, _struct, _Violation
from .catalog import diagnostic
from .crosscutting import generated
from .syntax import Source, children, field, path, position, qualified, text, walk


WITNESS = 'http_trace_record_delta_to_find_response'
TEST_CRATE = 'dtf_journal_integration_tests'
CHAIN = ['journal_api::Program::Program::handle', 'journal_api::Program::Program::dispatch',
         'journal_api::CommandController::CommandController::post', 'journal_application::record',
         'journal_services::JournalProvider::record', 'journal_services::provider::submit']
# Only integration tests link both the HTTP frontend and the projection here.
CRATES = {
    'Api': ('journal_api', 'lib', ('Application', 'Domain', 'DomainServices', 'InternalContracts')),
    'Application': ('journal_application', 'handlers', ('Domain', 'DomainServices', 'InternalContracts')),
    'DomainServices': ('journal_services', 'JournalProvider', ('Domain', 'InternalContracts')),
    'Domain': ('journal_domain', 'IJournal', ()),
    'InternalContracts': ('journal_contracts', 'Record', ()),
    'Storage': ('journal_storage', 'projection', ('Domain', 'InternalContracts')),
    'IntegrationTests': (TEST_CRATE, 'lib', ('Api', 'Application', 'Domain', 'DomainServices', 'InternalContracts', 'Storage')),
}
LIBRARIES = {'//seedworks:dtf_seedworks': set(CRATES),
             '//eventbus:dtf_eventbus': {'Api', 'Application', 'DomainServices', 'IntegrationTests'},
             '//testing:dtf_testing': {'Storage', 'IntegrationTests'}}


def contract(data):
    value = json.loads(data, object_pairs_hook=dependencies._unique, parse_constant=dependencies._invalid_constant)
    if not isinstance(value, dict) or not value or not all(
            name and isinstance(row, dict) and row and all(key and isinstance(v, str) and v for key, v in row.items())
            for name, row in value.items()):
        raise ValueError('Expected named trace sections with nonempty string fields')
    return value


def _literal(token):
    _require(re.fullmatch(r'"[a-zA-Z0-9._/{}-]+"', token), 'Expected a direct profile string literal')
    return token[1:-1]


def _initializer(expr, key):
    return next((field(item, 'value') for item in children(field(expr, 'body'))
                 if text(field(item, 'field')) == key), None)


class Trace:
    def __init__(self, root):
        self.root = root
        self.modules = {}
        self.links = {}
        self.paths = {}
        self.site = {}
        self.rule = 'graph'

    def at(self, rule, file, node=None):
        self.rule = rule
        self.site = {'path': file.relative_to(self.root).as_posix(), **(position(node) if node else {})}

    def link(self, name, values):
        self.links[name] = dict(values=values, **self.site)

    def file(self, layer, stem=None):
        return self.root / 'src' / ('Journal.' + layer) / ((stem or CRATES[layer][1]) + '.rt')

    def source(self, layer, stem=None):
        file = self.file(layer, stem)
        if file not in self.modules:
            if file.is_symlink() or not file.is_file():
                raise ValueError(f'Expected a regular module: {file}')
            s = Source(file.read_bytes())
            if generated(s):
                raise ValueError(f'Generated trace module: {file}')
            if layer != 'IntegrationTests':
                for n in walk(s.tree.root_node):
                    if n.type in ('attribute_item', 'inner_attribute_item') and not re.fullmatch(
                            r'#!\[dialect\(Rust\)\]|#\[derive\([\w, ]+\)\]', text(n)):
                        raise ValueError(f'Unsupported trace attribute in {file}')
                    if n.type in ('macro_definition', 'use_wildcard', 'extern_crate_declaration'):
                        raise ValueError(f'Unsupported trace binding in {file}')
                    if n.type == 'function_item' and (n.parent.type not in ('source_file', 'declaration_list')
                            or s.functions.get(qualified(n)) != n):
                        raise ValueError(f'Nested or ambiguous trace function in {file}')
            self.modules[file] = s
        return self.modules[file]

    def fn(self, rule, layer, name, stem=None):
        s = self.source(layer, stem)
        fn = s.functions.get(name)
        self.at(rule, self.file(layer, stem), field(fn, 'name') or s.tree.root_node)
        _require(fn, f'Missing {name}')
        return fn

    def body(self, rule, layer, name, expected, stem=None):
        fn = self.fn(rule, layer, name, stem)
        # Compare tokens, not text or a substring in a helper, comment or literal.
        reference = Source(('fn check() {' + expected + '}').encode()).functions['check']
        _require(_form(field(fn, 'body')) == _form(field(reference, 'body')), f'Changed data flow in {name}')
        return fn

    def gate(self, rule, file, report):
        if report['diagnostics']:
            issue = report['diagnostics'][0]
            self.at(rule, file)
            self.site.update({k: issue[k] for k in ('line', 'column') if k in issue})
            if 'path' in issue and Path(issue['path']).name == issue['path']:
                self.site['path'] = file.with_name(issue['path']).relative_to(self.root).as_posix()
            raise _Violation(issue['id'] + ': ' + issue['message'])

    def graph(self, lines):
        packages = dependencies._packages(self.root)
        roots = {}
        deps = dependencies._rules(lines, packages, roots=roots)
        by_layer = {layer: label + ':' + CRATES[layer][0] for label, layer in packages.items() if layer in CRATES}
        if self.root.name != 'BC-Journal' or by_layer.keys() != CRATES.keys():
            raise ValueError('Expected Journal trace targets')
        for layer, (_, stem, edges) in CRATES.items():
            label = by_layer[layer]
            if roots.get(label) != stem + '.rt' or sum(k.partition(':')[0] == label.partition(':')[0] for k in deps) != 1:
                raise ValueError(f'Expected the unique {label} root {stem}.rt')
            self.at('graph', self.file(layer))
            local = {dep for dep in deps[label] if dep.partition(':')[0] in packages}
            required = {dep for dep, layers in LIBRARIES.items() if layer in layers}
            _require(local == {by_layer[key] for key in edges} and required <= deps[label],
                     f'Unexpected Journal dependencies of {label}')
        self.gate('dependencies', self.file('Domain'), dependencies.analyze(self.root, lines))
        graph = reachability.analyze(self.root, lines, ['journal_api::Api::handle'])
        if graph['gaps']:
            raise ValueError('Indirect or unresolved provider path')
        self.at('reachability', self.file('Api', 'Program'))
        self.paths = graph['paths']
        ctor = 'journal_services::JournalProvider::new'
        _require(not graph['diagnostics'] and self.paths == {
            CHAIN[-1]: CHAIN, CHAIN[-2]: CHAIN[:-1], ctor: CHAIN[:3] + [ctor]}, 'Missing direct API to provider path')

    def route(self, command):
        key, name = ('command', 'CommandController') if command else ('query', 'QueryController')
        fn = self.fn(key, 'Api', name + '::route', name)
        node = children(field(fn, 'body'))[0]  # actions already required a single route expression
        route = _struct(node, 'Route')
        profile = _initializer(node, 'profile')
        versioned = _struct(profile, 'Profile :: Versioned')
        _require(set(route) == {'operation_id', 'method', 'path', 'profile'} and route['method'] == 'Method :: Post'
                 and set(versioned) == {'api_version', 'operation'}, 'Expected a versioned POST')
        result = dict(operationId=_literal(route['operation_id']), method='POST', uri=_literal(route['path']),
                      apiVersion=_literal(versioned['api_version']))
        op = _initializer(profile, 'operation')
        if command:
            resource, = actions._call(op, 'Operation :: Command', 1)
            result.update(role='Command', resource=_literal(_form(resource)))
        else:
            query = _struct(op, 'Operation :: QueryFilter')
            _require(set(query) == {'uri_name', 'schema'}, 'Expected query resource and filter')
            result.update(role='QueryFilter', resource=_literal(query['uri_name']), schema=_literal(query['schema']))
        self.link(key, result)

    def frontend(self):
        program = self.file('Api', 'Program')
        self.gate('dispatch', program, actions.analyze(program, 'Program::dispatch'))
        self.gate('actor', program, actor.analyze(program, 'Program::dispatch'))
        self.route(True)
        self.route(False)
        fn = self.fn('response', 'Api', 'Program::dispatch', 'Program')
        _, arms = actions._match(children(field(fn, 'body'))[-1])
        for key, fields in [('"Record"', ['version']), ('"Find"', ['amount', 'version'])]:
            tail = children(arms[key])[-1]
            self.at('response', program, tail)
            macro, = actions._call(tail, 'Ok', 1)
            pattern = '{{' + ','.join('"' + k + '":{}' for k in fields) + '}}'
            _require(text(children(children(macro)[-1])[0]) == json.dumps(pattern),
                     f'{key}: expected the exact JSON response field names and order')
        flt = self.source('Api', 'Filter')
        self.at('filter', self.file('Api', 'Filter'), flt.tree.root_node)
        _require(_form(flt.tree.root_node) == 'pub struct Filter { pub minimum : i32 }', 'Expected Filter.minimum: i32')

    def contracts(self):
        root = self.file('InternalContracts')
        self.gate('contracts', root, dto.analyze(root, ['Record=Recorded'], ['Find=Found:RecordReadModel'],
                                                ['RecordReadModel=amount:i32,version:i64'], ['AmountDeltaEvent']))
        self.gate('read-model', root, read_models.analyze(root, 'JournalContext', ['RecordReadModel']))
        types, _ = dto._index(root)
        for name in ('Record', 'Recorded', 'AmountDeltaEvent', 'RecordReadModel', 'Find', 'Found'):
            mod, node = types[name]
            self.at('columns', mod.file, field(node, 'name'))
            fields = dto._fields(types[name])
            _require(fields and all(fields.values()), f'Expected scalar columns in {name}')
            self.link(name, fields)
        # The same context must identify both the domain VO and the public read model.
        descriptions = []
        for layer, name in [('InternalContracts', 'JournalContext'), ('Domain', 'Amount')]:
            fn = self.fn('context', layer, name + '::description', name)
            body = children(field(fn, 'body'))
            _require(len(body) == 1 and _form(field(fn.parent.parent, 'trait')) == 'BoundedContext', 'Expected explicit context')
            fields = _struct(body[0], 'Context')
            _require(set(fields) == {'name', 'microservice_version'}, 'Expected context name and version')
            descriptions.append(dict(name=_literal(fields['name']), version=fields['microservice_version']))
        _require(descriptions[0] == descriptions[1], 'Different context name or version across layers')
        self.link('context', descriptions[0])

    def write(self):
        app = self.file('Application')
        self.gate('handler', app, application.analyze(app, 'journal_services', 'journal_contracts',
                                                     ['record=Record:JournalProvider:record'], ['query']))
        self.body('port', 'DomainServices', 'JournalProvider::new', 'Self { queue, store, listener }')
        self.body('port', 'DomainServices', 'JournalProvider::record', '''
            let mut reader = self.store.lock().map_err(|_| DeliveryError::Closed)?;
            provider::submit(self.queue, &mut *reader, self.listener, input, metadata, ct)''')
        report = provider.analyze(self.file('DomainServices', 'provider'), 'journal_domain', 'journal_contracts',
                                  ['submit=Record:record:expected'])
        self.gate('provider', self.file('DomainServices', 'provider'), report)
        self.body('arguments', 'DomainServices', 'submit', '''
            let provider = AggregateProvider::new(queue, repo, listener);
            provider.execute(input.id, Version::Expected(input.expected), ct, |old| record(old, metadata, input.amount))''',
                  'provider')
        entry, = report['providers']
        self.link('handled', dict(command=entry['request'], operation='journal_domain::' + entry['operation'],
                                  expected=entry['request'] + '.' + entry['version'], input=entry['request'] + '.amount'))
        self.body('value-object', 'Domain', 'Amount::context', 'Self::description()', 'Amount')
        self.body('value-object', 'Domain', 'Amount::create_instance', 'Self(value)', 'Amount')
        self.body('value-object', 'Domain', 'Amount::value', 'self.0', 'Amount')
        fn = self.fn('aggregate', 'Domain', entry['operation'])
        domain = self.source('Domain')
        imports = domain.imports.get(domain.tree.root_node, {})
        _require(imports.get('Field') == 'Amount::Amount' and imports.get('AggregateOperation') == 'dtf_seedworks::AggregateOperation'
                 and 'mod Amount ;' in [_form(n) for n in children(domain.tree.root_node)]
                 and _form(field(fn, 'parameters')) == '( old : & Model < Field > , metadata : Command , amount : i32 )'
                 and _form(field(fn, 'return_type')) == 'AggregateResult < Field >', 'Expected the original record signature')
        literals = [text(n) for n in walk(field(fn, 'body')) if n.type == 'string_literal']
        _require(len(literals) == 1, 'Expected one changed VO key')
        key = _literal(literals[0])
        self.body('aggregate', 'Domain', entry['operation'], f'''
            let next = old.candidate(metadata).with("{key}", Some(Field::create_instance(amount)));
            AggregateOperation::commit(old, &next).validator(&Advance).validate_state(&positive).finish()''')
        return key

    def read(self, key):
        decode = self.body('delta', 'Storage', 'decode', f'''
            let amount = match event.changes().get(&"{key}".to_string()) {{
                Some(Some(value)) => Some(value.value()), None => None,
                Some(None) => return Err(FixtureError::InvalidDelta),
            }};
            Ok(AmountDeltaEvent {{ amount }})''')
        _require(_form(field(decode, 'parameters')) == '( event : & DomainEvent < Field > )'
                 and _form(field(decode, 'return_type')) == 'Result < AmountDeltaEvent , FixtureError >',
                 'Decode a domain event, not command data or a receipt')
        storage = self.source('Storage')
        imports = storage.imports.get(storage.tree.root_node, {})
        _require(all(imports.get(k) == v for k, v in dict(DomainEvent='dtf_seedworks::DomainEvent',
                 Field='journal_domain::Field', View='dtf_testing::View',
                 AmountDeltaEvent='journal_contracts::AmountDeltaEvent::AmountDeltaEvent').items()),
                 'Expected the linked domain, event payload and view')
        self.link('event', dict(envelope='DomainEvent<Field>', command=self.links['handled']['values']['command'],
                                changedVO=key, decoded='AmountDeltaEvent.amount'))
        self.body('factory', 'Storage', 'amounts', 'View::new(project)')
        self.body('projection', 'Storage', 'project', '''let delta = decode(event)?;
            delta.amount.or_else(|| previous.copied()).ok_or(FixtureError::InvalidDelta)''')
        self.body('row', 'InternalContracts', 'RecordReadModel::from', 'Self { amount: row.data, version: row.version }',
                  'RecordReadModel')
        self.link('projection', dict(factory='journal_storage::amounts', key='Row.id', absent='preserve', null='InvalidDelta',
                                     amount='Row.data', version='Row.version'))
        self.body('query-handler', 'Application', 'query', 'Ok(view.get(id, ct)?.filter(|row| row.data >= minimum))')
        self.body('selection', 'InternalContracts', 'Found::from', 'Self { amount: row.amount, version: row.version }', 'Found')
        self.link('selection', dict(amount='RecordReadModel.amount', version='RecordReadModel.version',
                                    filter='amount >= Find.minimum'))

    def executed(self, log):
        tests = self.source('IntegrationTests', 'tests')
        functions = list(naming.test_functions(tests))
        names = [path(field(f, 'name')) for f in functions]
        if len(set(names)) != len(names) or not all(naming.bare_test(f) and f.parent == tests.tree.root_node for f in functions):
            raise ValueError('Expected unique, unconditional Journal integration tests')
        coverage._executed(log, TEST_CRATE, names)
        self.at('witness', self.file('IntegrationTests', 'tests'))
        _require(WITNESS in names, 'Missing the native HTTP trace')
        fn = functions[names.index(WITNESS)]
        self.at('witness', self.file('IntegrationTests', 'tests'), field(fn, 'name'))
        # A success line for an empty test or a stale, unrelated test body is not sufficient.
        # These are structural anchors, not a proof of execution of every branch.
        body = field(fn, 'body')
        _require(not any(n.type in ('return_expression', 'break_expression', 'continue_expression', 'function_item')
                         for n in walk(body)), 'Unexpected early exit or nested function in the trace')
        imports = tests.imports.get(tests.tree.root_node, {})
        _require(all(imports.get(k) == v for k, v in dict(Api='journal_api::Api', amounts='journal_storage::amounts',
                     decode='journal_storage::decode', CommandQueue='dtf_eventbus::CommandQueue').items()),
                 'Exercise the linked API, queue and projection')
        loops = [n for n in walk(body) if n.type == 'for_expression']
        _require(len(loops) == 2 and _form(field(loops[1], 'value')) == '0 .. 2', 'Expected commands and repeated reads')
        cases = children(field(loops[0], 'value'))
        _require([_form(n) for n in cases] == ['( 0 , 42 , 11 , 17 , Some ( 17 ) )',
                                                '( 42 , 50 , 12 , 17 , None )', '( 50 , 93 , 13 , 23 , Some ( 23 ) )'],
                 'Expected a new value, an empty delta and a replacement')
        def milestones(scope, program):
            wanted = field(Source(('fn run(){' + program + '}').encode()).functions['run'], 'body')
            actual = iter(_form(n) for n in children(scope))
            for statement in children(wanted):
                _require(_form(statement) in actual, 'Missing or reordered native trace check: ' + text(statement))

        milestones(field(loops[0], 'body'), '''
            let reply = client.request("POST", RECORD, Some(WRITE), body.as_bytes()).unwrap();
            let event = saved.try_recv().unwrap();
            assert_eq!(event, decision);
            assert_eq!(event.recorded_key(), dtf_seedworks::ComplexKey::new(id, version, [token; 16]));
            assert_eq!(decode(&event).unwrap().amount, delta);
            let early = client.request("POST", FIND, Some(READ), FILTER).unwrap();
            assert_eq!(early.body, prior_body);
            release.send(()).unwrap();
            assert_eq!(applied.recv_timeout(Duration::from_secs(5)).unwrap(), event);
            assert_eq!(rows.get(&id), Some(&(version, amount)));''')
        milestones(field(loops[1], 'body'), '''
            let found = client.request("POST", FIND, Some(READ), FILTER).unwrap();
            assert_eq!(found.status, 200);
            assert_eq!(found.body, prior_body);''')
        milestones(body, '''queue.shutdown(); assert_eq!(stamps, 3);
            store.lock().unwrap().rebuild(&mut clean).unwrap(); assert_eq!(live.inner.rows(), clean.rows());''')
        return dict(test=TEST_CRATE + '::tests::' + WITNESS, **self.site)


def analyze(root, lines, manifest, log):
    expected = contract(manifest)
    trace = Trace(root)
    issues, native = [], None
    try:
        trace.graph(list(lines))
        trace.frontend()
        trace.contracts()
        key = trace.write()
        trace.read(key)
        native = trace.executed(log)
    except _Violation as exc:
        issues.append(diagnostic('QG601', str(exc), rule=trace.rule, **trace.site))
    else:
        for section in sorted(expected.keys() | trace.links.keys()):
            actual = trace.links.get(section, {})
            if expected.get(section) != actual.get('values'):
                site = {k: v for k, v in actual.items() if k != 'values'}
                issues.append(diagnostic('QG601', f'Contract mismatch: {section}', rule='contract', section=section, **site))
    return dict(links=trace.links, paths=trace.paths, native=native, diagnostics=issues)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('query', type=Path)
    parser.add_argument('--contract', type=Path, required=True)
    parser.add_argument('--log', type=Path, required=True)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        with args.query.open(encoding='utf-8') as lines:
            report = analyze(args.root, lines, args.contract.read_text(encoding='utf-8'), args.log.read_text(encoding='utf-8'))
    except (ValueError, OSError, RecursionError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    elif report['diagnostics']:
        for issue in report['diagnostics']:
            print(f'QG601 {issue["rule"]} {issue.get("path", args.contract)}:{issue.get("line", 1)}: {issue["formatted"]}')
    else:
        print(f'QG601 trace OK: {len(report["links"])} sections, Record -> Amount -> RecordReadModel -> Find/Found; '
              + report['native']['test'])
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
