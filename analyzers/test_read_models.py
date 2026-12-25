"""Compiled QG-303 controls plus in-memory mutations of the real Journal package."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from parity import read_models as cases
from . import read_models


JOURNAL = cases.ROOT.parents[2] / 'identity/BC-Journal/src/Journal.InternalContracts/Record.rt'
CONTEXT = 'JournalContext'
MODEL = 'RecordReadModel'
FLAGS = ('--context', CONTEXT, '--model', MODEL)
MARKER = 'impl ReadModel<JournalContext> for RecordReadModel {}'
VERSIONED = 'impl VersionedReadModel<JournalContext> for RecordReadModel {}'
IMPORT = 'use super::JournalContext::JournalContext;'


class ReadModels(unittest.TestCase):
    def cli(self, file, *flags):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                rc = read_models.main([str(file), *flags])
            except SystemExit as exc:  # argparse: missing required options
                rc = exc.code
        return rc, out.getvalue(), err.getvalue()

    def journal(self, *changes, flags=FLAGS):
        files = {f: f.read_bytes() for f in JOURNAL.parent.glob('*.rt')}
        for module, old, new in changes:
            file = JOURNAL.parent / (module + '.rt')
            self.assertEqual(files[file].count(old.encode()), 1, old)
            files[file] = files[file].replace(old.encode(), new.encode())
        with patch.object(Path, 'read_bytes', lambda file: files[file]):
            return self.cli(JOURNAL, *flags)

    def test_journal(self):
        rc, out, err = self.cli(JOURNAL, *FLAGS, '--json')
        self.assertEqual((rc, err), (0, ''))
        self.assertEqual(json.loads(out), {'context': CONTEXT, 'models': [MODEL], 'diagnostics': []})
        # A nested value without Version is not a new top-level model. A selected
        # view does not need VersionedReadModel for QG-303.
        rc, out, err = self.journal((MODEL, VERSIONED, 'pub struct PartReadModel { pub amount: i32 }'))
        self.assertEqual((rc, err), (0, ''))
        self.assertIn('Read models OK: 1 in JournalContext', out)
        second = 'pub struct Selection; impl ReadModel<JournalContext> for Selection {}'
        self.assertEqual(self.journal((MODEL, VERSIONED, second), flags=(*FLAGS, '--model', 'Selection'))[0], 0)

    def test_compiled_clients(self):
        flags = [arg for name in cases.MODELS for arg in ('--model', name)]
        rc, out, err = self.cli(cases.ROOT, '--context', cases.CONTEXT, *flags, '--json')
        self.assertEqual((rc, err), (1, ''))
        report = json.loads(out)
        inventory = cases.inventory()
        self.assertEqual((len(inventory), len(report['diagnostics'])), (14, 9))
        self.assertEqual(report['models'], list(cases.MODELS))
        self.assertEqual([d['contract'] for d in report['diagnostics']], list(cases.BAD))
        for name in cases.MODELS:
            gates, kind, origin = inventory['read_model_' + name]
            with self.subTest(model=name):
                self.assertEqual(gates, ('303',))
                hits = [d for d in report['diagnostics'] if d['contract'] == name]
                if kind == 'допуск':
                    self.assertFalse(hits)
                    continue
                d, = hits
                self.assertEqual((kind, d['id'], d['severity']), ('отказ', 'QG303', 'error'))
                self.assertEqual((d['path'], d['column']), ('Cases.rt', 12))
                self.assertEqual(origin, f"read_models/Probe.InternalContracts/Cases.rt#L{d['line']}")
                self.assertTrue(d['help_uri'].endswith('/04-storage.md#qg-303'))
                self.assertTrue(d['formatted'].endswith(' | QG: ' + d['help_uri']))

    def test_manifest(self):
        for flags in (FLAGS[:2], FLAGS[2:], (*FLAGS, '--context', CONTEXT), (*FLAGS, '--model', MODEL),
                      (*FLAGS, '--model', CONTEXT), (*FLAGS, '--model', 'Missing'), (*FLAGS, '--model', 'a::b'),
                      ('--context', 'Missing', '--model', MODEL)):
            with self.subTest(flags=flags):
                rc, out, err = self.cli(JOURNAL, *flags)
                self.assertEqual((rc, out), (2, ''))
                self.assertTrue(err)
        for extra in ('pub struct ExtraReadModel { pub version: i64 }', 'pub struct OtherReadModel { Version: i64 }',
                      'pub struct Extra; impl ReadModel<JournalContext> for Extra {}'):
            with self.subTest(extra=extra):
                self.assertEqual(self.journal((MODEL, VERSIONED, extra))[0], 2)

    def test_context_identity(self):
        for old, new in [('pub struct JournalContext;', 'struct JournalContext;'),
                         ('impl BoundedContext', 'impl other::BoundedContext'),
                         ('for JournalContext', 'for &JournalContext'), ('-> Context', '-> other::Context'),
                         ('fn description()', 'fn not_description()')]:
            with self.subTest(new=new):
                self.assertEqual(self.journal((CONTEXT, old, new))[0], 1)
        self.assertEqual(self.journal((CONTEXT, 'pub struct JournalContext;', 'use other::JournalContext;'))[0], 2)
        self.assertEqual(self.journal((CONTEXT, 'impl BoundedContext', 'impl dtf_seedworks::BoundedContext'))[0], 0)

    def test_marker_identity(self):
        for replacement in ('', '/* ' + MARKER + ' */', '//' + MARKER, MARKER.replace('impl ', 'impl !'),
                            MARKER.replace('impl ', 'impl crate::dtf_seedworks::'),
                            MARKER.replace('impl ', 'impl other::'), MARKER.replace('impl ', 'impl self::dtf_seedworks::')):
            with self.subTest(marker=replacement):
                rc, out, err = self.journal((MODEL, MARKER, replacement))
                self.assertEqual((rc, err), (1, ''))
                self.assertIn('RecordReadModel.rt:5:12: error QG303:', out)
                self.assertIn('04-storage.md#qg-303', out)
        self.assertEqual(self.journal((MODEL, VERSIONED, ''), (MODEL, 'HasVersion, ReadModel,', 'HasVersion,'),
                                      (MODEL, MARKER, 'pub trait ReadModel<C> {}\n' + MARKER))[0], 2)

    def test_exact_types(self):
        for arg in ('&JournalContext', 'Option<JournalContext>', 'JournalContext<i64>', 'JournalContext, i64',
                    'other::JournalContext', '::JournalContext', '<Other as Trait>::JournalContext'):
            with self.subTest(arg=arg):
                self.assertEqual(self.journal((MODEL, MARKER, MARKER.replace('JournalContext', arg)))[0], 1)
        for original, changed in [(VERSIONED, VERSIONED.replace(CONTEXT, 'OtherContext')),
                                  (MARKER, MARKER.replace('for ', 'for &')),
                                  (MARKER, MARKER.replace('{}', 'where i32: Copy {}')),
                                  (MARKER, MARKER.replace('ReadModel<', '<Other as Trait>::ReadModel<')),
                                  ('pub struct RecordReadModel', 'struct RecordReadModel')]:
            with self.subTest(changed=changed):
                self.assertEqual(self.journal((MODEL, original, changed))[0], 1)

    def test_imports(self):
        self.assertEqual(self.journal((MODEL, IMPORT, 'use crate::JournalContext::JournalContext as C;'),
                                      (MODEL, 'HasVersion, ReadModel,', 'HasVersion, ReadModel as View,'),
                                      (MODEL, MARKER, 'impl View<C> for RecordReadModel {}'),
                                      (MODEL, VERSIONED, VERSIONED.replace(CONTEXT, 'C')))[0], 0)
        for wrong in ('use other::JournalContext;', 'use super::Other::JournalContext;'):
            self.assertEqual(self.journal((MODEL, IMPORT, wrong))[0], 1)
        for wrong in ('pub ' + IMPORT, 'use super::JournalContext::*;', 'use other as dtf_seedworks;',
                      'use ::JournalContext::JournalContext;', 'use ::{JournalContext::JournalContext};',
                      IMPORT + ' use other::JournalContext;', 'type JournalContext = Other;'):
            with self.subTest(wrong=wrong):
                self.assertEqual(self.journal((MODEL, IMPORT, wrong))[0], 2)

    def test_topology(self):
        for item in ('', 'mod JournalContext;', 'pub mod JournalContext {}', 'pub mod Missing;',
                     'pub mod JournalContext; pub mod JournalContext;'):
            with self.subTest(item=item):
                self.assertEqual(self.journal(('Record', 'pub mod JournalContext;', item))[0], 2)
        self.assertEqual(self.cli(JOURNAL.parent / 'RecordReadModel.rt', *FLAGS)[0], 2)
        self.assertEqual(self.cli(JOURNAL.parent.parent / 'Journal.Domain/IJournal.rt', *FLAGS)[0], 2)

    def test_untrusted_sources(self):
        for extra in ('// <auto-generated/>\n', '#[cfg(test)] ', 'extern crate fake as dtf_seedworks; ',
                      'include!("other.rt"); ', 'impl X { fn hidden() { impl Fake for X {} } } ', 'pub struct {'):
            with self.subTest(extra=extra):
                rc, out, err = self.journal((MODEL, 'use dtf_seedworks', extra + 'use dtf_seedworks'))
                self.assertEqual((rc, out), (2, ''))
                self.assertTrue(err)


if __name__ == '__main__':
    unittest.main()
