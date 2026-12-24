"""Require exact project diagnostics on the same sources compiled by Bazel."""

import json
import unittest

from parity import suites
from .test_testing import cli


class Clients(unittest.TestCase):
    def test_all_project_reports(self):
        inventory = suites.inventory()
        self.assertEqual(len(inventory), 15)
        for key, root in suites.projects():
            with self.subTest(key=key):
                owner = key not in suites.CONSUMERS
                real = key == 'journal_suites'
                api = real or key in suites.FACTORIES
                rebuild = real or key == 'no_redelivery'
                redelivery = real or key == 'no_rebuild'
                errors = []
                if owner and not api:
                    errors.append('QG706')
                if owner and not (rebuild and redelivery):
                    errors.append('QG707')
                result = cli(root, '--json', *(['--require-owner'] if owner else []))
                self.assertEqual((result.returncode, result.stderr), (int(bool(errors)), ''))
                report = json.loads(result.stdout)
                diagnostics = report.pop('diagnostics')
                self.assertEqual(report, dict(project=root.name, owner=owner, api=api,
                                              rebuild=rebuild, redelivery=redelivery))
                self.assertEqual([d['id'] for d in diagnostics], errors)
                for d in diagnostics:
                    self.assertEqual(d['severity'], 'error')
                    self.assertIn(root.name, d['message'])
                    self.assertTrue(d['help'].endswith('/07-crosscutting.md#qg-' + d['id'][2:]))
                gates, kind, _ = inventory[key]
                for number in gates:
                    expected = 'вне области' if not owner else 'отказ' if 'QG' + number in errors else 'допуск'
                    self.assertEqual(kind, expected)
