"""Compiled QG-022 cases. Anchor warnings at the mod name, not the body file."""

from pathlib import Path


SRC = Path(__file__).parent / 'src/Example.Domain'
CASES = {
    'layout_root': ('lib', 'pub struct Root;', False),
    'layout_abstraction_upper': ('lib', 'pub mod Abstraction {', False),
    'layout_abstraction_lower': ('lib', 'pub mod abstraction {', False),
    'layout_implementation_upper': ('lib', 'pub mod Implementation {', False),
    'layout_implementation_lower': ('lib', 'mod implementation;', False),
    'layout_specifications_upper': ('lib', 'pub mod Specifications {', False),
    'layout_specifications_lower': ('lib', 'pub mod specifications {', False),
    'layout_nested': ('implementation', 'pub mod totals {', False),
    'layout_type_file': ('lib', 'mod Amount;', False),
    'layout_plural': ('lib', 'pub mod implementations {', True),
    'layout_singular': ('lib', 'pub mod specification {', True),
    'layout_all_caps': ('lib', 'pub mod SPECIFICATIONS {', True),
    'layout_private': ('lib', 'mod queries {', True),
    'layout_name_mismatch': ('lib', 'pub mod Price;', True),
    'layout_free_function': ('lib', 'pub mod Batch;', True),
}


def inventory():
    modules = {'lib', 'implementation', 'Amount', 'Price', 'Batch'}
    if {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {s + '.rt' for s in modules}:
        raise ValueError('Unregistered or missing layout sources')
    lines = {s: (SRC / (s + '.rt')).read_text(encoding='utf-8').splitlines() for s in modules}
    result = {}
    for key, (module, needle, warn) in CASES.items():
        line, = [i for i, s in enumerate(lines[module], 1) if s.startswith(needle)]
        link = f'layout/src/Example.Domain/{module}.rt#L{line}'
        result[key] = (('022',), 'предупреждение' if warn else 'допуск', link)
    if len({link for _, _, link in result.values()}) != len(result):
        raise ValueError('Duplicate layout client location')
    return result
