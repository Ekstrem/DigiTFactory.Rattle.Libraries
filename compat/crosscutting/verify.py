"""Run the pinned .NET 10 CrossCutting suite and verify each original Fact in TRX."""

import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


REVISION = '86813b39ba50c00189b926cfbf6f0d57c764bc05'
SUITE = 'DigiTFactory.Libraries.CrossCutting.Tests'
TESTS = tuple(f'{SUITE}.{name}' for name in (
    'HealthCheckExtensionsTests.AddDependencyHealthCheck_RegistersNamedCheckAndRunsProbe',
    'HealthCheckExtensionsTests.AddDependencyHealthCheck_ProbeThrows_ReturnsUnhealthyWithOriginalException',
    'ResiliencePoliciesTests.RetryWithJitter_TransientFailuresThenSuccess_MakesExpectedAttempts',
    'ResiliencePoliciesTests.Timeout_OperationExceedsLimit_CancelsOperationAndThrows',
    'ResiliencePoliciesTests.CircuitBreaker_FailureThresholdReached_OpensAndRejectsNextCall',
    'ResilientHttpClientExtensionsTests.AddResilientHttpClient_TransientFailureThenSuccess_RetriesConfiguredClient',
))


def check_trx(path):
    root = ET.parse(path)
    expected = Counter((name, 'Passed') for name in TESTS)
    actual = Counter((row.get('testName'), row.get('outcome'))
                     for row in root.findall('./{*}Results/{*}UnitTestResult'))
    if actual != expected:
        raise ValueError(f'Missing: {expected - actual}; unexpected: {actual - expected}')
    counters = root.findall('./{*}ResultSummary/{*}Counters')
    if len(counters) != 1 or any(counters[0].get(key) != str(len(TESTS)) for key in ('total', 'executed', 'passed')):
        raise ValueError('TRX counters disagree with the expected passing tests')


def main(source):
    revision = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True, timeout=10)
    if revision.strip() != REVISION:
        raise ValueError('Expected the reviewed .NET revision')
    peer = Path(__file__).resolve().with_name('Reference.csproj')
    subprocess.run(['dotnet', 'build', peer, '-c', 'Release', f'-p:DtfSource={source}',
                    '-p:WarningsAsErrors=NU1603'], check=True, timeout=180)
    subprocess.run(['dotnet', peer.parent / 'bin/Release/net10.0/Reference.dll'], check=True, timeout=30)
    project = source / 'Examples' / 'CrossCutting.Tests' / f'{SUITE}.csproj'
    subprocess.run(['dotnet', 'build', project, '-c', 'Release', '-p:WarningsAsErrors=NU1603'],
                   check=True, timeout=180)
    # The original timeout test disposes its callback registration when the delay resumes.
    # One CPU still permits interleaving. Serialize the testhost worker pool instead. Neither
    # the separate stress probe nor the build / CLI is constrained. Both TRXs must pass.
    for index in range(2):
        with TemporaryDirectory(prefix='dtf-crosscutting-') as work:
            subprocess.run(['dotnet', 'test', project, '-c', 'Release',
                            '--environment', 'DOTNET_ThreadPool_ForceMinWorkerThreads=1',
                            '--environment', 'DOTNET_ThreadPool_ForceMaxWorkerThreads=1',
                            '--no-build', '--no-restore', '--results-directory', work,
                            '--logger', 'trx;LogFileName=original.trx'], check=True, timeout=90)
            check_trx(Path(work) / 'original.trx')
            print(f'CrossCutting source OK: {len(TESTS)} original xUnit cases, none skipped; one worker, pass {index+1}/2')


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python3 compat/crosscutting/verify.py SOURCE_DOTNET')
    main(Path(sys.argv[1]).resolve())
