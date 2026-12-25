"""Run pinned xUnit tests in fresh databases, then exchange real rows via EF / Rattle."""

import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree as ET


def passed(path, expected):
    root = ET.parse(path)
    outcomes = root.findall('./{*}Results/{*}UnitTestResult')
    actual = Counter((row.attrib['testName'].split('(')[0].split('.')[-1], row.attrib['outcome'])
                     for row in outcomes)
    if actual != Counter((method, 'Passed') for method in expected):
        raise ValueError(f'Unexpected xUnit results: {actual}')


def main(source, bindir, work):
    if not re.fullmatch('/tmp/dtf-pg[.][a-zA-Z0-9]{8}', str(work)) or not (work / '.s.PGSQL.5432').is_socket():
        raise ValueError('Expected the private test cluster from postgres/live.sh')
    if subprocess.check_output(['git', '-C', source, 'rev-parse', 'HEAD']).strip() != b'86813b39ba50c00189b926cfbf6f0d57c764bc05':
        raise ValueError('Expected the reviewed .NET revision')
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'DOTNET_ROOT') if k in os.environ}
    env['DTF_TEST_PG_SOCKET'] = str(work)
    env['DOTNET_CLI_TELEMETRY_OPTOUT'] = '1'
    tests = [
        ('Command', 'EventStoreRegistrationTests', ['AddEventStorePostgres_AllowsConsumerMigrationsAssembly'] * 2),
        ('Command', 'FullEventSourcingRehydrationTests', ['FullEs_PostgreSQL_SavesReplaysReadsHistoryAndRejectsDuplicateVersion']),
        ('Command', 'EventStoreRebuildServiceTests', ['Rebuild_PostgreSQL_WhenEventsExist_ProjectsInVersionOrder']),
        ('Read', 'PostgresReadRepositoryTests', ['PostgreSQL_UpsertReadAndVersionedReplay_ArePersistentAndIdempotent']),
    ]
    for i, (side, suite, expected) in enumerate(tests):
        # EF EnsureCreated checks for other tables in the entire database, not just its schema.
        database = f'oracle_{i}'
        subprocess.run([bindir / 'createdb', '-h', work, '-p', '5432', '-U', 'dtf_ci', database],
                       env=env, check=True, timeout=10)
        project = side + 'Repository.Postgres.Tests'
        path = source / 'Examples' / project / f'DigiTFactory.Libraries.{project}.csproj'
        connection = f'Host={work};Port=5432;Username=dtf_ci;Database={database};Pooling=false;Timeout=5'
        subprocess.run(['dotnet', 'test', path, '-c', 'Release', '--no-build', '--no-restore',
                        '--filter', f'FullyQualifiedName~{suite}', '--results-directory', work,
                        '--logger', f'trx;LogFileName={suite}.trx'],
                       env={**env, 'DTF_TEST_POSTGRES': connection}, check=True, timeout=60)
        passed(work / f'{suite}.trx', expected)
    print('PostgreSQL source OK: 5 original xUnit cases, none skipped', flush=True)
    suite = 'EventBus.InMemory.Tests'
    bus = source / 'Examples' / suite / f'DigiTFactory.Libraries.{suite}.csproj'
    subprocess.run(['dotnet', 'test', bus, '-c', 'Release', '--no-build', '--no-restore',
                    '--results-directory', work, '--logger', 'trx;LogFileName=bus.trx'], env=env, check=True, timeout=60)
    passed(work / 'bus.trx', ['PublishAsync_WaitsForDurableHandler_ThenDispatchesProjection',
                              'PublishAsync_DurableFailure_PropagatesAndSkipsProjection',
                              'PublishAsync_DurableHandlerWithObserver_DeliversOnlyOnce'])
    print('InMemory source OK: 3 original xUnit cases, none skipped', flush=True)
    dll = Path(__file__).parent / 'bin/Release/net10.0/Reference.dll'
    for command, marker in [(['dotnet', dll, 'seed'], 'EF seed OK'),
                            (['bazel-bin/compat/postgres/exchange'], 'Rattle exchange OK'),
                            (['dotnet', dll, 'verify'], 'EF verify OK: Full ES correlation 42/93/miss, duplicate accepted and rolled back'),
                            (['dotnet', dll, 'composition'], 'EF composition OK')]:
        if subprocess.check_output(command, env=env, text=True, timeout=30).splitlines() != [marker]:
            raise ValueError(f'Expected {marker}')
    print('PostgreSQL exchange OK: EF -> Rattle -> EF; events, JSONB deltas, projections, snapshots and state v1')
    print('PostgreSQL source Full ES OK: GetByCorrelationToken 42/93/miss; same token on another ID accepted and rolled back')
    print('PostgreSQL composition OK: missing rehydrator rejected; scoped stores 42/93; one shared bus, subscriber removed')


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
