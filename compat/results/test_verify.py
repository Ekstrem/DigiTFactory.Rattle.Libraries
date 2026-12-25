from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import unittest
from unittest.mock import call, patch

from verify import (KEY_ROWS, LEGACY_ROWS, REPOSITORY_ROWS, VALIDATION_ROWS, main, reference, verify,
                    verify_keys, verify_legacy, verify_repository, verify_validation)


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
        wrong = keys.replace('no-token', 'token')
        for net, rt in ((wrong, keys), (keys, wrong), (wrong, wrong)):
            with patch('verify.subprocess.check_output', side_effect=[decisions, decisions, net, rt]), \
                    redirect_stdout(StringIO()) as output, self.assertRaises(ValueError):
                main()
            self.assertNotIn('SeedWorks keys OK', output.getvalue())


class Validation(unittest.TestCase):
    def test_every_validation_field_and_row_is_required(self):
        rows = list(VALIDATION_ROWS)
        self.assertEqual(len(set(rows)), 8)
        verify_validation('peer', rows)
        for i, row in enumerate(rows):
            fields = row.split('|')
            for col in range(len(fields)):
                changed = fields.copy()
                changed[col] = 'unexpected'
                with self.subTest(row=i, col=col), self.assertRaises(ValueError):
                    verify_validation('peer', rows[:i] + ['|'.join(changed)] + rows[i + 1:])
            for wrong in (rows[:i] + rows[i + 1:], rows + [row], rows[:i] + [rows[i - 1]] + rows[i + 1:]):
                with self.assertRaises(ValueError):
                    verify_validation('peer', wrong)
        for wrong in (rows[::-1], rows + [''], [rows[0] + ' '] + rows[1:]):
            with self.assertRaises(ValueError):
                verify_validation('peer', wrong)

    def test_validation_order_repeated_reads_and_unary_roles(self):
        for i, changed in ((0, 'empty|True|0'), (2, 'mixed|false|abc|c=42|a=-7'),
                           (3, 'again|abcabc|2|2'), (3, 'again|abc|1|1'),
                           (4, 'duplicate-rule|aab|rejected'), (5, 'duplicate-reason|aa|rejected'),
                           (6, 'outcome|false|warning=Exception|stop=WithWarnings'),
                           (7, 'unary|Set|false|true|true|false')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                verify_validation('peer', VALIDATION_ROWS[:i] + (changed,) + VALIDATION_ROWS[i + 1:])

    def test_main_requires_both_validation_probes(self):
        decisions = '\n'.join(reference())
        keys = '\n'.join(KEY_ROWS)
        validation = '\n'.join(VALIDATION_ROWS)
        initial = [decisions, decisions, keys, keys]
        wrong = validation.replace('a=-7', 'a=7')
        for net, rt in ((wrong, validation), (validation, wrong), (wrong, wrong)):
            with patch('verify.subprocess.check_output', side_effect=initial + [net, rt]), \
                    redirect_stdout(StringIO()) as output, self.assertRaises(ValueError):
                main()
            self.assertNotIn('SeedWorks validation OK', output.getvalue())


class Repository(unittest.TestCase):
    def test_every_repository_field_and_row_is_required(self):
        rows = list(REPOSITORY_ROWS)
        self.assertEqual(len(set(rows)), 6)
        verify_repository('peer', rows)
        for i, row in enumerate(rows):
            fields = row.split('|')
            for col in range(len(fields)):
                changed = fields.copy()
                changed[col] = 'unexpected'
                with self.subTest(row=i, col=col), self.assertRaises(ValueError):
                    verify_repository('peer', rows[:i] + ['|'.join(changed)] + rows[i + 1:])
            for wrong in (rows[:i] + rows[i + 1:], rows + [row], rows[:i] + [rows[i - 1]] + rows[i + 1:]):
                with self.assertRaises(ValueError):
                    verify_repository('peer', wrong)
        for wrong in (rows[::-1], rows + [''], [rows[0] + ' '] + rows[1:]):
            with self.assertRaises(ValueError):
                verify_repository('peer', wrong)

    def test_repository_modes_default_order_and_invalid_tags(self):
        for i, changed in ((0, 'read|0|Single|0|17|multiple'), (0, 'read|0|Single|none|17|23'),
                           (1, 'read|1|First|none|17|7'), (2, 'read|2|Last|none|17|93'),
                           (1, 'read|1|First|none|17|42'), (2, 'read|2|Last|none|17|23'),
                           (3, 'default|1|First|none|17|23'), (3, 'default|0|Single|none|17|none'),
                           (4, 'invalid|-1|multiple'), (5, 'invalid|3|none')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                verify_repository('peer', REPOSITORY_ROWS[:i] + (changed,) + REPOSITORY_ROWS[i + 1:])

    def test_main_requires_both_repository_probes(self):
        initial = ['\n'.join(rows) for rows in (reference(), KEY_ROWS, VALIDATION_ROWS) for _ in range(2)]
        repository = '\n'.join(REPOSITORY_ROWS)
        wrong = repository.replace('17|multiple', '17|23')
        for net, rt in ((wrong, repository), (repository, wrong), (wrong, wrong)):
            with patch('verify.subprocess.check_output', side_effect=initial + [net, rt]), \
                    redirect_stdout(StringIO()) as output, self.assertRaises(ValueError):
                main()
            self.assertNotIn('SeedWorks repository OK', output.getvalue())


class Legacy(unittest.TestCase):
    def test_every_legacy_field_and_row_is_required(self):
        rows = list(LEGACY_ROWS)
        self.assertEqual(len(set(rows)), 15)
        verify_legacy('peer', rows)
        for i, row in enumerate(rows):
            fields = row.split('|')
            for col in range(len(fields)):
                changed = fields.copy()
                changed[col] = 'unexpected'
                with self.subTest(row=i, col=col), self.assertRaises(ValueError):
                    verify_legacy('peer', rows[:i] + ['|'.join(changed)] + rows[i + 1:])
            for wrong in (rows[:i] + rows[i + 1:], rows + [row], rows[:i] + [rows[i - 1]] + rows[i + 1:]):
                with self.assertRaises(ValueError):
                    verify_legacy('peer', wrong)
        for wrong in (rows[::-1], rows + [''], [rows[0] + ' '] + rows[1:]):
            with self.assertRaises(ValueError):
                verify_legacy('peer', wrong)

    def test_legacy_roles_dispatch_delta_and_publication(self):
        for i, changed in ((0, 'validators|ab|S||-'), (1, 'assertions|cd|W|cd|42:93:W:d'),
                           (2, 'mixed|dbca|W|dbca|42:93:W:d'), (2, 'mixed|abcd|W|abcd|42:93:W:a'),
                           (3, 'blocked|a|E|a|-'), (3, 'blocked|abcd|E|acd|-'),
                           (4, 'state-error|abcd|E|acd|-'), (5, 'repeat|ac|W|ac|42:93:W:a'),
                           (6, 'empty|accepted'), (7, 'scope|4|1|found'),
                           (8, 'free|1|93:93|0|S||93:93:S:'), (9, 'allowed|1|42:93|1|S||42:93:S:'),
                           (10, 'denied|1|42:42|0|E|Model validation failed by Gate|42:42:E:Gate'),
                           (11, 'again|0|93:93|0|S||93:93:S:'), (11, 'again|1|93:93|0|S||93:777:S:'),
                           (12, 'blank|1|93:93|0|E|Model validation failed by |-'),
                           (13, 'spaces|1|42:42|0|E|Model validation failed by   |-'),
                           (14, 'custom|1|42:42|0|S||42:42:S:')):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                verify_legacy('peer', LEGACY_ROWS[:i] + (changed,) + LEGACY_ROWS[i + 1:])

    def test_main_requires_both_legacy_probes(self):
        initial = ['\n'.join(rows) for rows in (reference(), KEY_ROWS, VALIDATION_ROWS, REPOSITORY_ROWS) for _ in range(2)]
        legacy = '\n'.join(LEGACY_ROWS)
        wrong = legacy.replace('failed by Gate', 'failed by unknown')
        for net, rt in ((wrong, legacy), (legacy, wrong), (wrong, wrong)):
            with patch('verify.subprocess.check_output', side_effect=initial + [net, rt]), \
                    redirect_stdout(StringIO()) as output, self.assertRaises(ValueError):
                main()
            self.assertNotIn('SeedWorks legacy OK', output.getvalue())


class Probes(unittest.TestCase):
    def test_main_runs_all_probes_in_order(self):
        dll = Path(__file__).parent / 'dotnet/bin/Release/net10.0/Reference.dll'
        dotnet, rattle = ['dotnet', dll], ['bazel-bin/compat/results/decisions']
        outputs = ['\n'.join(rows) for rows in (reference(), KEY_ROWS, VALIDATION_ROWS, REPOSITORY_ROWS, LEGACY_ROWS)
                   for _ in range(2)]
        with patch('verify.subprocess.check_output', side_effect=outputs) as run, \
                redirect_stdout(StringIO()) as output:
            main()
        self.assertEqual(run.call_args_list, [call(command + args, timeout=30, encoding='utf-8')
                                              for args in ([], ['--keys'], ['--validation'], ['--repository'], ['--legacy'])
                                              for command in (dotnet, rattle)])
        self.assertEqual(output.getvalue().splitlines(), [
            'Decision matrix OK: .NET and Rattle; 81 cases; 1 success, 15 warnings, 65 exceptions; 16 publishable',
            'SeedWorks keys OK: .NET and Rattle; generic key, typed aggregate, distinct AggregateId, 8 interactions',
            'SeedWorks validation OK: .NET and Rattle; eager predicates, deferred reasons, duplicate rules and reasons, unary roles',
            'SeedWorks repository OK: .NET contract checks for 5 interfaces; .NET and Rattle SingleReadMode, default and invalid tags',
            'SeedWorks legacy OK: .NET and Rattle; ValidateCommand roles, aggregate scope and operation dispatch',
        ])


if __name__ == '__main__':
    unittest.main()
