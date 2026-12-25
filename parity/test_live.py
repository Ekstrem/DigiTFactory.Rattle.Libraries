import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import live


READ = 'pub fn persistent_versioned_upsert(dsn: &str) {\n}\n'
EVENT = 'pub fn append_when_stale(_dsn: &str) {\n}\n'
CALL = '    live_read::persistent_versioned_upsert(&dsn);\n'
MARKER = '    println!("ok postgres::persistent_versioned_upsert");\n'
PAIR = CALL + MARKER
RUNNER = '''#![dialect(Rust)]
use dtf_postgres::{Client, Error};
pub mod live_read;
mod live_event;
fn main() {
    let dsn = format!("host={}", socket);
''' + live.DISPATCH + '''    let mut db = Client::connect(&dsn).unwrap();
    let sample = r#"{"test":"/*"}"#;
    println!("PostgreSQL server_version_num={}", version);
    println!("PostgreSQL boundary OK: two connections, nullable text, JSONB, rollback, commit, SQLSTATE 23505");
''' + PAIR + '''
    // Next module
    live_event::append_when_stale(&dsn);
    println!("ok postgres::append_when_stale");
}
'''
LOG = ['PostgreSQL server_version_num=160016',
       'PostgreSQL boundary OK: two connections, nullable text, JSONB, rollback, commit, SQLSTATE 23505',
       'ok postgres::persistent_versioned_upsert', 'ok postgres::append_when_stale']


