"""Independent manifests, compiled counterexamples and mutations of the real contract package."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory

from parity import dto as cases
from . import dto


JOURNAL = cases.ROOT.parents[2] / 'identity/BC-Journal/src/Journal.InternalContracts/Record.rt'
ARGS = (['Record=Recorded'], ['Find=Found:RecordReadModel'], ['RecordReadModel=amount:i32,version:i64'],
        ['AmountDeltaEvent'])


class Contracts(unittest.TestCase):
    def cli(self, file, *flags):
        out, err = io.StringIO(), io.StringIO()
        args = [str(file), *flags]
        for key, items in zip(('command', 'query', 'columns', 'event'), ARGS):
            for item in items:
                args.extend(['--' + key, item])
        with redirect_stdout(out), redirect_stderr(err):
            rc = dto.main(args)
        return rc, out.getvalue(), err.getvalue()

    def copy(self, *changes):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name) / JOURNAL.parent.name
        folder.mkdir()
        for file in JOURNAL.parent.glob('*.rt'):
            (folder / file.name).write_bytes(file.read_bytes())
        for name, old, new in changes:
            file = folder / (name + '.rt')
            data = file.read_text(encoding='utf-8')
            self.assertEqual(data.count(old), 1)
            file.write_text(data.replace(old, new), encoding='utf-8')
        return folder / JOURNAL.name

    def test_journal_requires_all_sources_both_roles_and_concrete_selection(self):
        rc, out, err = self.cli(JOURNAL, '--deny-warnings', '--json')
        self.assertEqual((rc, err), (0, ''))
        self.assertEqual(json.loads(out), {
            'requests': {'Record': ['CommandRequest', 'Recorded', None], 'Find': ['QueryRequest', 'Found', 'RecordReadModel']},
            'columns': {'RecordReadModel': {'amount': 'i32', 'version': 'i64'}},
            'events': ['AmountDeltaEvent'], 'diagnostics': []})

    def test_each_compiled_client_has_its_exact_outcome_position_and_severity(self):
        actual = dto.analyze(cases.ROOT, *cases.ARGS)['diagnostics']
        inventory = cases.inventory()
        self.assertEqual(len(inventory), 25)
        self.assertEqual(len(actual), 21)
        lines = cases.ROOT.read_text(encoding='utf-8').splitlines()
        special = {'ActorInQuery': 'actor:', 'FromClient': 'client_id:', 'FromOwner': 'owner_id:', 'FromSubject': 'r#subject:'}
        for key, (gates, kind, _) in inventory.items():
            name = key.removeprefix('dto_')
            if gates == ('205',):
                name = cases.QUERIES[name]
            with self.subTest(case=key):
                hits = [d for d in actual if d['contract'] == name]
                if kind == 'допуск':
                    self.assertFalse(hits)
                    continue
                row, = hits
                n, line = next((i, line) for i, line in enumerate(lines, 1) if line.startswith('pub struct ' + name + ' ')
                               or line.startswith('pub struct ' + name + '(') or line == 'pub struct ' + name + ';')
                self.assertEqual((row['path'], row['line'], row['column']),
                                 ('Cases.rt', n, line.index(special.get(name, name)) + 1))
                self.assertEqual((row['id'], row['severity']), ('QG' + gates[0], 'error' if kind == 'отказ' else 'warning'))
                self.assertTrue(row['help_uri'].endswith('.md#qg-' + gates[0]))
                self.assertTrue(row['formatted'].endswith(' | QG: ' + row['help_uri']))

    def test_same_change_on_both_sides_is_still_checked_against_columns(self):
        file = self.copy(('Found', 'amount: i32', 'amount: u32'), ('RecordReadModel', 'amount: i32', 'amount: u32'))
        self.assertEqual(self.cli(file)[0], 0)
        rc, out, err = self.cli(file, '--deny-warnings')
        self.assertEqual((rc, err), (1, ''))
        self.assertIn('warning QG205: Expected direct field mapping', out)
        self.assertIn('03-application.md#qg-205', out)

    def test_missing_model_marker_or_event_cannot_be_substituted_by_an_import(self):
        for edit in [('RecordReadModel', 'impl ReadModel<JournalContext> for RecordReadModel {}', ''),
                     ('AmountDeltaEvent', 'pub struct AmountDeltaEvent', 'struct AmountDeltaEvent'),
                     ('AmountDeltaEvent', 'pub struct AmountDeltaEvent { pub amount: Option<i32> }',
                      'use other::AmountDeltaEvent;')]:
            with self.subTest(edit=edit):
                rc, out, _ = self.cli(self.copy(edit), '--deny-warnings', '--json')
                self.assertEqual(rc, 1)
                self.assertEqual([d['id'] for d in json.loads(out)['diagnostics']], ['QG501'])

    def test_foreign_roles_and_reply_names_are_not_local_bindings(self):
        for edit in [('Find', 'impl QueryRequest', 'impl crate::dtf_seedworks::QueryRequest'),
                     ('Record', 'impl CommandRequest', 'impl other::CommandRequest'),
                     ('Find', 'super::Found::Found', 'other::Found'),
                     ('Find', 'type Response = Found;', 'type Response = crate::Recorded::Recorded;')]:
            with self.subTest(edit=edit):
                rc, out, _ = self.cli(self.copy(edit))
                self.assertEqual(rc, 1)
                self.assertIn('error QG201', out)

    def test_untrusted_or_unconnected_contracts_block_instead_of_skipping_checks(self):
        for edit in [('Record', 'pub mod Found;', ''), ('Record', 'pub mod Find;', 'mod Find;'),
                     ('Find', 'pub struct Find', '#[cfg(test)] pub struct Find'),
                     ('Find', 'use dtf_seedworks', '// <auto-generated/>\nuse dtf_seedworks'),
                     ('Find', 'pub struct Find', 'include!("x"); pub struct Find'),
                     ('Find', 'use super::Found::Found;', 'use super::Found::*;'),
                     ('Find', 'impl QueryRequest', 'pub struct OtherQuery; impl QueryRequest'),
                     ('Find', 'pub struct Find', 'use other as dtf_seedworks; pub struct Find'),
                     ('Find', 'pub struct Find', 'use other::Field as String; pub struct Find'),
                     ('Find', 'pub struct Find', 'pub struct DuplicateEvent; pub struct Find')]:
            with self.subTest(edit=edit):
                rc, out, err = self.cli(self.copy(edit), '--json')
                self.assertEqual((rc, out), (2, ''))
                self.assertTrue(err)
        self.assertEqual(self.cli(JOURNAL.parent.parent / 'Journal.Domain/IJournal.rt')[0], 2)

    def test_roles_and_schema_are_independent_inputs_not_guessable_from_source(self):
        for flag, value in [('--query', 'Record=Found:RecordReadModel'), ('--event', 'AmountDeltaEvent'),
                            ('--query', 'Another=Other:Missing'), ('--command', 'Record='),
                            ('--columns', 'Another=x:i32'), ('--columns', 'Another=x:i64,x:i32'),
                            ('--columns', 'Another=amount:Vo'), ('--event', 'Record')]:
            with self.subTest(value=value):
                self.assertEqual(self.cli(JOURNAL, flag, value)[0], 2)
        with self.assertRaises(ValueError):
            dto.analyze(JOURNAL, *ARGS[:-1])

    def test_nullable_scalar_is_flat_but_nested_payload_is_not(self):
        for typ, warning in [('Option<Guid>', False), ('Option<Option<Guid>>', True), ('other::Guid', True),
                             ('[u8; 16]', True), ('dtf_seedworks::Guid', False), ('&str', True), ('Vec<Guid>', True)]:
            with self.subTest(typ=typ):
                rc, out, _ = self.cli(self.copy(('Record', 'pub id: Guid', 'pub id: ' + typ)), '--deny-warnings')
                self.assertEqual((rc, 'QG206' in out), (int(warning), warning))

    def test_authenticated_subject_is_not_a_command_or_query_field(self):
        for module in ('Find', 'Record'):
            for field in ('ClientId', 'user_id', 'actorId', 'r#sub', 'subject_name', 'owner', 'ACTOR'):
                with self.subTest(module=module, field=field):
                    rc, out, _ = self.cli(self.copy((module, 'pub id:', 'pub ' + field + ':')))
                    self.assertEqual(rc, 1)
                    self.assertIn('error QG209', out)
        self.assertEqual(self.cli(self.copy(('Record', 'pub id:', 'pub client_id_hint:')))[0], 0)


if __name__ == '__main__':
    unittest.main()
