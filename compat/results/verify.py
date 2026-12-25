"""Compare each actual SeedWorks decision with an independent, finite truth table."""

from collections import Counter
from itertools import product
from pathlib import Path
import subprocess
import sys


def reference():
    rows = []
    for case in product('PWE', repeat=4):
        calls = 'ab' if 'E' in case[:2] else 'abcd'
        visited = case[:len(calls)]
        verdict = 'E' if 'E' in visited else 'W' if 'W' in visited else 'S'
        reasons = ''.join(name for name, check in zip(calls, visited, strict=True) if check == verdict)
        event = '-' if verdict == 'E' else f'42:93:{verdict}:{reasons[:1]}'
        rows.append('|'.join((''.join(case), calls, verdict, reasons, event)))
    return rows


def verify(label, rows):
    expected = reference()
    if len(rows) != len(expected):
        raise ValueError(f'{label}: expected {len(expected)} decisions, got {len(rows)}')
    for i, (actual, wanted) in enumerate(zip(rows, expected, strict=True), 1):
        if actual != wanted:
            raise ValueError(f'{label} row {i}: expected {wanted}, got {actual[:100]!r}')


def main():
    dll = Path(__file__).parent / 'dotnet/bin/Release/net10.0/Reference.dll'
    for label, command in (('SeedWorks', ['dotnet', dll]), ('Rattle', ['bazel-bin/compat/results/decisions'])):
        verify(label, subprocess.check_output(command, timeout=30, encoding='utf-8').splitlines())
    outcomes = Counter(row.split('|')[2] for row in reference())
    print(f'Decision matrix OK: .NET and Rattle; {outcomes.total()} cases; {outcomes["S"]} success, '
          f'{outcomes["W"]} warnings, {outcomes["E"]} exceptions; {outcomes["S"] + outcomes["W"]} publishable')


if __name__ == '__main__':
    if len(sys.argv) != 1:
        raise SystemExit('Run from the library root after both builds')
    main()
