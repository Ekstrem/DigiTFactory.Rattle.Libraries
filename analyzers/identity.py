"""QG-619 and QG-410: explicit context and API identities, not inferred from wire names."""

import re
from collections import defaultdict
from pathlib import Path

from .structure import project_name
from .syntax import children, field, path, position, qualified, walk


CONTEXT = 'dtf_seedworks::BoundedContext'
API = 'dtf_crosscutting::routing::ApiController'
DOCS = ('https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
        '86813b39ba50c00189b926cfbf6f0d57c764bc05/Docs/qg/')


def hints(filename, project):
    # Accept both path separators, including Windows paths in a Linux report.
    parts = re.split(r'[/\\]+', str(filename))[:-1]
    folder = next((p[3:] for p in parts if len(p) > 3 and p[:3].lower() == 'bc-'), None)
    derived = next((parts[i] for i in range(len(parts) - 1, 0, -1)
                    if parts[i - 1] == 'src' and project_name(Path(parts[i]))), None)
    return project or derived, folder, derived


def bases(source, trait):
    # `trait A: T` and `trait A where Self: T` are equivalent. A bound on a
    # generic parameter (trait A<U: T>) does NOT make A a marker.
    for item in children(trait):
        if item.type == 'trait_bounds':
            yield from map(source.resolve, children(item))
        if item.type == 'where_clause':
            for predicate in children(item):
                if predicate.type == 'where_predicate' and path(field(predicate, 'left')) == 'Self':
                    yield from map(source.resolve, children(field(predicate, 'bounds')))


def context_markers(source, traits):
    ancestors = {qualified(t): set(bases(source, t)) for t in traits}
    markers = {CONTEXT}
    while True:
        found = {name for name, parents in ancestors.items() if parents & markers} - markers
        if not found:
            break
        markers.update(found)
    for trait in traits:
        if qualified(trait) in markers and qualified(trait) != CONTEXT:
            yield field(trait, 'name')


def controller_name(source, impl, aliases):
    at = field(impl, 'type')
    name = source.resolve(at)
    visited = set()
    while name in aliases and name not in visited:
        visited.add(name)
        name = source.resolve(aliases[name])
    if name in visited:
        return ''
    return name


def inspect(source, filename, project, report):
    nodes = list(walk(source.tree.root_node))
    traits = [n for n in nodes if n.type == 'trait_item']
    service, folder, derived = hints(filename, project)
    expected = service.split('.')[0] if service else folder
    for at in context_markers(source, traits):
        name = path(at)
        report.setdefault('contexts', []).append({**position(at), 'name': name,
            'project': service, 'folder': folder, 'expected': expected})
        if not expected:
            report['gaps'].append({**position(at), 'reason': f'no context for {name}: specify --project'})
            continue
        if (name != 'I' + expected or (folder and folder.casefold() != expected.casefold()) or
                (derived and derived.split('.')[0].casefold() != expected.casefold())):
            report['diagnostics'].append({**position(at), 'id': 'QG619', 'severity': 'error', 'rule': name,
                'message': f"Context '{name}' does not match '{expected}': project={service}, "
                           f"src={derived}, BC={folder}; expected I{expected} in BC-{expected}",
                'help': DOCS + '07-crosscutting.md#qg-619'})

    declarations = {qualified(n): field(n, 'name') for n in nodes
                    if n.type in ('struct_item', 'enum_item', 'union_item')}
    aliases = {qualified(n): field(n, 'type') for n in nodes if n.type == 'type_item'}
    implementations = [(impl, source.resolve(field(impl, 'trait'))) for impl in nodes
                       if impl.type == 'impl_item' and field(impl, 'trait')]
    by_type = defaultdict(set)
    for impl, base in implementations:
        by_type[source.resolve(field(impl, 'type'))].add(base.rsplit('::', 1)[-1])
    seen = set()
    for impl, base in implementations:
        if base == CONTEXT:
            target = source.resolve(field(impl, 'type'))
            for fn in children(field(impl, 'body')):
                if fn.type == 'function_item' and path(field(fn, 'name')) == 'description':
                    at = field(impl, 'type')
                    if not target:
                        report['gaps'].append({**position(at), 'reason': 'cannot resolve BoundedContext type'})
                        continue
                    report.setdefault('descriptions', []).append({**position(at), 'name': target, 'traits': sorted(by_type[target])})
        if base != API:
            continue
        target = controller_name(source, impl, aliases)
        at = declarations.get(target, field(impl, 'type'))
        if not target:
            report['gaps'].append({**position(at), 'reason': 'cannot resolve ApiController type'})
            continue
        if target in seen:
            continue
        seen.add(target)
        name = target.rsplit('::', 1)[-1]
        report.setdefault('controllers', []).append({**position(at), 'name': target})
        # Preserve the original Roslyn exceptions, including its broader Internal* prefix.
        if (name in ('CommandController', 'QueryController', 'Program') or name.startswith('Internal')
                or name.endswith(('Application', 'Extensions'))):
            continue
        report['diagnostics'].append({**position(at), 'id': 'QG410', 'severity': 'error', 'rule': name,
            'message': f"API controller '{name}': expected CommandController, QueryController or Internal*",
            'help': DOCS + '05-api.md#qg-410'})


def require_context(reports):
    """One domain per invocation. Anchor missing declarations on the first input file."""
    first = next(iter(reports.values()))
    markers = [m['name'] for r in reports.values() for m in r.get('contexts', ())]
    if len(markers) != 1:
        first['diagnostics'].append({'id': 'QG002', 'severity': 'error', 'line': 1, 'column': 1,
            'rule': 'BoundedContext', 'message': f'Expected exactly one IContext marker, found {len(markers)}',
            'help': DOCS + '01-domain.md#qg-002'})
    descriptions = [d for r in reports.values() for d in r.get('descriptions', ())]
    if not descriptions or (len(markers) == 1 and not any(markers[0] in d['traits'] for d in descriptions)):
        first['diagnostics'].append({'id': 'QG003', 'severity': 'error', 'line': 1, 'column': 1,
            'rule': 'description', 'message': 'Expected BoundedContext::description and the marker impl on the same type and file',
            'help': DOCS + '01-domain.md#qg-003'})
    first['diagnostics'].sort(key=lambda d: (d['line'], d['column'], d['id']))
