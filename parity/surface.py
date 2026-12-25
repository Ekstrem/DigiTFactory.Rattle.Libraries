"""Review every public type at the pinned revision; cross-check real Release metadata in CI."""

import argparse
from collections import Counter
import io
from pathlib import Path
import re
import subprocess
import zipfile

from check import REV, ROOT, UPSTREAM, require


HERE = Path(__file__).resolve().parent
PREFIX = 'DigiTFactory.Libraries.'
PACKAGES = {'SeedWorks': 106, 'EventBus.InMemory': 2, 'CommandRepository.Postgres': 12,
            'ReadRepository.Postgres': 4, 'CrossCutting': 3, 'Testing': 2}
PROJECTS = {'Source' if name == 'SeedWorks' else name: name for name in PACKAGES}
STATUSES = ('Профиль', 'Замена', 'Стенд', 'Пробел')
TYPE = re.compile(r'^[ \t]*public\s+(?:(?:static|readonly|abstract|sealed|partial)\s+)*'
                  r'(?:enum|interface|record(?:\s+(?:class|struct))?|struct|class)\s+'
                  r'(\w+)(?:\s*<([^>]+)>)?', re.M)


def index(repo):
    data = subprocess.check_output(['git', '-C', repo, 'archive', '--format=zip', REV, *PROJECTS], timeout=60)
    sources = {}
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        for path in sorted(archive.namelist()):
            if not path.endswith('.cs'):
                continue
            package = PROJECTS[path.split('/')[0]]
            text = archive.read(path).decode('utf-8-sig')
            spaces = re.findall(r'^[ \t]*namespace\s+([\w.]+)', text, re.M)
            require(len(spaces) == 1 and spaces[0].startswith(PREFIX), f'Unexpected namespace: {path}')
            for match in TYPE.finditer(text):
                name, args = match.groups()
                arity = f'`{1 + args.count(",")}' if args else ''
                symbol = spaces[0].removeprefix(PREFIX) + '.' + name + arity
                require(symbol not in sources, f'Ambiguous declaration: {symbol}')
                line = text.count('\n', 0, match.start(1)) + 1
                sources[symbol] = (package, f'{path}#L{line}')
    require(Counter(package for package, _ in sources.values()) == PACKAGES, 'Changed public type inventory')
    return sources


def target(spec):
    module, symbol = spec.split(':')
    require(re.fullmatch(r'[a-z_]+/[a-z_]+', module) and re.fullmatch(r'\w+', symbol), spec)
    owner, stem = module.split('/')
    path = f'{owner}/src/{stem}.rt'
    text = (ROOT / path).read_text(encoding='utf-8')
    matches = list(re.finditer(rf'^pub (?:struct|trait|enum|type|fn) {symbol}\b', text, re.M))
    require(len(matches) == 1, f'Missing or ambiguous target: {spec}')
    line = text.count('\n', 0, matches[0].start()) + 1
    return f'[`{symbol}`](../{path}#L{line})'


