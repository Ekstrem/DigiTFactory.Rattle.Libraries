"""QG-203/213 clients, each selected as one handler in the application suite."""

import re
from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'accepted': ('forward', 'map_error', 'map_result', 'read_candidate', 'map_outcome', 'query_filter',
                 'read_model', 'foreign_methods', 'response_builder', 'vo_input'),
    'logic': ('branch', 'branch_alias', 'match_input', 'named_alias', 'invoke_local', 'invoke_generic',
              'invoke_ufcs', 'invoke_predicate', 'flat', 'staged', 'finish', 'extend_checks', 'rule_set'),
    'assembly': ('empty_stream', 'factory', 'persisted', 'fork', 'change', 'qualified', 'chained',
                 'tuple_root', 'named_state', 'anemic', 'build_state', 'decide_here'),
}


def inventory():
    if {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {'lib.rt', *(m + '.rt' for m in CASES)}:
        raise ValueError('Missing or unregistered handler logic source')
    root = (SRC / 'lib.rt').read_text(encoding='utf-8').splitlines()
    result = {}
    for module, cases in CASES.items():
        lines = (SRC / (module + '.rt')).read_text(encoding='utf-8').splitlines()
        rows = [(m[1], i) for i, line in enumerate(lines, 1) if (m := re.match(r'^pub fn (\w+)[(<]', line))]
        if [name for name, _ in rows] != list(cases) or root.count(f'pub mod {module};') != 1:
            raise ValueError(f'Unregistered or missing handlers in {module}')
        for name, line in rows:
            gates = ('203', '213') if module == 'accepted' or name == 'decide_here' else (
                '203' if module == 'logic' else '213',)
            key = 'logic_' + name
            if key in result:
                raise ValueError(f'Duplicate handler client {name}')
            result[key] = (gates, 'допуск' if module == 'accepted' else 'отказ', f'handler_logic/{module}.rt#L{line}')
    return result
