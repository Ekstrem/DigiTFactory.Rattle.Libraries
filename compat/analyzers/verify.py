"""Run the pinned Roslyn code-shape tests and verify every xUnit case in VSTest's TRX."""

import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


REVISION = '86813b39ba50c00189b926cfbf6f0d57c764bc05'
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


def check_trx(path):
    run = ET.parse(path).getroot()
    results = run.findall('./{*}Results')
    summaries = run.findall('./{*}ResultSummary')
    if len(results) != 1 or len(summaries) != 1 or summaries[0].get('outcome') not in ('Completed', 'Passed'):
        raise ValueError('Expected one completed TRX run')
    rows = results[0].findall('./{*}UnitTestResult')
    if len(rows) != len(results[0]) or len(rows) != len(run.findall('.//{*}UnitTestResult')):
        raise ValueError('Unexpected nested or non-unit test results')
    expected = Counter((name, 'Passed') for name in TESTS)
    actual = Counter((row.get('testName'), row.get('outcome')) for row in rows)
    if actual != expected:
        raise ValueError(f'Missing: {expected - actual}; unexpected: {actual - expected}')
    executions = {row.get('executionId') for row in rows}
    if not all(executions) or len(executions) != len(rows):
        raise ValueError('Missing or reused TRX executionId')
    counters = summaries[0].findall('./{*}Counters')
    required = ('total', 'executed', 'passed')
    if (len(counters) != 1 or any(counters[0].get(k) != str(len(TESTS)) for k in required)
            or any(v != '0' for k, v in counters[0].items() if k not in required)):
        raise ValueError('TRX counters disagree with the passing cases')


def main(source):
    revision = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True, timeout=10)
    if revision.strip() != REVISION:
        raise ValueError('Expected the reviewed .NET revision')
    project = source / 'Examples' / 'Analyzers.Tests' / f'{ASSEMBLY}.csproj'
    # Nine analyzer project references. Bound MSBuild concurrency; the selected xUnit class
    # forms one collection, so its repeated Roslyn compilations run sequentially.
    subprocess.run(['dotnet', 'build', project, '-c', 'Release', '-m:2', '-p:WarningsAsErrors=NU1603'],
                   check=True, timeout=300)
    with TemporaryDirectory(prefix='dtf-analyzers-') as work:
        subprocess.run(['dotnet', 'test', project, '-c', 'Release', '--no-build', '--no-restore',
                        '--filter', f'FullyQualifiedName~{SUITE}.', '--results-directory', work,
                        '--logger', 'trx;LogFileName=original.trx'], check=True, timeout=180)
        check_trx(Path(work) / 'original.trx')
    print('Analyzers source OK: CodeShapeAnalyzerTests 20 original xUnit cases (14 Fact + 6 InlineData), none skipped')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python3 compat/analyzers/verify.py SOURCE_DOTNET')
    main(Path(sys.argv[1]).resolve())
