"""Verify the complete source partition; run the four non-database application projects."""

import re
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from compat.analyzers import verify as roslyn
from compat.crosscutting import verify as crosscutting


PROJECTS = {'Hive.Employee.Tests': 15, 'Testing.Tests': 4, 'ValueObjectSerialization.Tests': 8,
            'EventBus.Serialization.Tests': 6}
DATABASE = {'CommandRepository.Postgres.Tests': 4, 'ReadRepository.Postgres.Tests': 1}
COUNTS = {**PROJECTS, **DATABASE, 'EventBus.InMemory.Tests': 3, 'CrossCutting.Tests': 6, 'Analyzers.Tests': 105}


def checked_source(source):
    git = ['git', '-C', source]
    if subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() != roslyn.REVISION:
        raise ValueError('Expected the reviewed .NET revision')
    inputs = ['*.cs', '*.csproj', '*.props', '*.targets', 'global.json', ':(icase)nuget.config']
    if (subprocess.check_output([*git, 'diff', '--name-only', roslyn.REVISION, '--', *inputs]) or
            subprocess.check_output([*git, 'ls-files', '--others', '--exclude-standard', '--', *inputs])):
        raise ValueError('Unexpected changes to .NET build inputs')


def assembly(project):
    return 'DigiTFactory.Libraries.' + project.removeprefix('Hive.')


def display_name(project, key, origin, text):
    path, line = origin.split('#L')
    owner = Path(path).stem
    prefix = assembly(project)
    if (not re.search(r'\bnamespace\s+' + re.escape(prefix) + r'[;\s]', text) or
            not re.search(r'\bclass\s+' + re.escape(owner) + r'\b', text)):
        raise ValueError(f'Unexpected namespace or class: {origin}')
    method, sep, param = key.partition('[')
    suffix = ''
    if sep:
        if project in DATABASE and param == f'inline:{line}]':
            suffix = roslyn.arguments(text, int(line), method)
        elif (project == 'ValueObjectSerialization.Tests' and param in ('JsonEnvelope]', 'Protobuf]', 'MessagePack]')
              and method + '(ValueObjectSerializationFormat format)' in text.splitlines()[int(line)-1]):
            suffix = f'(format: {param[:-1]})'
        else:
            raise ValueError(f'Unexpected parameterization: {key}')
    return f'{prefix}.{owner}.{method}{suffix}'


def inventory(source):
    """Use exactly the same pinned source lines as the parity matrix, not TRX discovery."""
    suites = defaultdict(list)
    with roslyn.source_archive(source) as archive:
        cases, _, _ = roslyn.archived_inventory(archive)
        for key, (project, origin) in cases.items():
            if project != 'Analyzers.Tests':
                text = archive.read(origin.split('#L')[0]).decode('utf-8-sig')
                suites[project].append(display_name(project, key, origin, text))
    suites['Analyzers.Tests'].extend(roslyn.all_cases(source))
    if ({p: len(names) for p, names in suites.items()} != COUNTS or
            len({name for names in suites.values() for name in names}) != 152 or
            Counter(suites['CrossCutting.Tests']) != Counter(crosscutting.TESTS)):
        raise ValueError('Incorrect .NET project split or ambiguous xUnit display names')
    return dict(suites)


def run_project(source, project, expected):
    csproj = source / 'Examples' / project / (assembly(project) + '.csproj')
    subprocess.run(['dotnet', 'build', csproj, '-c', 'Release', '-m:2', '-p:WarningsAsErrors=NU1603'],
                   check=True, timeout=300)
    with TemporaryDirectory() as work:
        subprocess.run(['dotnet', 'test', csproj, '-c', 'Release', '--no-build', '--no-restore',
                        '--results-directory', work, '--logger', 'trx;LogFileName=original.trx'],
                       check=True, timeout=180)
        roslyn.check_trx(Path(work) / 'original.trx', expected)
    print(f'Original {project} OK: {len(expected)} passed; exact TRX names, arguments and executions', flush=True)


def main(source):
    checked_source(source)
    suites = inventory(source)
    for project in PROJECTS:
        run_project(source, project, suites[project])


if __name__ == '__main__':
    main(Path(sys.argv[1]))
