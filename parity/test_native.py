import unittest

from native import check_log


class NativeGateTests(unittest.TestCase):
    def test_naming_when_short_should_warn_only_for_executed_tests(self):
        log = 'ok  dtf_demo::tests::good_when_valid\nok\tdtf_demo::tests::too_short\nfn helper() {}'
        self.assertEqual(check_log(log, ['demo::good_when_valid']), ['demo::too_short'])

    def test_missing_when_suite_green_should_block(self):
        with self.assertRaisesRegex(ValueError, 'QG-604'):
            check_log('ok  dtf_other::tests::same_name_here\n1 passed, 0 failed', ['demo::same_name_here'])

    def test_failure_when_name_present_should_not_count(self):
        with self.assertRaisesRegex(ValueError, 'QG-604'):
            check_log('FAILED dtf_demo::tests::case_when_bad', ['demo::case_when_bad'])

    def test_exact_inventory_blocks_duplicates_other_results_and_hidden_failures(self):
        row = 'ok  dtf_demo::tests::good_when_valid\n'
        names = ['demo::good_when_valid']
        self.assertEqual(check_log(row, names, exact=True), [])
        for status in ('FAILED', 'FAIL', 'ignored', 'skipped', 'ok'):
            for other in (row, row.replace('demo', 'another'), row.replace('tests::', 'tests::other::')):
                with self.subTest(status=status, other=other), self.assertRaisesRegex(ValueError, 'QG-604'):
                    check_log(row + other.replace('ok', status), names, exact=True)


if __name__ == '__main__':
    unittest.main()
