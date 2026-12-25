"""Run the complete pinned Roslyn suite and verify every xUnit case in VSTest's TRX."""

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'parity'))
from check import REV as REVISION, archived_inventory, source_archive
from descriptors import compare_roslyn, verify_catalog


ASSEMBLY = 'DigiTFactory.Libraries.Analyzers.Tests'
SUITE = f'{ASSEMBLY}.CodeShapeAnalyzerTests'
FACTS = (
    'QG615_JournalQueriesFile_ReportsEveryTypeInDeterministicSourceOrder',
    'QG615_SingleInternalTypeWithWrongFileName_ReportsExpectedFile',
    'QG615_NestedPrivateAndFileLocalTypes_AreAllowed',
    'QG615_PartialCompanion_HasSafeFileNameException',
    'QG615_GeneratedCode_IsNotAnalyzed',
    'QG616_JournalHelperMaterializationPattern_ReportsBoundaryDiagnostic',
    'QG616_CompliantReadOnlyCollectionHelper_HasNoDiagnostic',
    'QG616_ToListAtCallBoundary_IsAllowed',
    'QG616_LazySinglePassPipeline_IsAllowed',
    'QG616_IntentionalMutableCopy_IsAllowed',
    'QG616_SnapshotWithoutMaterializedCollectionUse_IsAllowed',
    'QG616_ToListThenForEach_ReportsMaterializedCollectionUse',
    'QG616_ToListThenRepeatedLinqPasses_ReportsMaterializedCollectionUse',
    'QG616_CustomSameNamedToList_IsNotConfusedWithLinq',
)
THEORY = 'QG615_SupportedSingleTypeWithMatchingFileName_HasNoDiagnostic'
SOURCES = (
    'public sealed class JournalQuery { }',
    'public sealed record JournalQuery();',
    'public struct JournalQuery { }',
    'public readonly record struct JournalQuery;',
    'public interface JournalQuery { }',
    'public enum JournalQuery { None }',
)
# Compare display names including the argument: six copies of one theory row must not pass.
TESTS = (tuple(f'{SUITE}.{method}' for method in FACTS)
         + tuple(f'{SUITE}.{THEORY}(source: "{source}")' for source in SOURCES))


def display(value):
    # xunit 2.9.3 uses ArgumentFormatter (assert.xunit 3603bc6): escape first, then limit
    # the argument to 50 code units followed by a quote and three middle dots. The source
    # contains only printable BMP strings and bools; reject a new kind rather than guessing.
    if isinstance(value, bool):
        return str(value)
    if not isinstance(value, str) or not value.isprintable() or any(ord(c) > 0xffff for c in value):
        raise ValueError(f'Unsupported InlineData: {value!r}')
    escaped = json.dumps(value, ensure_ascii=False)[1:-1]
    return '"' + escaped[:50] + '"' + ('···' if len(escaped) > 50 else '')


def arguments(text, line, method):
    raw = re.fullmatch(r'\s*\[InlineData\((.*)\)\]', text.splitlines()[line - 1])
    signature = re.findall(r'public (?:async )?(?:void|Task) ' + re.escape(method) + r'\(([^)]*)\)', text)
    if not raw or len(signature) != 1:
        raise ValueError(f'Unknown theory: {method}:{line}')
    values = json.loads('[' + raw[1] + ']')
    names = [p.strip().split() for p in signature[0].split(',')]
    result = []
    for (kind, name), value in zip(names, values, strict=True):
        if kind == 'string?' and value is None:
            result.append(f'{name}: null')
            continue
        if type(value) is not {'bool': bool, 'string': str, 'string?': str}.get(kind):
            raise ValueError(f'Unexpected argument type for {method}.{name}')
        result.append(f'{name}: {display(value)}')
    return '(' + ', '.join(result) + ')'


def all_cases(source):
    names, files = [], {}
    with source_archive(source) as archive:
        cases, _, _ = archived_inventory(archive)
        for key, (owner, origin) in cases.items():
            if owner != 'Analyzers.Tests':
                continue
            path, line = origin.split('#L')
            if path not in files:
                files[path] = archive.read(path).decode('utf-8-sig')
            method, sep, param = key.partition('[')
            if sep and param != f'inline:{line}]':
                raise ValueError(f'Unrecognized parameterization: {key}')
            suffix = arguments(files[path], int(line), method) if sep else ''
            names.append(f'{ASSEMBLY}.{Path(path).stem}.{method}{suffix}')
    if (len(files) != 10 or len(names) != 105 or len(set(names)) != len(names)
            or sum('(' in name for name in names) != 41
            or {n for n in names if n.startswith(SUITE + '.')} != set(TESTS)):
        raise ValueError('Analyzer inventory changed or ambiguous xUnit display names')
    return tuple(names)


