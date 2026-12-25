import unittest

from verify import reference, verify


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


if __name__ == '__main__':
    unittest.main()
