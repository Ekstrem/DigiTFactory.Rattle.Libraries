"""One direct application-function check per compiled control, never executed."""

from pathlib import Path
import re


SRC = Path(__file__).parent / 'lib.rt'
CASES = {
    ('204', 'допуск'): ('by_id', 'by_page', 'total', 'bounded', 'trait_path', 'qualified', 'aliased',
                        'result_binding', 'minimum', 'rows_with_total', 'crate_alias', 'selected', 'matching',
                        'search_page', 'queryable_get', 'qualified_match'),
    ('204', 'отказ'): ('only_history', 'injected_history', 'injected_writer', 'injected_projection',
                       'injected_model', 'combined', 'wrong_receiver', 'fresh_token', 'shadow_token',
                       'nested', 'deferred', 'discarded', 'bypass', 'legacy_model', 'select_token', 'count_discarded',
                       'queryable_writer', 'basic_extension', 'wrong_filtered', 'crud_count', 'injected_crud'),
    ('212', 'допуск'): ('command_history', 'command_with_writer', 'command_unrelated', 'command_named_only',
                        'command_filter', 'command_crud_write'),
    ('212', 'отказ'): ('command_read', 'command_opaque', 'command_generic', 'command_wrapped', 'command_alias',
                       'command_old', 'command_search', 'command_boxed', 'command_indirect', 'command_crud_query'),
}


def inventory():
    if set(SRC.parent.rglob('*.rt')) != {SRC}:
        raise ValueError('Missing or unregistered query port module')
    actual = [(m[1], i) for i, line in enumerate(SRC.read_text(encoding='utf-8').splitlines(), 1)
              if (m := re.match(r'^pub fn (\w+)[<(]', line))]
    expected = [(name, number, policy) for (number, policy), names in CASES.items() for name in names]
    if len(set(name for name, _ in actual)) != len(actual) or [item[0] for item in expected] != [name for name, _ in actual]:
        raise ValueError('Missing, duplicate or unregistered query port entry')
    return {'query_port_' + name: ((number,), policy, f'query_ports/lib.rt#L{line}')
            for (name, number, policy), (_, line) in zip(expected, actual, strict=True)}