def check_trx(path, tests):
    run = ET.parse(path).getroot()
    results = run.findall('./{*}Results')
    summaries = run.findall('./{*}ResultSummary')
    if len(results) != 1 or len(summaries) != 1 or summaries[0].get('outcome') not in ('Completed', 'Passed'):
        raise ValueError('Expected one completed TRX run')
    rows = results[0].findall('./{*}UnitTestResult')
    if len(rows) != len(results[0]) or len(rows) != len(run.findall('.//{*}UnitTestResult')):
        raise ValueError('Unexpected nested or non-unit test results')
    expected = Counter((name, 'Passed') for name in tests)
    actual = Counter((row.get('testName'), row.get('outcome')) for row in rows)
    if actual != expected:
        raise ValueError(f'Missing: {expected - actual}; unexpected: {actual - expected}')
    executions = {row.get('executionId') for row in rows}
    if not all(executions) or len(executions) != len(rows):
        raise ValueError('Missing or reused TRX executionId')
    counters = summaries[0].findall('./{*}Counters')
    required = ('total', 'executed', 'passed')
    if (len(counters) != 1 or any(counters[0].get(k) != str(len(tests)) for k in required)
            or any(v != '0' for k, v in counters[0].items() if k not in required)):
        raise ValueError('TRX counters disagree with the passing cases')


def verify_descriptors(source, directory, work):
    with source_archive(source) as archive:
        _, gates, diagnostics = archived_inventory(archive)
    verify_catalog(gates, diagnostics, REVISION)
    reader = Path(__file__).resolve().with_name('Descriptors.csproj')
    output = Path(work) / 'reader'
    subprocess.run(['dotnet', 'build', reader, '-c', 'Release', '-warnaserror',
                    f'-p:AnalyzerBin={directory}', f'-p:DtfSource={source}', f'-p:BaseIntermediateOutputPath={Path(work) / "obj"}/',
                    '-o', output], check=True, timeout=120)
    raw = subprocess.check_output(['dotnet', output / 'Descriptors.dll', directory], timeout=60)
    compare_roslyn(json.loads(raw), diagnostics)
    for mode in ('--testing', '--resilience', '--completion', '--domain-types', '--factories', '--specifications',
                 '--services', '--application'):
        subprocess.run(['dotnet', output / 'Descriptors.dll', directory, mode], check=True, timeout=60)
    subprocess.run(['dotnet', output / 'Descriptors.dll', directory, '--storage', source], check=True, timeout=60)
    print('Descriptors OK: 57 original + Api and Master = 59 Roslyn IDs; '
          'assembly, class, severity, HelpLinkUri and message suffix verified')


def main(source):
    revision = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True, timeout=10)
    if revision.strip() != REVISION:
        raise ValueError('Expected the reviewed .NET revision')
    tests = all_cases(source)
    project = source / 'Examples' / 'Analyzers.Tests' / f'{ASSEMBLY}.csproj'
    # Nine analyzer project references. Bound MSBuild concurrency but do not filter tests.
    subprocess.run(['dotnet', 'build', project, '-c', 'Release', '-m:2', '-p:WarningsAsErrors=NU1603'],
                   check=True, timeout=300)
    with TemporaryDirectory(prefix='dtf-analyzers-') as work:
        subprocess.run(['dotnet', 'test', project, '-c', 'Release', '--no-build', '--no-restore',
                        '--results-directory', work, '--logger', 'trx;LogFileName=original.trx'], check=True, timeout=300)
        check_trx(Path(work) / 'original.trx', tests)
        verify_descriptors(source, project.parent / 'bin/Release/net10.0', work)
    print(f'Analyzers source OK: {len(tests)} original xUnit cases, none skipped; '
          f'CodeShapeAnalyzerTests: {len(TESTS)}; each TRX name and execution verified')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python3 compat/analyzers/verify.py SOURCE_DOTNET')
    main(Path(sys.argv[1]).resolve())
