"""QG-311: compiled consumers of the SeedWorks and serialization APIs."""

import re
from pathlib import Path


SRC = Path(__file__).parent / 'src'
CASES = {
    'clean/inputs.rt': ('допуск', 'envelope event model transport dto metadata shadow foreign codec'),
    'violations.rt': ('отказ', 'values delta snapshot renamed manual field iterator insert function_alias member payload'),
}


def inventory():
    if set(SRC.rglob('*.rt')) != {SRC / name for name in CASES}:
        raise ValueError('Missing or unregistered VO serialization module')
    build = (SRC.parent / 'BUILD.bazel').read_text(encoding='utf-8')
    result = {}
    for rel, (outcome, names) in CASES.items():
        lines = (SRC / rel).read_text(encoding='utf-8').splitlines()
        rows = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'^\s*pub fn (vo_\w+)[<(]', line))]
        if ([name for name, _ in rows] != ['vo_' + key for key in names.split()]
                or build.count(f'root = "src/{rel}"') != 1):
            raise ValueError(f'Unregistered or missing VO serialization cases: {rel}')
        for name, line in rows:
            if name in result:
                raise ValueError('Duplicate VO serialization case: ' + name)
            result[name] = (('311',), outcome, f'vo_serialization/src/{rel}#L{line}')
    return result
