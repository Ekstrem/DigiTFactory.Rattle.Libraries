"""Check the standalone PostgreSQL executable, not the native #[test] suite.

This is a source convention, not a Rattle parser or a proof of execution. In
live_*.rt each public function must start at column one with a one-line DSN
signature. In live.rt put module declarations before a final, flat fn main()
with a single reserved early dispatch for the separate restart process.
Setup can pass &dsn to Client::connect and print the version and boundary.
Then use only literal call/println! pairs, four spaces, adjacent lines.
Blank lines and comments are fine between pairs. No aliases, generated calls
or conditional dispatch. CI must also build, run and check the process exit.
"""

import re
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BOUNDARY = 'PostgreSQL boundary OK: two connections, nullable text, JSONB, rollback, commit, SQLSTATE 23505'
RECOVERY = 'PostgreSQL recovery OK: 3 events, MV 50 -> 93, replay writes 1 then 0'
CORRELATION = 'PostgreSQL correlation OK: original receipt 42, head 93, no new decision'
DISPATCH = ('    if std::env::args().nth(1).as_deref() == Some("recover") {\n'
            '        live_flow::recover_after_restart(&dsn);\n'
            f'        println!("{RECOVERY}");\n'
            '        live_once::resolve_after_restart(&dsn);\n'
            f'        println!("{CORRELATION}");\n'
            '        return;\n'
            '    }\n')
VERSION = re.compile(r'PostgreSQL server_version_num=([1-9][0-9]{4,5})')
SCENARIO = re.compile(r'^pub fn ([a-zA-Z_]\w*)\(_?dsn: &str\) \{', re.M | re.ASCII)
NON_CODE = re.compile(r'//[^\n]*|/\*|\b[bc]?r(?P<hashes>#*)"|"(?:\\.|[^"\\])*"|'
                      r"'(?:\\.|[^'\\\n])'|\"", re.S)


def _code(text):
    """Mask comments and literals without moving line numbers or token offsets."""
    result = list(text)
    end = 0
    while token := NON_CODE.search(text, end):
        end = token.end()
        if token[0] == '/*':
            depth = 1
            for delimiter in re.finditer(r'/\*|\*/', text[end:]):
                depth += 1 if delimiter[0] == '/*' else -1
                if not depth:
                    end += delimiter.end()
                    break
            else:
                raise ValueError('Unterminated block comment')
        elif token['hashes'] is not None:
            close = '"' + token['hashes']
            stop = text.find(close, end)
            if stop < 0:
                raise ValueError('Unterminated raw string')
            end = stop + len(close)
        elif token[0] == '"':
            raise ValueError('Unterminated string')
        result[token.start():end] = re.sub(r'[^\n]', ' ', text[token.start():end])
    return ''.join(result)


def _check_main(text, calls):
    code = _code(text)
    pos = text.find(DISPATCH)
    if pos < 0 or code[pos:pos + len(DISPATCH)] != _code(DISPATCH):
        raise ValueError('Missing recovery dispatch')
    code = code[:pos] + re.sub(r'[^\n]', ' ', DISPATCH) + code[pos + len(DISPATCH):]
    main = re.fullmatch(r'(.*?)^fn main\(\) \{\n([^{}]*)^}\s*', code, re.M | re.S)
    if not main:
        raise ValueError('Expected a final flat fn main() in live.rt')
    prefix = re.sub(r'^(?:pub )?mod live_\w+;[ \t]*$', '', main[1], flags=re.M)
    lines = text.split('\n')
    start = code.count('\n', 0, main.start(2))
    setup = []
    seen = set()
    marker = None
    # The trailing empty split item corresponds to the closing brace; it must
    # not stand in for the last call's marker.
    for i, line in enumerate(main[2].split('\n'), start):
        if marker is not None:
            if lines[i] != marker:
                raise ValueError(f'live.rt:{i + 1}: expected {marker.strip()}')
            marker = None
        elif not line.strip():
            continue
        elif line in calls and line == lines[i]:
            name = calls[line]
            if name in seen:
                raise ValueError(f'Duplicate live call: {name}')
            seen.add(name)
            marker = f'    println!("ok {name}");'
        elif seen:
            raise ValueError(f'live.rt:{i + 1}: unexpected statement after live dispatch began')
        else:
            if (lines[i].startswith('    println!("PostgreSQL server_version_num={}", ')
                    or lines[i] == f'    println!("{BOUNDARY}");'):
                line = line.replace('println!', '', 1)
            setup.append(line)

    # A preceding closure or attribute could silently disable the first call.
    if setup and not setup[-1].rstrip().endswith(';'):
        raise ValueError('Expected a complete setup statement before live dispatch')
    # Reserve live module references, DSN calls and result output for the pairs.
    other = '\n'.join([prefix, *setup]).replace('Client::connect(&dsn)', '')
    if re.search(r'\b(?:live_\w+|print|println|fn\s+main)\b|&\s*dsn\b', other):
        raise ValueError('Unexpected live call or marker outside the dispatch in live.rt')
    missing = set(calls.values()) - seen
    if missing:
        raise ValueError(f'Missing live calls: {sorted(missing)}')


def live_tests() -> dict[str, str]:
    src = ROOT / 'postgres/src'
    tests, calls = {}, {}
    for path in sorted(src.glob('live_*.rt')):
        code = _code(path.read_text(encoding='utf-8'))
        before = len(tests)
        for public in re.finditer(r'\bpub\s+(?:(?:async|const|unsafe|extern)\s+)*fn\b', code):
            line = code.count('\n', 0, public.start()) + 1
            match = SCENARIO.match(code, public.start())
            if not match or match[1].count('_') < 2:
                raise ValueError(f'Unrecognised live signature or name: {path.name}:{line}')
            name = f'postgres::{match[1]}'
            if name in tests:
                raise ValueError(f'Duplicate live scenario: {name}')
            tests[name] = f'../postgres/src/{path.name}#L{line}'
            calls[f'    {path.stem}::{match[1]}(&dsn);'] = name
        if before == len(tests):
            raise ValueError(f'No live scenarios in {path.name}')
    if not tests:
        raise ValueError('No PostgreSQL live scenarios found')
    _check_main((src / 'live.rt').read_text(encoding='utf-8'), calls)
    return tests


def check_log(text, expected):
    """Require the executable's stdout only, with each record exactly once."""
    actual = Counter(text.replace('\r\n', '\n').removesuffix('\n').split('\n'))
    versions = [m for line in actual if (m := VERSION.fullmatch(line))]
    if len(versions) != 1:
        raise ValueError('Expected one PostgreSQL server_version_num')
    version = versions[0]
    required = Counter([version[0], BOUNDARY, *(f'ok {name}' for name in expected)])
    if not expected or actual != required:
        raise ValueError(f'Missing: {sorted(required - actual)}; extra or duplicate: {sorted(actual - required)}')
    return version[1]


def main(args):
    if len(args) != 2:
        raise SystemExit('Usage: python3 parity/live.py LOG RECOVERY_LOG')
    try:
        tests = live_tests()
        version = check_log(Path(args[0]).read_bytes().decode('utf-8'), tests)
        if Path(args[1]).read_text(encoding='utf-8').splitlines() != [RECOVERY, CORRELATION]:
            raise ValueError('Missing or unexpected post-restart output')
    except (OSError, ValueError) as error:
        raise SystemExit(f'PostgreSQL live: {error}') from None
    print(f'PostgreSQL live OK: {len(tests)} scenarios; server_version_num={version}; boundary OK')


if __name__ == '__main__':
    main(sys.argv[1:])
