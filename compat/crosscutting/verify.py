"""Check the loopback HTTP control and every .NET 10 Fact. --vstest also requires an unmodified TRX run."""

import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree as ET


REVISION = '86813b39ba50c00189b926cfbf6f0d57c764bc05'
HTTP_MARKER = 'CrossCutting HTTP OK: typed DI; loopback GET 503 once; POST 201; exact headers and bodies'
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


def http(binary):
    result = subprocess.run(['dotnet', binary, '--http'], check=True, text=True, stdout=subprocess.PIPE, timeout=30)
    if result.stdout.splitlines() != [HTTP_MARKER]:
        raise ValueError(f'Expected exactly one HTTP control marker, got {result.stdout!r}')
    print(HTTP_MARKER)


def direct(binary):
    env = dict(os.environ, DOTNET_ThreadPool_ForceMinWorkerThreads='1', DOTNET_ThreadPool_ForceMaxWorkerThreads='1')
    result = subprocess.run(['dotnet', binary, '--facts'], env=env, check=True, text=True, stdout=subprocess.PIPE,
                            timeout=45)
    print(result.stdout, end='')
    expected = Counter('ok fact ' + name for name in TESTS)
    actual = Counter(result.stdout.splitlines())
    if actual != expected:
        raise ValueError(f'Missing: {expected - actual}; unexpected: {actual - expected}')


def main(source, vstest=False):
    revision = subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD'], text=True, timeout=10)
    if revision.strip() != REVISION:
        raise ValueError('Expected the reviewed .NET revision')
    peer = Path(__file__).resolve().with_name('Reference.csproj')
    subprocess.run(['dotnet', 'build', peer, '-c', 'Release', f'-p:DtfSource={source}',
                    '-p:WarningsAsErrors=NU1603'], check=True, timeout=180)
    binary = peer.parent / 'bin/Release/net10.0/Reference.dll'
    subprocess.run(['dotnet', binary], check=True, timeout=30)
    http(binary)
    for index in range(2):
        direct(binary)
        print(f'CrossCutting source OK: {len(TESTS)} original Fact methods, direct invocation; pass {index+1}/2')
    if vstest:
        project = source / 'Examples' / 'CrossCutting.Tests' / f'{SUITE}.csproj'
        with TemporaryDirectory(prefix='dtf-crosscutting-') as work:
            subprocess.run(['dotnet', 'test', project, '-c', 'Release', '--no-build', '--no-restore',
                            '--results-directory', work, '--logger', 'trx;LogFileName=original.trx'], check=True, timeout=90)
            check_trx(Path(work) / 'original.trx')
            print('CrossCutting VSTest OK: six passed in TRX')


if __name__ == '__main__':
    if len(sys.argv) < 2 or sys.argv[2:] not in ([], ['--vstest']):
        raise SystemExit('Usage: python3 compat/crosscutting/verify.py SOURCE_DOTNET [--vstest]')
    main(Path(sys.argv[1]).resolve(), bool(sys.argv[2:]))
