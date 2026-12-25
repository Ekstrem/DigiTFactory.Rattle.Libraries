from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import patch

from verify import KEY_ROWS, main, reference, verify, verify_keys


class Decisions(unittest.TestCase):
    def test_examples_are_not_derived_from_the_peers(self):
        rows = reference()
        self.assertEqual(len(set(rows)), 81)
        self.assertEqual(len({r[:4] for r in rows}), 81)
        for example in ('PPPP|abcd|S||42:93:S:', 'WWWW|abcd|W|abcd|42:93:W:a',
                        'PPPW|abcd|W|d|42:93:W:d', 'WPEE|abcd|E|cd|-',
                        'WEWW|ab|E|b|-', 'EEEE|ab|E|ab|-', 'PWEW|abcd|E|c|-'):
            self.assertIn(example, rows)
        self.assertEqual(sum(r.endswith('|-') for r in rows), 65)
        self.assertEqual(sum(r.split('|')[1] == 'ab' for r in rows), 45)
        verify('peer', rows)

    def test_every_column_and_case_is_required(self):
        rows = reference()
        for i, row in enumerate(rows):
            for col in range(5):
                data = row.split('|')
                data[col] = 'unexpected'
                with self.subTest(case=row, col=col), self.assertRaises(ValueError):
                    verify('peer', rows[:i] + ['|'.join(data)] + rows[i + 1:])
            for wrong in (rows[:i] + rows[i + 1:], rows + [row], rows[:i] + [rows[i - 1]] + rows[i + 1:]):
                with self.assertRaises(ValueError):
                    verify('peer', wrong)
        with self.assertRaises(ValueError):
            verify('peer', rows[::-1])

    def test_forbidden_publication_or_missing_event(self):
        rows = reference()
        for i, row in enumerate(rows):
            prefix, payload = row.rsplit('|', 1)
            other = '42:93:E:a' if payload == '-' else '-'
            for changed in (other, payload + ';' + payload):
                with self.assertRaises(ValueError):
                    verify('peer', rows[:i] + [prefix + '|' + changed] + rows[i + 1:])


class Keys(unittest.TestCase):
    def test_every_key_field_and_row_is_required(self):
        rows = list(KEY_ROWS)
        verify_keys('peer', rows)
        for i, row in enumerate(rows):
            fields = row.split('|')
            for col in range(len(fields)):
                changed = fields.copy()
                changed[col] = 'unexpected'
                with self.subTest(row=i, col=col), self.assertRaises(ValueError):
                    verify_keys('peer', rows[:i] + ['|'.join(changed)] + rows[i + 1:])
            for wrong in (rows[:i] + rows[i + 1:], rows + [row], rows[:i] + [rows[i - 1]] + rows[i + 1:]):
                with self.assertRaises(ValueError):
                    verify_keys('peer', wrong)
        for wrong in (rows[::-1], rows[:3] + rows[:2:-1], rows + [''], [rows[0] + ' '] + rows[1:]):
            with self.assertRaises(ValueError):
                verify_keys('peer', wrong)

    def test_event_id_and_version_cannot_replace_their_typed_or_command_counterparts(self):
        event = KEY_ROWS[2].split('|')
        for col, value in ((1, 'Beta'), (2, event[3]), (3, event[2]), (4, event[6]), (5, event[3]), (6, event[4])):
            changed = event.copy()
            changed[col] = value
            with self.subTest(col=col), self.assertRaises(ValueError):
                verify_keys('peer', KEY_ROWS[:2] + ('|'.join(changed),) + KEY_ROWS[3:])

    def test_main_requires_both_key_probes(self):
        decisions = '\n'.join(reference())
        keys = '\n'.join(KEY_ROWS)
        dll = Path(__file__).parent / 'dotnet/bin/Release/net10.0/Reference.dll'
        dotnet, rattle = ['dotnet', dll], ['bazel-bin/compat/results/decisions']
        with patch('verify.subprocess.check_output', side_effect=[decisions, decisions, keys, keys]) as run, \
                redirect_stdout(StringIO()) as output:
            main()
        self.assertEqual([call.args[0] for call in run.call_args_list],
                         [dotnet, rattle, dotnet + ['--keys'], rattle + ['--keys']])
        self.assertEqual(output.getvalue().splitlines()[-1],
                         'SeedWorks keys OK: .NET and Rattle; generic key, typed aggregate, distinct AggregateId, 8 interactions')
        wrong = keys.replace('no-token', 'token')
        for net, rt in ((wrong, keys), (keys, wrong), (wrong, wrong)):
            with patch('verify.subprocess.check_output', side_effect=[decisions, decisions, net, rt]), \
                    redirect_stdout(StringIO()) as output, self.assertRaises(ValueError):
                main()
            self.assertNotIn('SeedWorks keys OK', output.getvalue())


if __name__ == '__main__':
    unittest.main()
