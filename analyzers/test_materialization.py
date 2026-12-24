import unittest
from pathlib import Path

from .materialization import findings
from .syntax import Source, children, field, path, text


CLIENT = Path(__file__).resolve().parents[1] / 'parity/shape/src/materialization.rt'


def scan(code):
    return [(function, parameter) for _, function, parameter in findings(Source(code.encode()))]


def local(body):
    return scan('fn check(models: impl Iterator<Item=i32>) { let mut rows: Vec<_> = models.collect(); '
                + body + ' }')


class Materialization(unittest.TestCase):
    def test_nine_clients_three_diagnostics_at_parameter_names(self):
        source = Source(CLIENT.read_bytes())
        public = [path(field(f, 'name')) for f in children(source.tree.root_node)
                  if f.type == 'function_item' and text(f).startswith('pub fn ')]
        self.assertEqual(public, ['resolve_names', 'readonly_slice', 'caller_boundary', 'lazy_pass',
                                  'mutable_copy', 'return_snapshot', 'loop_after_collect', 'two_passes',
                                  'custom_collect'])
        found = list(findings(source))
        self.assertEqual([name for _, name, _ in found], ['resolve_names', 'loop_after_collect', 'two_passes'])
        for node, name, parameter in found:
            self.assertEqual((node.type, text(node), parameter), ('identifier', 'models', 'models'))
            self.assertEqual(field(node.parent, 'pattern'), node)
            self.assertEqual(path(field(node.parent.parent.parent, 'name')), name)

    # Parser-only edge cases below; only CLIENT is built with the Rattle compiler.
    def test_direct_reads_each_report_once_including_parenthesized_receiver(self):
        for body in ['rows.len();', '(rows).is_empty();', 'let x = rows[1];', 'rows.get(0);', 'for row in rows {}',
                     'for row in &rows {}', 'for row in rows.iter() {}',
                     'if rows.len() > 0 { rows[0]; for item in rows {} }']:
            with self.subTest(body=body):
                self.assertEqual(local(body), [('check', 'models')])

    def test_one_lazy_chain_is_not_multiple_passes(self):
        chain = 'rows.iter().filter(|n| **n > 0).copied().map(|n| n+1).count();'
        self.assertFalse(local(chain))
        self.assertFalse(local('rows.iter(); rows.iter();'))
        self.assertFalse(local('rows.iter().map(|x| *x); rows.iter().filter(|_| true);'))
        self.assertFalse(local('for row in rows.iter().filter(|x| **x > 0) {}'))
        self.assertEqual(local(chain + 'rows.iter().sum::<i32>();'), [('check', 'models')])

    def test_local_mutation_anywhere_suppresses_read_only_suggestion(self):
        for action in ['rows.push(1)', 'rows.pop()', 'rows[0] = 2', 'rows[0] += 3', 'rows.reverse()',
                       'rows.sort_by_key(|x| *x)', 'rows = vec![]', 'rows.clear()', 'rows.retain(|_| true)',
                       'let dest = &mut rows[0]', 'rows[0].push(1)', 'for row in &mut rows { *row += 1; }']:
            with self.subTest(action=action):
                self.assertFalse(local('rows.len(); ' + action + '; rows.is_empty();'))

    def test_standard_import_aliases_where_bounds_and_local_aliases(self):
        self.assertEqual(scan('''use std::{iter::Iterator as Values, vec::Vec as List};
            fn run<T>(models: T) where T: Values<Item=u8> {
                let stream = models; let v: List<_> = (stream).collect(); let other = &v; other[0];
            }
            fn read(x: impl Send + Values<Item=i32>) {
                let v = Values::collect::<List<_>>(x); v.len();
            }
            fn third<T: core::iter::IntoIterator<Item=i32>>(values: T) {
                let v = values.into_iter().collect::<std::vec::Vec<_>>(); v.len();
            }
            fn fourth(x: &mut dyn Iterator<Item=u8>){ let v: Vec<_> = x.collect(); v.len(); }
            type Rows<T> = List<T>;
            fn fifth(x: impl Values<Item=u8>) { let v: Rows<_> = x.collect::<_>(); v.len(); }
        '''), [('run', 'models'), ('read', 'x'), ('third', 'values'), ('fourth', 'x'), ('fifth', 'x')])

    def test_report_per_parameter_in_source_order_not_collect_order(self):
        self.assertEqual(scan('''impl Store {
            fn merge(&self, left: impl Iterator<Item=u8>, right: impl Iterator<Item=u8>) {
                let b: Vec<_> = right.collect(); let a: Vec<_> = left.collect();
                if b.len() > 0 { b[0]; } a.len(); a.is_empty();
            }}'''), [('merge', 'left'), ('merge', 'right')])

    def test_shadowed_identifiers_neither_trigger_nor_cancel_a_finding(self):
        for block in ['{ let rows = other; rows.len(); }', 'let f = |rows| rows.len();',
                      'let (rows, n) = pair; rows.len();', 'for rows in values { rows.len(); }',
                      'if let Some(rows) = other { rows.len(); }',
                      'if let Some(rows) = other && rows.len() > 0 {}',
                      'match other { Some(rows) => rows.len(), _ => 0 };',
                      'fn inner(rows: &[i32]) -> usize { rows.len() }']:
            with self.subTest(block=block):
                self.assertFalse(local(block))
        self.assertEqual(local('{ let mut rows = vec![]; rows.push(1); } rows.len();'), [('check', 'models')])
        self.assertEqual(local('let alias = &rows; let rows = other; alias.len();'), [('check', 'models')])
        self.assertFalse(scan('''fn read(models: impl Iterator<Item=i32>) {
            for models in other { let local: Vec<i32> = models.collect(); local.len(); }
        }'''))

    def test_custom_lookalikes_and_unspecified_targets_are_not_standard_collect(self):
        for prefix, param, value in [
            ('trait Iterator { }', 'impl Iterator', 'x.collect::<Vec<_>>()'),
            ('use other::Iterator;', 'impl Iterator', 'x.collect::<Vec<_>>()'),
            ('use other::Vec;', 'impl Iterator', 'x.collect::<Vec<_>>()'),
            ('struct Vec<T>(T);', 'impl Iterator', 'x.collect::<Vec<_>>()'),
            ('', 'impl IntoIterator', 'x.collect::<Vec<_>>()'),
            ('', 'impl Iterator', 'Custom::collect::<Vec<_>>(x)'),
            ('', 'impl Iterator', 'x.collect::<HashSet<_>>()'),
            ('', 'impl Iterator', 'x.collect()'),
            ('', 'Wrapper<dyn Iterator<Item=i32>>', 'x.collect::<Vec<_>>()'),
            ('', '&[i32]', 'x.into_iter().collect::<Vec<_>>()'),
            ('', 'impl Iterator', 'x.filter(|n| *n > 0).collect::<Vec<_>>()'),
        ]:
            with self.subTest(prefix=prefix, param=param, value=value):
                self.assertFalse(scan(f'{prefix} fn read(x: {param}) {{ let v = {value}; v.len(); }}'))

    def test_no_guessing_from_arguments_macros_comments_or_aliasing_calls(self):
        self.assertFalse(local('take(&rows); let y = f(rows); y.len();'))
        self.assertFalse(local('let s = "rows.len()"; /* rows[0] */ return rows;'))
        self.assertFalse(local('custom!(rows.len());'))
        self.assertFalse(local('let n = elsewhere[rows];'))


if __name__ == '__main__':
    unittest.main()
