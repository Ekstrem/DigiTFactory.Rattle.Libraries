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


if __name__ == '__main__':
    unittest.main()
