"""Check actual Rattle test output, not just the presence of files or a green target."""

import re
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # Scripts under parity/ also run directly with python -S.
from analyzers.catalog import diagnostic


def native_tests():
    # One tests.rt module per library, plus five separate client test packages.
    tests = {}
    suites = {path: path.parents[1].name for path in ROOT.glob('*/src/tests.rt')}
    fixture = ROOT / 'parity/identity/BC-Journal/src'
    suites[fixture / 'Journal.Domain.Tests/tests.rt'] = 'journal_domain_tests'
    suites[fixture / 'Journal.IntegrationTests/tests.rt'] = 'journal_integration_tests'
    suites[ROOT / 'parity/aggregates/tests.rt'] = 'aggregate_clients'
    suites[ROOT / 'parity/dispatch/tests.rt'] = 'dispatch_clients'
    suites[ROOT / 'parity/transitions/BC-Ledger/src/Ledger.Domain.Tests/tests.rt'] = 'ledger_domain_tests'
    for path, crate in sorted(suites.items()):
        text = path.read_text(encoding='utf-8')
        matches = list(re.finditer(r'(?m)^#\[test\]\s+fn (\w+)\(', text))
        if not matches or len(matches) != text.count('#[test]'):
            raise ValueError(f'Unrecognised or empty test suite: {path}')
        for match in matches:
            name = f'{crate}::{match[1]}'
            if name in tests:
                raise ValueError(f'Duplicate test: {name}')
            line = text.count('\n', 0, match.start(1)) + 1
            tests[name] = f'../{path.relative_to(ROOT).as_posix()}#L{line}'
    if not tests:
        raise ValueError('No Rattle tests found')
    return tests


def check_log(text, expected, *, exact=False):
    passed = Counter(f'{crate}::{name}' for crate, name in re.findall(
        r'(?m)^[ \t]*ok[ \t]+dtf_(\w+)::tests::(\w+)[ \t]*\r?$', text))
    missing = set(expected) - passed.keys()
    invalid = []
    if exact:
        invalid = [line for line in text.splitlines() if re.match(
            r'(?i)^\s*(?:ok|failed|fail|ignored|skipped)\s+dtf_', line) and not re.fullmatch(
            r'\s*ok[ \t]+dtf_\w+::tests::\w+\s*', line)]
        invalid += [name for name, count in passed.items() if count != 1 or name not in expected]
    if not expected or missing or invalid:
        error = diagnostic('QG604', f'missing native results: {sorted(missing)}, unexpected: {invalid}')
        raise ValueError('QG-604: ' + error['formatted'])
    # Same threshold and severity as TestNamingAnalyzer. Inspect executed tests only.
    return sorted(name for name in passed if name.split('::')[-1].count('_') < 2)


if __name__ == '__main__':
    tests = native_tests()
    warnings = check_log(Path(sys.argv[1]).read_text(encoding='utf-8'), tests, exact=True)
    for name in warnings:
        item = diagnostic('QG701', f'{name}: expected at least two underscores')
        print(f'::{item["severity"]} title=QG-701::{item["formatted"]}')
    print(f'QG-604: {len(tests)} native tests accounted for; QG-701: {len(warnings)} naming warnings')
