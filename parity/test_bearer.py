import unittest

import bearer


class LiveBearer(unittest.TestCase):
    def test_inventory_and_required_statuses(self):
        self.assertEqual(len(bearer.CASES), 40)
        self.assertEqual(len(bearer.INVALID), 33)
        self.assertEqual(len(set(bearer.expected())), 43)
        self.assertEqual({name for name, pair in bearer.CASES.items() if pair[0] == 201},
                         {'writer', 'both', 'audience_list'})
        self.assertEqual({name for name, pair in bearer.CASES.items() if pair[1] == 200}, {'reader', 'both'})
        self.assertEqual({name for name, pair in bearer.CASES.items() if pair == (403, 403)},
                         {'no_scope', 'different_scope', 'case_sensitive'})
        bearer.check(0, '\n'.join(bearer.expected()), '')

    def test_skip_repeat_substitution_or_wrong_status_fails(self):
        lines = bearer.expected()
        for i in range(len(lines)):
            for replacement in ([], [lines[i], lines[i]], ['ok bearer::other'], [lines[i] + ' 200']):
                with self.subTest(case=i, replacement=replacement), self.assertRaises(ValueError):
                    bearer.check(0, '\n'.join(lines[:i] + replacement + lines[i + 1:]), '')

    def test_no_diagnostics_or_nonzero_exit(self):
        out = '\n'.join(bearer.expected())
        for code, text, err in [(1, out, ''), (0, out, 'unexpected'), (0, out + '\nunexpected', '')]:
            with self.assertRaises(ValueError) as error:
                bearer.check(code, text, err)
            self.assertNotIn('unexpected', str(error.exception))


if __name__ == '__main__':
    unittest.main()
