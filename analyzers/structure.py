"""Check one Rattle service tree (QG-618) without reading or evaluating BUILD files."""

import argparse
import json
import re
import stat
import sys
from pathlib import Path


HELP = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/07-crosscutting.md#qg-618')
REQUIRED = ('Api', 'Application', 'Domain', 'DomainServices', 'InternalContracts',
            'Storage', 'Domain.Tests', 'IntegrationTests')


def project_name(path: Path) -> tuple[str, str] | None:
    """Split a project directory name, preserving dotted layers such as Domain.Tests."""
    match = re.fullmatch(r'([A-Za-z][A-Za-z0-9_]*)\.([^.]+(?:\.[^.]+)*)', path.name)
    return (match[1], match[2]) if match else None


def _linked(info):
    # Windows directory junctions can look like ordinary directories to lstat.
    return stat.S_ISLNK(info.st_mode) or (
        hasattr(info, 'st_reparse_tag') and info.st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT)


def _markers(src, reject):
    """Identify candidates by either marker. Only a project's own BUILD qualifies."""
    builds, sources = set(), set()
    pending = [src]
    while pending:
        directory = pending.pop()
        for path in directory.iterdir():
            info = path.lstat()
            if _linked(info):
                reject(path, 'link', 'Use a local file or directory under src, not a symlink or junction')
            elif stat.S_ISDIR(info.st_mode):
                pending.append(path)
            elif stat.S_ISREG(info.st_mode):
                if directory.parent == src and path.name in ('BUILD.bazel', 'BUILD'):
                    builds.add(directory.name)
                if path.suffix == '.rt':
                    if directory == src:
                        reject(path, 'unowned-source', 'Move this source into a {Context}.{Layer} project')
                    else:
                        sources.add(path.relative_to(src).parts[0])
    return builds, sources


def analyze(root: Path) -> dict:
    """Report structure violations; propagate input and traversal errors to the caller."""
    if not stat.S_ISDIR(root.stat().st_mode):
        raise NotADirectoryError('Expected a service directory')
    src = root / 'src'
    diagnostics = []
    report = {'root': root.as_posix(), 'projects': [], 'diagnostics': diagnostics}

    def reject(path, rule, message):
        diagnostics.append({'path': path.relative_to(root).as_posix(), 'id': 'QG618', 'severity': 'error',
                            'rule': rule, 'message': message, 'help': HELP})

    try:
        info = src.lstat()
    except FileNotFoundError:
        info = None
    if info is not None and _linked(info):
        reject(src, 'link', 'Use a local src directory, not a symlink or junction')
        return report
    if info is None or not stat.S_ISDIR(info.st_mode):
        reject(src, 'source-root', 'Expected a src directory at the service root')
        return report

    builds, sources = _markers(src, reject)
    contexts = {}
    for name in sorted(builds | sources):
        path = src / name
        parts = project_name(path)
        if not parts:
            reject(path, 'project-name', f"Name project '{name}' using the {{Context}}.{{Layer}} convention")
            continue
        context, layer = parts
        # Diagnose incomplete projects in place instead of also calling their directory missing.
        contexts.setdefault(context, set()).add(layer)
        if name not in builds:
            reject(path, 'project-build', f"Project '{name}' requires its own BUILD.bazel or BUILD file")
        elif name not in sources:
            reject(path, 'project-source', f"Project '{name}' requires at least one .rt source file")
        else:
            report['projects'].append(name)

    if not contexts and not diagnostics:
        reject(src, 'single-context', 'No Rattle projects found; expected one bounded context under src')
    if len(contexts) > 1:
        reject(src, 'single-context', 'Expected exactly one bounded context; found: ' + ', '.join(sorted(contexts)))
    for context, layers in contexts.items():
        missing = [f'{context}.{layer}' for layer in REQUIRED if layer not in layers]
        if missing:
            reject(src, 'required-layers', 'Missing required layer projects: ' + ', '.join(missing))
    diagnostics.sort(key=lambda d: (d['path'], d['rule']))
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', metavar='ROOT', type=Path, help='service directory containing src')
    parser.add_argument('--json', action='store_true', help='emit the project inventory and diagnostics as JSON')
    args = parser.parse_args(argv)
    try:
        report = analyze(args.root)
    except OSError as exc:
        print(f'{args.root}: cannot inspect service structure: {exc}', file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif report['diagnostics']:
        for item in report['diagnostics']:
            print(f'{args.root / item["path"]}: {item["severity"]} {item["id"]}: '
                  f'{item["rule"]}: {item["message"]} ({item["help"]})')
    else:
        print(f'{args.root}: QG618 passed ({len(report["projects"])} Rattle projects)')
    return int(bool(report['diagnostics']))


if __name__ == '__main__':
    sys.exit(main())
