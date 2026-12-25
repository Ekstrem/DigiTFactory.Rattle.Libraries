"""Run pinned xUnit tests in fresh databases, then exchange real rows via EF / Rattle."""

import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from compat.analyzers.verify import check_trx
from compat.original.verify import DATABASE, assembly, checked_source, inventory


def database_groups(suites):
    groups = {}
    for project in DATABASE:
        for full in suites[project]:
            suite, _ = full.removeprefix(assembly(project) + '.').split('.', 1)
            groups.setdefault((project, suite), []).append(full)
    if len(groups) != 4 or sum(map(len, groups.values())) != 5:
        raise ValueError('Unexpected PostgreSQL source suites')
    return groups


def main(source, bindir, work):
    if not re.fullmatch('/tmp/dtf-pg[.][a-zA-Z0-9]{8}', str(work)) or not (work / '.s.PGSQL.5432').is_socket():
        raise ValueError('Expected the private test cluster from postgres/live.sh')
    checked_source(source)
    suites = inventory(source)
    env = {k: os.environ[k] for k in ('HOME', 'PATH', 'DOTNET_ROOT') if k in os.environ}
    env['DTF_TEST_PG_SOCKET'] = str(work)
    env['DOTNET_CLI_TELEMETRY_OPTOUT'] = '1'
    for i, ((project, suite), expected) in enumerate(database_groups(suites).items()):
        # EF EnsureCreated checks for other tables in the entire database, not just its schema.
        database = f'oracle_{i}'
        subprocess.run([bindir / 'createdb', '-h', work, '-p', '5432', '-U', 'dtf_ci', database],
                       env=env, check=True, timeout=10)
        path = source / 'Examples' / project / f'DigiTFactory.Libraries.{project}.csproj'
        connection = f'Host={work};Port=5432;Username=dtf_ci;Database={database};Pooling=false;Timeout=5'
        subprocess.run(['dotnet', 'test', path, '-c', 'Release', '--no-build', '--no-restore',
                        '--filter', f'FullyQualifiedName~{suite}', '--results-directory', work,
                        '--logger', f'trx;LogFileName={suite}.trx'],
                       env={**env, 'DTF_TEST_POSTGRES': connection}, check=True, timeout=60)
        check_trx(work / f'{suite}.trx', expected)
    print('PostgreSQL source OK: 5 original xUnit cases, none skipped', flush=True)
    suite = 'EventBus.InMemory.Tests'
    bus = source / 'Examples' / suite / f'DigiTFactory.Libraries.{suite}.csproj'
    subprocess.run(['dotnet', 'test', bus, '-c', 'Release', '--no-build', '--no-restore',
                    '--results-directory', work, '--logger', 'trx;LogFileName=bus.trx'], env=env, check=True, timeout=60)
    check_trx(work / 'bus.trx', suites[suite])
    print('InMemory source OK: 3 original xUnit cases, none skipped', flush=True)
    dll = Path(__file__).parent / 'bin/Release/net10.0/Reference.dll'
    controls = 'InMemory controls OK: type isolation; durable order; observer errors; cancellation; snapshot; duplicates; concurrent changes'
    if subprocess.check_output(['dotnet', dll, 'bus'], env=env, text=True, timeout=30).splitlines() != [controls]:
        raise ValueError('Missing source InMemoryEventBus controls')
    print(controls, flush=True)
    for command, marker in [(['dotnet', dll, 'seed'], 'EF seed OK: 7 query rows'),
                            (['dotnet', dll, 'fold-seed'], 'EF fold seed OK: Add 10 + 5'),
                            (['dotnet', dll, 'columns-seed'], 'EF columns seed OK: 2 rows at 42'),
                            (['bazel-bin/compat/postgres/exchange'], 'Rattle exchange OK: Full ES rebuild writes 2 then 0; filtered query OK; custom fold 10/15/23; columns 42/93'),
                            (['dotnet', dll, 'columns-verify'], 'EF columns verify OK: 3 rows, 93 -> 120'),
                            (['dotnet', dll, 'fold-verify'], 'EF fold verify OK: Set 23, added 15'),
                            (['dotnet', dll, 'verify'], 'EF verify OK: Full ES correlation 42/93/miss, duplicate accepted and rolled back; IQueryable OK'),
                            (['dotnet', dll, 'composition'], 'EF composition OK: cancelled at 42, resumed to 93; both rebuilds match incremental')]:
        if subprocess.check_output(command, env=env, text=True, timeout=30).splitlines() != [marker]:
            raise ValueError(f'Expected {marker}')
    print('PostgreSQL exchange OK: EF -> Rattle -> EF; events, JSONB deltas, projections, snapshots and state v1')
    print('PostgreSQL source Full ES OK: GetByCorrelationToken 42/93/miss; same token on another ID accepted and rolled back')
    print('PostgreSQL composition OK: missing rehydrator rejected; scoped stores 42/93; one shared bus, subscriber removed')
    print('PostgreSQL rebuild OK: missing projector rejected; EF cancelled at 42, resumed to 93; Rattle writes 2 then 0; both match incremental')
    print('PostgreSQL queries OK: EF and Rattle on 7 rows; ordered IDs 2,4,6,3; second page 6,3; literal text and count')
    print('PostgreSQL custom fold OK: EF Add 10+5 -> Rattle Set 23 -> EF; added 15; 42/50/93; repeat and fork rejected')
    print('PostgreSQL columns OK: EF 42 -> Rattle 93 -> EF 120; 8 columns, NULL and empty, literal text, stale and equal rejected')


if __name__ == '__main__':
    main(*map(Path, sys.argv[1:]))
