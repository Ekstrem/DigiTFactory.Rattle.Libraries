"""Verify rendered help on actual CLI failures rather than just on metadata."""

import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr

from parity import aggregates, decisions, factories, identity, shape, specifications, suites, validators
from . import __main__, testing


class Output(unittest.TestCase):
    def capture(self, command, args):
        def run(*extra):
            out, err = io.StringIO(), io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                self.assertEqual(command([*extra, *map(str, args)]), 1)
            self.assertFalse(err.getvalue())
            return out.getvalue()

        report = json.loads(run('--json'))
        reports = [report] if command == testing.main else report.values()
        rows = [row for result in reports for row in result['diagnostics']]
        text = run()
        self.assertEqual(text.count(' | QG: '), len(rows))
        for row in rows:
            url = row['help'].replace('/86813b39ba50c00189b926cfbf6f0d57c764bc05/', '/master/')
            self.assertIn('/blob/master/Docs/qg/', url)
            self.assertEqual(row['help_uri'], url)
            self.assertEqual(row['formatted'], row['message'] + ' | QG: ' + url)
            self.assertIn(row['formatted'] + ' (' + row['help'] + ')', text)
        return {row['id'] for row in rows}

    def test_every_source_family_and_project_cli_emit_the_canonical_link(self):
        ids = set()
        for family, client in [('domain', specifications.CLIENT), ('domain', decisions.CLIENT),
                               ('domain', aggregates.SRC), ('domain', factories.SRC),
                               ('domain', validators.SRC), ('domain', decisions.NEGATIVE / 'success_for_typed_failure.rt'),
                               ('services', decisions.CLIENT), ('crosscutting', shape.SRC)]:
            ids.update(self.capture(__main__.main, ['--suite', family, client]))
        for key in ('wrong_marker', 'context_controller', 'no_marker', 'no_description'):
            path = identity.HERE.parent / identity.inventory()[key][2].split('#')[0]
            flags = ['--require-context'] if key.startswith('no_') else []
            ids.update(self.capture(__main__.main, ['--suite', 'identity', *flags, path]))
        ids.update(self.capture(testing.main, [dict(suites.projects())['empty_owner']]))
        self.assertEqual(ids, {'QG002', 'QG003', 'QG005', 'QG006', 'QG007', 'QG011', 'QG012', 'QG015',
                               'QG016', 'QG017', 'QG018', 'QG020', 'QG023', 'QG024', 'QG025', 'QG103', 'QG112',
                               'QG410', 'QG602', 'QG603', 'QG615', 'QG616', 'QG619', 'QG706', 'QG707'})