def report(sources, reviews):
    seen = set()
    rows = {name: [] for name in PACKAGES}
    counts = Counter()
    for row in reviews.splitlines():
        if not row or row.startswith('#'):
            continue
        space, names, status, targets, note = row.split('|')
        require(status in STATUSES and bool(note), f'Incomplete review: {row}')
        require((targets == '-') == (status == 'Пробел'), f'Wrong target status: {row}')
        links = '—' if targets == '-' else ', '.join(map(target, targets.split()))
        require(bool(links) and bool(names.split()), f'Empty group: {row}')
        for name in names.split():
            key = space + '.' + name
            require(key in sources and key not in seen, f'Unknown or repeated public type: {key}')
            seen.add(key)
            package, source = sources[key]
            counts[status] += 1
            label = key.removeprefix(package + '.').replace('`', '·')
            rows[package].append(f'| [`{label}`]({UPSTREAM}/{source}) | {status} | {links} | {note} |')
    require(seen == sources.keys(), f'Unreviewed types: {sorted(sources.keys() - seen)}')
    lines = ['# Публичные типы стабильных библиотек и Testing', '',
             f'Срез [1.0 / .NET 10]({UPSTREAM}/Docs/migrations/v1-net10.md) `{REV[:7]}` плюс Testing. '
             f'Всего **{len(seen)} типов**: ' + ', '.join(f'{s} — {counts[s]}' for s in STATUSES) + '.', '',
             'Число после `·` — количество параметров типа. Ссылки слева — объявления .NET, '
             'справа — ближайшие точки входа или представления Rattle. Классификация ручная, по семействам; '
             'она **не** означает совпадения всех членов или поведения. Отдельно см. [сценарии и QG](README.md).', '',
             '- **Профиль** — поведение доступно в описанных границах. Отмеченные ограничения остаются задачами.',
             '- **Замена** — иной механизм вместо конкретной технологии или идиомы CLR.',
             '- **Стенд** — только проверка миграции, не API для новых сервисов.',
             '- **Пробел** — самостоятельного аналога нет, не исключать автоматически как legacy.', '',
             '[Проверка](surface.py) берёт ссылки из git archive. CI независимо сверяет множество '
             '(сборка, namespace, имя, арность) со [свежими PE](../compat/results/dotnet/Surface.cs) '
             'из шести исходных проектов. Итоги по публичным MethodDef (включая конструкторы и аксессоры) '
             'и FieldDef — инвентаризация, не покрытие перегрузок. Не учитываются унаследованные члены. '
             'Внутренние типы, например AggregateResultFactory и SnapshotRepository, не входят в счётчик; '
             'их поведение проверяется через публичные точки входа.', '']
    for package, contents in rows.items():
        lines += [f'## {package} ({len(contents)})', '', '| Тип .NET | Статус | Rattle | Граница |',
                  '|---|---|---|---|', *sorted(contents), '']
    return '\n'.join(lines)


def compare(sources, output):
    seen = set()
    methods = fields = 0
    for line in output.splitlines():
        assembly, qualified, calls, data = line.split('\t')
        key = qualified.removeprefix(PREFIX)
        require(key in sources and qualified == PREFIX + key and assembly == PREFIX + sources[key][0]
                and key not in seen, f'Unreviewed, misplaced or duplicate CLR type: {line}')
        require(calls.isdecimal() and data.isdecimal(), f'Invalid member counts: {line}')
        seen.add(key)
        methods += int(calls)
        fields += int(data)
    require(seen == sources.keys(), f'Missing compiled types: {sorted(sources.keys() - seen)}')
    return methods, fields


def check(repo, *, write=False, assemblies=False):
    sources = index(repo)
    content = report(sources, (HERE / 'surface.txt').read_text(encoding='utf-8'))
    snapshot = HERE / 'surface.md'
    if write:
        snapshot.write_bytes(content.encode('utf-8'))
    require(snapshot.read_text(encoding='utf-8') == content, 'Stale public type review; run parity/check.py --write')
    if assemblies:
        git = ['git', '-C', repo]
        require(subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True).strip() == REV and
                not subprocess.check_output([*git, 'diff', '--name-only', REV, '--', *PROJECTS]) and
                not subprocess.check_output([*git, 'ls-files', '--others', '--exclude-standard', '--', *PROJECTS]),
                'Unexpected source revision or local build inputs')
        dlls = []
        for project, package in PROJECTS.items():
            framework = 'netstandard2.0' if package == 'Testing' else 'net10.0'
            dlls.append(repo / project / 'bin/Release' / framework / f'{PREFIX}{package}.dll')
        peer = ROOT / 'compat/results/dotnet/bin/Release/net10.0/Reference.dll'
        output = subprocess.check_output(['dotnet', peer, '--surface', *dlls], timeout=30, encoding='utf-8')
        methods, fields = compare(sources, output)
        print(f'Public surface OK: {len(dlls)} assemblies, {len(sources)} types, {methods} public MethodDef, {fields} public FieldDef')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('--assemblies', action='store_true')
    options = parser.parse_args()
    check(options.source, assemblies=options.assemblies)
