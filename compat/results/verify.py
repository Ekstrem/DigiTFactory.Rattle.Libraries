"""Compare SeedWorks decisions, keys, validation, single reads and legacy operations with independent tables."""

from collections import Counter
from itertools import product, zip_longest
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


KEY_ROWS = (
    'key|tenant/17|4294967295|no-token',
    'aggregate|Alpha|tenant/17|42|Previous|prior|17',
    'event|Alpha|tenant/17|01010101-0101-0101-0101-010101010101|42|02020202-0202-0202-0202-020202020202|'
    '93|Set|actor|WithWarnings|review|23',
    'interaction|0|SharedKernel',
    'interaction|1|Partners',
    'interaction|2|ClientSuppliers',
    'interaction|3|Conformist',
    'interaction|4|AntiCorruptionLayer',
    'interaction|5|OpenHostService',
    'interaction|6|PublishedLanguage',
    'interaction|7|SeparateWays',
)


def verify_keys(label, rows):
    for i, (actual, wanted) in enumerate(zip_longest(rows, KEY_ROWS), 1):
        if actual != wanted:
            raise ValueError(f'{label} keys row {i}: expected {wanted!r}, got {actual!r}')


VALIDATION_ROWS = (
    'empty|true|0',
    'passed|true|ab|0',
    'mixed|false|abc|a=-7|c=42',
    'again|abc|2|2',
    'duplicate-rule|aa|rejected',
    'duplicate-reason|ab|rejected',
    'outcome|false|warning=WithWarnings|stop=Exception',
    'unary|Set|true|false|false|true',
)


def verify_validation(label, rows):
    for i, (actual, wanted) in enumerate(zip_longest(rows, VALIDATION_ROWS), 1):
        if actual != wanted:
            raise ValueError(f'{label} validation row {i}: expected {wanted!r}, got {actual!r}')


# Compare only observable reads: [], [17], [23, 7, 93, 42]. The five interfaces
# are checked against .NET metadata, not exercised through a database adapter.
REPOSITORY_ROWS = (
    'read|0|Single|none|17|multiple',
    'read|1|First|none|17|23',
    'read|2|Last|none|17|42',
    'default|0|Single|none|17|multiple',
    'invalid|-1|out-of-range',
    'invalid|3|out-of-range',
)


def verify_repository(label, rows):
    for i, (actual, wanted) in enumerate(zip_longest(rows, REPOSITORY_ROWS), 1):
        if actual != wanted:
            raise ValueError(f'{label} repository row {i}: expected {wanted!r}, got {actual!r}')


# Explicit single-role specifications only. CLR nulls, roleless/dual instances
# and the compensating role-count defect are controls in the .NET probe alone.
LEGACY_ROWS = (
    'validators|ab|S||42:93:S:',
    'assertions|cd|W|cd|42:93:W:c',
    'mixed|badc|W|badc|42:93:W:b',
    'blocked|ab|E|a|-',
    'state-error|abcd|E|cd|-',
    'repeat|aacc|W|aacc|42:93:W:a',
    'empty|rejected',
    'scope|4|1|missing',
    # Case, validator (or custom operation) calls, input versions, delta size, decision, reasons, event.
    'free|0|93:93|0|S||93:93:S:',
    'allowed|1|93:93|0|S||93:93:S:',
    'denied|1|42:42|0|E|Model validation failed by Gate|-',
    'again|1|93:93|0|S||93:93:S:',
    'blank|1|93:93|0|E|Model validation failed by unknown|-',
    'spaces|1|42:42|0|E|Model validation failed by unknown|-',
    'custom|1|42:93|1|S||42:93:S:',
)


def verify_legacy(label, rows):
    for i, (actual, wanted) in enumerate(zip_longest(rows, LEGACY_ROWS), 1):
        if actual != wanted:
            raise ValueError(f'{label} legacy row {i}: expected {wanted!r}, got {actual!r}')


def main():
    dll = Path(__file__).parent / 'dotnet/bin/Release/net10.0/Reference.dll'
    commands = (('SeedWorks', ['dotnet', dll]), ('Rattle', ['bazel-bin/compat/results/decisions']))
    for label, command in commands:
        verify(label, subprocess.check_output(command, timeout=30, encoding='utf-8').splitlines())
    outcomes = Counter(row.split('|')[2] for row in reference())
    print(f'Decision matrix OK: .NET and Rattle; {outcomes.total()} cases; {outcomes["S"]} success, '
          f'{outcomes["W"]} warnings, {outcomes["E"]} exceptions; {outcomes["S"] + outcomes["W"]} publishable')
    for label, command in commands:
        verify_keys(label, subprocess.check_output([*command, '--keys'], timeout=30, encoding='utf-8').splitlines())
    print('SeedWorks keys OK: .NET and Rattle; generic key, typed aggregate, distinct AggregateId, 8 interactions')
    for label, command in commands:
        verify_validation(label, subprocess.check_output([*command, '--validation'], timeout=30, encoding='utf-8').splitlines())
    print('SeedWorks validation OK: .NET and Rattle; eager predicates, deferred reasons, duplicate rules and reasons, unary roles')
    for label, command in commands:
        verify_repository(label, subprocess.check_output([*command, '--repository'], timeout=30, encoding='utf-8').splitlines())
    print('SeedWorks repository OK: .NET contract checks for 5 interfaces; .NET and Rattle SingleReadMode, default and invalid tags')
    for label, command in commands:
        verify_legacy(label, subprocess.check_output([*command, '--legacy'], timeout=30, encoding='utf-8').splitlines())
    print('SeedWorks legacy OK: .NET and Rattle; ValidateCommand roles, aggregate scope and operation dispatch')


if __name__ == '__main__':
    if len(sys.argv) != 1:
        raise SystemExit('Run from the library root after both builds')
    main()
