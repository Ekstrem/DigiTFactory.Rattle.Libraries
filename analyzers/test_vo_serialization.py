"""Compiled QG-311 clients and separate syntax-only controls for the local data flow."""

import io
import json
import unittest
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from parity import vo_serialization as clients
from . import vo_serialization as check


def scan(body, **others):
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, content in {'input.rt': body, **others}.items():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding='utf-8')
        return check.analyze(root)


def cli(root, *args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = check.main([str(root), *args])
    return status, out.getvalue(), err.getvalue()


IMPORTS = '''use dtf_seedworks::{AggregateResult, DomainEvent, Model, Values, ValueObject};
use dtf_serialization::{json::{self, stringify, Json}, Scalar, Serializer, ScalarCodec};
'''
RAW = 'fn save(data: &Values<Scalar>) { json::stringify(&flatten(data)); }'


class Serialization(unittest.TestCase):
    def test_compiled_clients(self):
        cases = clients.inventory()
        self.assertEqual(Counter((gates, status) for gates, status, _ in cases.values()),
                         {(('311',), 'допуск'): 9, (('311',), 'отказ'): 11})
        report = check.analyze(clients.SRC)
        self.assertEqual(report['files'], ['clean/inputs.rt', 'violations.rt'])
        self.assertEqual(report['sinks'], 16)
        expected = [
            ('values', 'Values', 1, 5), ('delta', 'DomainEvent::changes', 1, 5),
            ('snapshot', 'Model::values', 2, 5), ('renamed', 'Values', 4, 5),
            ('manual', 'DomainEvent::changes', 5, 5), ('field', 'Values', 1, 5),
            ('iterator', 'Model::values', 2, 5), ('insert', 'DomainEvent::changes', 5, 5),
            ('function_alias', 'Model::values', 2, 5), ('member', 'ValueObject', 1, 5),
            ('payload', 'ValueObject', 2, 32),
        ]
        self.assertEqual({'vo_' + row[0] for row in expected}, {n for n, (_, kind, _) in cases.items() if kind == 'отказ'})
        actual = []
        for d in report['diagnostics']:
            self.assertEqual((d['id'], d['severity'], d['path'], d['rule']),
                             ('QG311', 'error', 'violations.rt', 'raw-vo-json'))
            self.assertTrue(d['help_uri'].endswith('/04-storage.md#qg-311'))
            self.assertIn('Serializer::serialize', d['message'])
            self.assertEqual(d['formatted'], d['message'] + ' | QG: ' + d['help_uri'])
            file, first = cases[d['function']][2].split('#L')
            self.assertEqual(file, 'vo_serialization/src/' + d['path'])
            actual.append((d['function'].removeprefix('vo_'), d['origin'], d['line'] - int(first), d['column']))
        self.assertEqual(actual, expected)

    def test_warning_free_cli(self):
        clean = clients.SRC / 'clean'
        self.assertEqual(cli(clean), (0, 'QG311: 1 files, 5 JSON calls, 0 errors, 0 files excluded\n', ''))
        status, out, err = cli(clean, '--json')
        self.assertEqual((status, err, json.loads(out)['diagnostics']), (0, '', []))

    def test_failure_cli(self):
        status, out, err = cli(clients.SRC, '--json')
        self.assertEqual((status, err), (1, ''))
        self.assertEqual(json.loads(out), check.analyze(clients.SRC))
        status, out, err = cli(clients.SRC)
        self.assertEqual((status, err, out.count('error QG311:')), (1, '', 11))
        self.assertIn('violations.rt:16:5: error QG311:', out)

    def test_untrusted_call_is_not_an_envelope(self):
        body = IMPORTS + '''struct Writer;
fn fake(v: &Values<Scalar>, wire: &Writer) { stringify(&Json::String(wire.serialize(v)?)); }
fn helper(v: &Values<Scalar>) { stringify(&Json::String(serialize(v)?)); }
fn mix(v: &Values<Scalar>, trusted: &Serializer<ScalarCodec>) {
    let safe = trusted.serialize(v)?;
    stringify(&bundle(safe, raw(v)));
}
fn local(v: &Values<Scalar>) {
    struct Serializer;
    stringify(&Json::String(Serializer::serialize(v)?));
}
fn approved(v: &Values<Scalar>, trusted: &Serializer<ScalarCodec>) {
    let alias = trusted;
    stringify(&Json::String(alias.serialize(v)?));
    stringify(&Json::String(Serializer::serialize(trusted, v)?));
}
'''
        report = scan(body)
        self.assertEqual(report['sinks'], 6)
        self.assertEqual([d['function'] for d in report['diagnostics']], ['fake', 'helper', 'mix', 'local'])

    def test_imports_types_and_functions(self):
        body = '''use dtf_seedworks::Values as Slots; use dtf_serialization as wire;
use wire::json::{self as out, stringify as write};
type Update = Slots<wire::Scalar>;
fn write_all(input: &Update) {
    type Alias = Update;
    let data: &Alias = input;
    let emit = write;
    emit(&raw(data)); out::stringify(&raw(input));
}
mod nested {
    use dtf_seedworks::*; use dtf_serialization::json::*;
    fn save(e: &DomainEvent<Flag>) { stringify(&convert(e.changes())); }
}
'''
        report = scan(body)
        self.assertEqual([(i['function'], i['origin']) for i in report['diagnostics']],
                         [('write_all', 'Values'), ('write_all', 'Values'), ('save', 'DomainEvent::changes')])

    def test_unknown_dto_and_local_json_are_not_the_library(self):
        body = IMPORTS + '''struct Dto;
fn same_names(d: Dto, value_objects: &str) {
    // stringify(values.changes());
    stringify(&d.changes()); stringify(&d.values()); stringify(&Json::String("ValueObjects".to_string()));
    stringify(&Json::String(value_objects.to_string()));
}
fn shadow(v: &Values<Scalar>, stringify: fn(&Json)) { stringify(&raw(v)); }
fn fake(v: &Values<Scalar>) { mod json {} json::stringify(&raw(v)); }
fn other(v: &Values<Scalar>) { unrelated::json::stringify(&raw(v)); }
fn local(v: &Values<Scalar>) { let render = |v| v; render(&raw(v)); }
'''
        report = scan(body)
        self.assertEqual((report['sinks'], report['diagnostics']), (4, []))

    def test_parameters_members_and_bound_types(self):
        body = IMPORTS + '''struct Row { data: Values<Scalar>, envelope: Serializer<ScalarCodec> }
impl Row {
    fn send(&self) {
        stringify(&Json::String(self.envelope.serialize(&self.data)?));
        stringify(&flatten(&self.data));
    }
}
fn one<T: ValueObject>(x: &T) { stringify(&map(x)); }
fn two<T>(x: T) where T: ValueObject { stringify(&map(x)); }
fn three(x: &impl ValueObject) { stringify(&map(x)); }
fn four(x: &Option<Scalar>) { stringify(&map(x)); }
fn five(e: &AggregateResult<Scalar>) {
    stringify(&flatten(e.changes())); stringify(&flatten(e.candidate().values()));
    stringify(&flatten(e.event()?.changes()));
}
'''
        result = scan(body)
        self.assertEqual(result['sinks'], 9)
        self.assertEqual([d['origin'] for d in result['diagnostics']],
                         ['Values'] + ['ValueObject'] * 4 + ['AggregateResult::changes', 'Model::values', 'DomainEvent::changes'])

    def test_match_loop_closure_and_rebinding(self):
        body = IMPORTS + '''fn save(m: &Model<Scalar>, dto: &Json) {
    let values = m.values();
    if let Some(slot) = values.get("member") { stringify(&raw(slot)); }
    values.iter().for_each(|(key, item)| { stringify(&raw(item)); });
    let mut list = Vec::new();
    for (name, value) in values { list.push(raw(value)); }
    stringify(&Json::Array(list));
    let mut selected = Json::Null;
    if enabled { selected = raw(values); } else { selected = Json::Null; }
    stringify(&selected);
    { let values = dto; stringify(values); }
    stringify(&raw(values));
    let values = dto; stringify(values);
}
'''
        result = scan(body)
        self.assertEqual((result['sinks'], [d['line'] for d in result['diagnostics']]), (7, [5, 6, 9, 12, 14]))

    def test_decode_restores_raw_data_and_nested_writes_are_separate(self):
        body = IMPORTS + '''fn convert(wire: &Serializer<ScalarCodec>, input: &str) {
    let unpacked = wire.deserialize(input)?;
    let data = wire.serialize(&unpacked)?;
    stringify(&Json::String(data));
    stringify(&Json::String(stringify(&flatten(&unpacked))?));
    stringify(&flatten(&wire.deserialize_with_legacy(input)?));
}'''
        report = scan(body)
        self.assertEqual([(d['line'], d['column']) for d in report['diagnostics']], [(7, 5), (7, 29), (8, 5)])

    def test_source_exclusions_and_independent_files(self):
        repeated = IMPORTS + RAW
        report = scan(repeated + '\n#[cfg(test)] mod tests { ' + repeated + ' }\n#[test] ' + RAW.replace('save', 'test'),
                      **{'Other.Storage/model.rt': repeated, 'tests.rt': repeated, 'Other.IntegrationTests/lib.rt': repeated,
                         'Other.Domain.Tests/lib.rt': repeated, 'generated.rt': '// <auto-generated>\n' + repeated})
        self.assertEqual(report['files'], ['Other.Storage/model.rt', 'input.rt'])
        self.assertEqual([d['path'] for d in report['diagnostics']], report['files'])
        self.assertEqual(len(report['excluded']), 4)

    def test_bad_input_is_not_a_pass(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for content in [None, b'fn missing(', b'\xff', b'#[test] fn unit() {}']:
                if content is not None:
                    (root / 'input.rt').write_bytes(content)
                with self.subTest(content=content):
                    status, out, err = cli(root, '--json')
                    self.assertEqual((status, out), (2, ''))
                    self.assertTrue(err)
            self.assertEqual(cli(root / 'input.rt')[0], 2)
            self.assertEqual(cli(root / 'missing')[0], 2)


if __name__ == '__main__':
    unittest.main()
