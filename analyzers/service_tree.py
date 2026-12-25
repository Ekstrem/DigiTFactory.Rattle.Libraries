"""Deterministic local source universe for the two service-wide boundary checks."""

import re
import stat
from pathlib import Path

from .crosscutting import generated
from .infrastructure import product_items
from .structure import _linked
from .syntax import Source


def identifier(name):
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', name):
        raise ValueError(f'Expected a simple identifier: {name!r}')
    return name


def _sources(root):
    pending = [root]
    while pending:
        for file in pending.pop().iterdir():
            info = file.lstat()
            if _linked(info):
                raise ValueError(f'Expected local sources, found a link or junction: {file}')
            if stat.S_ISDIR(info.st_mode):
                pending.append(file)
            elif file.suffix == '.rt':
                if not stat.S_ISREG(info.st_mode):
                    raise ValueError(f'Expected a regular source file: {file}')
                yield file.relative_to(root)


def sources(root: Path, report, *, domain=None):
    info = root.lstat()
    if _linked(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError('Expected a local service source directory')
    files = sorted(_sources(root), key=Path.as_posix)
    if domain and not any(len(p.parts) > 1 and p.parts[0] == domain for p in files):
        raise ValueError(f'Expected a direct child with .rt sources: {domain}')
    for relative in files:
        name = relative.as_posix()
        directories = (root.name, *relative.parent.parts)
        if relative.name == 'tests.rt' or any(part.endswith(('.Domain.Tests', '.IntegrationTests')) for part in directories):
            report['excluded'][name] = 'test source'
            continue
        if domain and relative.parts[0] == domain:
            report['excluded'][name] = 'domain project'
            continue
        try:
            source = Source((root / relative).read_bytes())
        except ValueError as exc:
            raise ValueError(f'{relative}: {exc}') from exc
        if generated(source):
            report['excluded'][name] = 'generated header'
            continue
        nodes = list(product_items(source.tree.root_node))
        if len(nodes) == 1:
            report['excluded'][name] = 'empty or test-only source'
            continue
        report['files'].append(name)
        yield name, source, nodes
    if not report['files']:
        raise ValueError('Expected non-empty product .rt sources')