class LiveControls(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        override = patch.object(live, 'ROOT', root)
        override.start()
        self.addCleanup(override.stop)
        src = root / 'postgres/src'
        src.mkdir(parents=True)
        self.read = src / 'live_read.rt'
        self.event = src / 'live_event.rt'
        self.runner = src / 'live.rt'
        self.log = root / 'check.log'
        self.recovery = root / 'recovery.log'
        self.recovery.write_text(live.RECOVERY + '\n' + live.CORRELATION + '\n', encoding='utf-8')
        self.read.write_text('// Read model\n' + READ, encoding='utf-8')
        self.event.write_text(EVENT, encoding='utf-8')
        self.runner.write_text(RUNNER, encoding='utf-8')

    def test_inventory_links_ignore_non_code_and_runner_helpers(self):
        ignored = '/* nested /* block */\n' + READ + '*/\nfn helper() { let s = r##"\n' + READ + '"##; }\n'
        self.event.write_text(ignored + EVENT, encoding='utf-8')
        self.runner.write_text(READ + RUNNER.replace(PAIR, '/*\n' + PAIR + '*/\n' + PAIR), encoding='utf-8')
        self.assertEqual(live.live_tests(), {
            'postgres::persistent_versioned_upsert': '../postgres/src/live_read.rt#L2',
            'postgres::append_when_stale': '../postgres/src/live_event.rt#L9'})

    def test_multiple_scenarios_per_module(self):
        self.read.write_text(READ + 'pub fn page_when_empty(dsn: &str) {\n}\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'Missing live calls.*page_when_empty'):
            live.live_tests()
        pair = PAIR.replace('persistent_versioned_upsert', 'page_when_empty')
        self.runner.write_text(RUNNER.replace(PAIR, PAIR + pair), encoding='utf-8')
        self.assertEqual(live.live_tests()['postgres::page_when_empty'], '../postgres/src/live_read.rt#L3')

    def test_empty_inventory_or_module_is_an_error(self):
        with patch.object(live, 'ROOT', live.ROOT / 'empty'), self.assertRaisesRegex(ValueError, 'No PostgreSQL'):
            live.live_tests()
        self.read.write_text('// ' + READ + '/*\n' + READ + '*/', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'No live scenarios'):
            live.live_tests()

    def test_unrecognised_public_function_cannot_hide_beside_a_valid_one(self):
        for bad in ['pub fn too_short(dsn: &str) {', 'pub fn invalid_dsn_type(dsn: String) {',
                    'pub fn wrong_name_for_parameter(conn: &str) {', 'pub fn bad_return_type(dsn: &str) -> bool {',
                    'pub\nfn split_across_lines(dsn: &str) {', 'pub /* hidden */ fn missing_dsn_argument() {']:
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, 'Unrecognised'):
                self.read.write_text(READ + bad + '\n}\n', encoding='utf-8')
                live.live_tests()

    def test_duplicate_names_in_one_or_two_modules(self):
        for duplicate in [READ, EVENT]:
            with self.subTest(duplicate=duplicate), self.assertRaisesRegex(ValueError, 'Duplicate live scenario'):
                self.read.write_text(READ + duplicate, encoding='utf-8')
                live.live_tests()

    def test_every_function_needs_its_own_adjacent_call_and_marker(self):
        for bad in ['', CALL, MARKER, PAIR * 2, CALL + PAIR, MARKER + PAIR, PAIR + MARKER,
                    PAIR.replace('live_read', 'live_event'), PAIR.replace('&dsn', 'other'),
                    PAIR.replace('ok postgres::', 'ok other::'), CALL + '\n' + MARKER,
                    CALL + '    // detached\n' + MARKER, CALL + '    println!("ok postgres::append_when_stale");\n',
                    '/*\n' + PAIR + '*/\n', '    let s = r#"\n' + PAIR + '"#;\n',
                    '    if false {\n' + PAIR + '    }\n', '    let unused = ||\n' + PAIR,
                    '    #[cfg(any())]\n' + PAIR, '    live_extra::unknown_case_here(&dsn);\n' + PAIR,
                    PAIR + '    println!("ok postgres::unknown_case_here");\n']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.runner.write_text(RUNNER.replace(PAIR, bad), encoding='utf-8')
                live.live_tests()

    def test_pairs_outside_main_and_stray_setup_calls_are_rejected(self):
        for bad in ['fn unused() {\n' + PAIR + '}\n' + RUNNER.replace(PAIR, ''),
                    'fn extra() {\n' + PAIR + '}\n' + RUNNER,
                    RUNNER.replace('    println!("ok postgres::append_when_stale");\n', ''),
                    RUNNER.replace('version);', 'version); ' + CALL.strip()), RUNNER.replace(PAIR, PAIR + CALL)]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.runner.write_text(bad, encoding='utf-8')
                live.live_tests()

    def test_log_requires_each_exact_record_once(self):
        expected = live.live_tests()
        for i, record in enumerate(LOG):
            for replacement in [[], [record, record], [' ' + record], [record + ' ']]:
                with self.subTest(record=record, replacement=replacement), self.assertRaises(ValueError):
                    live.check_log('\n'.join(LOG[:i] + replacement + LOG[i + 1:]), expected)
        for extra in ['ok postgres::unknown_case_here', 'PostgreSQL server_version_num=170000', '2 passed']:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                live.check_log('\n'.join(LOG + [extra]), expected)
        for bad in ['0', '16', '0160016', '16.16', '160016beta', '123456789']:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                live.check_log('\n'.join(LOG).replace('160016', bad), expected)

    def test_cli_summary_and_nonzero_failure(self):
        self.log.write_bytes(('\r\n'.join(LOG) + '\r\n').replace('160016', '170003').encode())
        with redirect_stdout(io.StringIO()) as output:
            live.main([self.log, self.recovery])
        self.assertEqual(output.getvalue(), 'PostgreSQL live OK: 2 scenarios; server_version_num=170003; boundary OK\n')
        self.log.write_text('\n'.join(LOG[:-1]), encoding='utf-8')
        with self.assertRaisesRegex(SystemExit, 'append_when_stale') as failed:
            live.main([self.log, self.recovery])
        self.assertTrue(failed.exception.code)

    def test_restart_requires_its_own_call_and_log(self):
        self.log.write_text('\n'.join(LOG), encoding='utf-8')
        with self.assertRaises(SystemExit):
            live.main([self.log])
        for bad in ['', live.RECOVERY, live.CORRELATION, live.CORRELATION + '\n' + live.RECOVERY,
                    live.RECOVERY + '\n' + live.RECOVERY, live.RECOVERY + '\n' + live.CORRELATION + ' ',
                    live.RECOVERY + '\n' + live.CORRELATION + '\n' + live.CORRELATION]:
            self.recovery.write_text(bad, encoding='utf-8')
            with self.assertRaisesRegex(SystemExit, 'post-restart'):
                live.main([self.log, self.recovery])
        for bad in ['', '/*\n' + live.DISPATCH + '*/\n', live.DISPATCH.replace('recover_after_restart', 'unused'),
                    live.DISPATCH.replace('resolve_after_restart', 'another'), live.DISPATCH.replace('42, head 93', '93, head 93')]:
            self.runner.write_text(RUNNER.replace(live.DISPATCH, bad), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'recovery dispatch'):
                live.live_tests()


if __name__ == '__main__':
    unittest.main()
