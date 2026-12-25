"""Exercise the complete link contract using the pinned QG tables as the oracle."""

import json
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import check
import descriptors
from analyzers import catalog


SOURCE = check.ROOT.parent / 'DigiTFactory.Libraries'


class HelpLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases, cls.gates, cls.ids = check.inventory(SOURCE)
        cls.roslyn = []
        for number, group in cls.ids.items():
            for code, path in group:
                uri = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/master/'
                       f'{cls.gates[number][0]}#qg-{number}')
                item = catalog.descriptor(code)
                cls.roslyn.append({'assembly': 'DigiTFactory.Libraries.' + path.split('/')[0],
                                   'analyzer': Path(path).stem, 'id': code, 'severity': item.severity.title(),
                                   'uri': uri, 'format': 'arbitrary text {0} | QG: ' + uri})

    def test_every_analyzer_diagnostic_contains_canonical_qg_help_link(self):
        descriptors.verify_catalog(self.gates, self.ids, check.REV)
        self.assertEqual(self.cases[descriptors.CASE], descriptors.ORIGIN)
        self.assertEqual(len(self.roslyn), 59)
        original = [row for row in self.roslyn if row['id'] not in ('QG410', 'QG619')]
        self.assertEqual(len(original), 57)
        self.assertEqual(len({row['assembly'] for row in original}), 7)
        self.assertEqual({row['id'] for row in self.roslyn if row['severity'] == 'Warning'},
                         {'QG110', 'QG206', 'QG210W', 'QG611', 'QG613', 'QG614', 'QG701'})
        for row in self.roslyn:
            item = catalog.descriptor(row['id'])
            self.assertEqual(item.help_uri, row['uri'])
            self.assertIn(row['uri'], item.message_format)
            self.assertEqual(item.pinned_uri, row['uri'].replace('/master/', '/' + check.REV + '/'))
        self.assertEqual(catalog.descriptor('QG210W').help_uri, catalog.descriptor('QG210').help_uri)
        self.assertNotEqual(catalog.descriptor('QG210W').severity, catalog.descriptor('QG210').severity)

    def test_profile_diagnostics_are_not_roslyn_descriptors(self):
        self.assertFalse({'307', '308', '310', '312', '313'} & self.ids.keys())
        self.assertEqual(self.gates['310'][2], '🟠')
        for code, severity in (('QG019', 'error'), ('QG022', 'warning'), ('QG108', 'warning'), ('QG205', 'warning'),
                               ('QG307', 'error'), ('QG308', 'warning'), ('QG310', 'warning'), ('QG312', 'error'),
                               ('QG313', 'error'), ('QG403', 'error'), ('QG404', 'error'), ('QG405', 'error'),
                               ('QG406', 'error'), ('QG408', 'warning'), ('QG501', 'warning'), ('QG502', 'error'),
                               ('QG601', 'error'), ('QG605', 'error'), ('QG607', 'error'), ('QG608', 'warning')):
            item = catalog.descriptor(code)
            self.assertEqual((item.assembly, item.severity), (None, severity))
            bad = dict(catalog.DESCRIPTORS, **{code: replace(item, severity='other')})
            with patch.object(catalog, 'DESCRIPTORS', bad), self.assertRaisesRegex(ValueError, 'external gate'):
                descriptors.verify_catalog(self.gates, self.ids, check.REV)

    def test_renderer_rejects_unknown_suffices_and_forged_metadata(self):
        for code in ('QG703', 'QG-210', 'QG210E', 'QG210W1', 'QG210w', 'QG0210', 'QG１２３'):
            with self.assertRaises(ValueError):
                catalog.diagnostic(code, 'invalid')
        for key in ('id', 'severity', 'help', 'help_uri', 'formatted'):
            with self.assertRaises(ValueError):
                catalog.diagnostic('QG210', 'invalid', **{key: 'override'})

    def test_each_bad_link_and_missing_message_suffix_blocks_the_matrix(self):
        for code, item in catalog.DESCRIPTORS.items():
            for change in ({'help_uri': item.pinned_uri}, {'pinned_uri': item.help_uri}, {'message_format': '{0}'}):
                bad = dict(catalog.DESCRIPTORS, **{code: replace(item, **change)})
                with self.subTest(code=code, key=next(iter(change))), patch.object(catalog, 'DESCRIPTORS', bad), \
                        self.assertRaisesRegex(ValueError, 'help or message'):
                    descriptors.verify_catalog(self.gates, self.ids, check.REV)

    def test_compare_live_extract_rejects_omissions_duplicates_and_every_field_substitution(self):
        rows = self.roslyn  # Simulated metadata here; CI separately runs the actual .NET reader.
        descriptors.compare_roslyn(rows[::-1], self.ids)
        for i, original in enumerate(rows):
            rest = rows[:i] + rows[i + 1:]
            for other in (rest, rest + [rest[0]], rows + [original]):
                with self.assertRaises(ValueError):
                    descriptors.compare_roslyn(other, self.ids)
            for key in original:
                bad = dict(original, **{key: original[key] + 'X'})
                with self.subTest(code=original['id'], key=key), self.assertRaises(ValueError):
                    descriptors.compare_roslyn(rest + [bad], self.ids)

    def test_no_other_analyzer_probe_can_replace_the_mapping(self):
        path = check.HERE / 'evidence.json'
        evidence = json.loads(path.read_text(encoding='utf-8'))
        for target in ('compile::typed_publish', None):
            evidence['tests'][descriptors.CASE] = target
            with patch.object(Path, 'read_text', return_value=json.dumps(evidence)), \
                    self.assertRaisesRegex(ValueError, 'substituted diagnostic help'):
                check.report(self.cases, self.gates, self.ids)


if __name__ == '__main__':
    if len(sys.argv) > 1 and not sys.argv[1].startswith('-'):
        SOURCE = Path(sys.argv.pop(1))
    unittest.main()
