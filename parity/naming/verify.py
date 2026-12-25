"""Compare a dedicated //parity/naming:naming_tests log with the public QG701 CLI."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
if __name__ == '__main__':
    sys.path.insert(0, str(ROOT))
from analyzers.catalog import diagnostic
from parity.native import check_log


SOURCE = 'parity/naming/lib.rt'
SHORT = 'double_value'
VALID = 'double_zero_returns_zero'


def verify_log(text):
    warnings = check_log(text, [f'naming::{SHORT}', f'naming::{VALID}'], exact=True)
    if warnings != [f'naming::{SHORT}']:
        raise ValueError(f'Unexpected native QG701 warnings: {warnings}')
    # This log must be isolated even from results outside the dtf_* namespace.
    rows = [parts for line in text.splitlines() if (parts := line.split()) and
            parts[0].lower() in ('ok', 'fail', 'failed', 'ignored', 'skipped')]
    if sorted(rows) != sorted([['ok', f'dtf_naming::tests::{name}'] for name in (SHORT, VALID)]):
        raise ValueError(f'Expected exactly two passing naming tests: {rows}')


def verify_source():
    run = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers', '--suite', 'naming',
                          '--json', SOURCE], cwd=ROOT, capture_output=True, encoding='utf-8')
    expected = diagnostic('QG701', 'Expected Method_When_Should (at least two underscores)',
                          rule=SHORT, line=9, column=8)
    report = {SOURCE: {'operations': [], 'diagnostics': [expected], 'gaps': []}}
    if run.returncode or run.stderr or json.loads(run.stdout) != report or expected['severity'] != 'warning':
        raise ValueError(f'Unexpected QG701 CLI result ({run.returncode}): {run.stderr}{run.stdout}')
    return expected


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('log', type=Path)
    args = parser.parse_args()
    try:
        verify_log(args.log.read_text(encoding='utf-8'))
        warning = verify_source()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
    print(f'::warning file={SOURCE},line={warning["line"]},col={warning["column"]},title=QG-701::'
          f'{SHORT}: {warning["formatted"]}')
    print(f'QG-701: both tests passed; static and native agree: {SHORT} warned, {VALID} accepted')
