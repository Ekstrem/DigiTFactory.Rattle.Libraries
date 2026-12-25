"""Synthetic: python -m unittest -v analyzers.test_dependencies
Journal dump: python -m analyzers.test_dependencies parity/identity/BC-Journal query.jsonl
"""

import argparse
import json
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from . import dependencies


ROOT = Path(__file__).resolve().parents[1] / 'parity/identity/BC-Journal'
PREFIX = '//parity/identity/BC-Journal/src/Journal.'
DOMAIN = PREFIX + 'Domain:journal_domain'
SERVICES = PREFIX + 'DomainServices:journal_services'
CONTRACTS = PREFIX + 'InternalContracts:journal_contracts'
API = PREFIX + 'Api:journal_api'
APPLICATION = PREFIX + 'Application:journal_application'
STORAGE = PREFIX + 'Storage:journal_storage'
TESTS = PREFIX + 'Domain.Tests:dtf_journal_domain_tests'
INTEGRATION = PREFIX + 'IntegrationTests:dtf_journal_integration_tests'
CORE, STD = '@rattle//library/core:core', '@rattle//library/std:std'
SEED, BUS = '//seedworks:dtf_seedworks', '//eventbus:dtf_eventbus'
# Independent snapshot of Journal's two product layers, not a general requirement
# for all services to use every permitted dependency.
EXPECTED = {DOMAIN: {CORE, STD, SEED}, SERVICES: {CORE, STD, SEED, BUS, DOMAIN, CONTRACTS}}


def _lines(rows):
    return (json.dumps(row) + '\n' for row in rows)


def _rule(rows, label):
    return next(row['rule'] for row in rows if row['rule']['name'].lstrip('@') == label)


def _attr(rows, label, name='deps'):
    return next(a for a in _rule(rows, label)['attribute'] if a['name'] == name)


def check_journal(root, lines):
    """Use the original query first; all negative controls change only in-memory copies."""
    lines = list(lines)
    report = dependencies.analyze(root, lines)
    actual = {name: {dep.replace('@@rattle+//', '@rattle//') for dep in deps}
              for name, deps in report['targets'].items()}
    if report['diagnostics'] or actual != EXPECTED:
        raise ValueError(f'Unexpected Journal product targets or dependencies: {report["targets"]}')
    original = [json.loads(line) for line in lines]
    for label, forbidden, code in ((DOMAIN, BUS, 'QG001'), (SERVICES, APPLICATION, 'QG107'),
                                    (SERVICES, STORAGE, 'QG107'), (SERVICES, API, 'QG107')):
        rows = deepcopy(original)
        deps = _attr(rows, label)['stringListValue']
        index = next(i for i, dep in enumerate(deps) if dep.lstrip('@') == SEED)
        deps[index] = forbidden
        errors = dependencies.analyze(root, _lines(rows))['diagnostics']
        if [(e['id'], e['target'], e['dependency']) for e in errors] != [(code, label, forbidden)]:
            raise ValueError(f'Expected exactly {code} for {label} -> {forbidden}, got {errors}')

    missing = _rule(original, DOMAIN)
    no_target = [row for row in original if row['rule'] is not missing]
    no_deps = deepcopy(original)
    _rule(no_deps, SERVICES)['attribute'].remove(_attr(no_deps, SERVICES))
    for rows, reason in ((no_target, 'Incomplete Rattle crate pair'), (no_deps, 'LABEL_LIST attribute: deps')):
        try:
            dependencies.analyze(root, _lines(rows))
        except ValueError as exc:
            if reason not in str(exc):
                raise
        else:
            raise ValueError(f'Expected input error: {reason}')


def _crate(label, deps, source='lib.rt', kind='_library'):
    """Synthetic slice of Bazel 9 JSON, including the private NAME.tests rule."""
    package = label.partition(':')[0]
    root = source if '//' in source else package + ':' + source
    rows = []
    for tests in (False, True):
        name = label + '.tests' if tests else label
        attrs = [
            {'name': 'root', 'type': 'LABEL', 'stringValue': root},
            {'name': 'testonly', 'type': 'BOOLEAN', 'booleanValue': True},
            {'name': 'keeps_tests', 'type': 'BOOLEAN', 'booleanValue': tests},
            {'name': 'deps', 'type': 'LABEL_LIST', 'explicitlySpecified': True, 'nodep': False,
             'stringListValue': sorted(deps) + (['//testing:dtf_testing'] if tests else [])},
        ]
        if not tests:
            attrs.append({'name': 'with_tests', 'type': 'LABEL', 'stringValue': label + '.tests'})
        rows.append({'type': 'RULE', 'rule': {'name': name, 'ruleClass': '_library' if tests else kind,
                                              'attribute': attrs, 'ruleInput': [root, API, '@rattle//bazel:rattle']}})
    return rows


def _synthetic():
    rows = _crate(DOMAIN, EXPECTED[DOMAIN], 'IJournal.rt') + _crate(SERVICES, EXPECTED[SERVICES], 'JournalProvider.rt')
    for label in (CONTRACTS, API, APPLICATION, STORAGE, TESTS, INTEGRATION):
        rows.extend(_crate(label, [CORE, STD, BUS]))
    for suffix, kind in (('_files', 'filegroup'), ('.dev', '_dev'), ('.tests.dev', '_dev')):
        rows.append({'type': 'RULE', 'rule': {'name': DOMAIN + suffix, 'ruleClass': kind}})
    rows.extend(_crate(TESTS + '_harness', [TESTS + '.tests'], '@rattle//bazel/harness:plain.rt', '_binary'))
    return rows


def _cli(text, *args):
    stdout, stderr = StringIO(), StringIO()
    with patch.object(Path, 'open', return_value=StringIO(text)) as opened, \
            redirect_stdout(stdout), redirect_stderr(stderr):
        status = dependencies.main([str(ROOT), 'query.jsonl', *args])
    opened.assert_called_once_with(encoding='utf-8')  # No reads of BUILD or source contents.
    return status, stdout.getvalue(), stderr.getvalue()


class SyntheticDependencies(unittest.TestCase):
    def setUp(self):
        self.rows = _synthetic()

    def scan(self):
        return dependencies.analyze(ROOT, _lines(self.rows))

    def test_journal_inventory_ignores_test_deps_tools_helpers_and_test_projects(self):
        self.rows.reverse()
        report = self.scan()
        self.assertEqual(report['diagnostics'], [])
        self.assertEqual(report['targets'], {name: sorted(deps) for name, deps in EXPECTED.items()})
        self.assertEqual(len(report['projects']), 8)
        check_journal(ROOT, _lines(self.rows))  # Smoke-test the separate CI controls on a synthetic fixture.

    def test_exact_canonical_repositories(self):
        canonical = ''.join(_lines(self.rows)).replace('"//', '"@@//').replace('@rattle//', '@@rattle+//')
        check_journal(ROOT, StringIO(canonical))
        for bad in ('@@rattle+other//library/core:core', '@other//library/std:std',
                    '@@evil+//seedworks:dtf_seedworks', '@rattle//library/std:net',
                    '//other/seedworks:dtf_seedworks', '//seedworks:dtf_seedworks.tests'):
            with self.subTest(bad=bad):
                _attr(self.rows, DOMAIN)['stringListValue'] = [bad]
                self.assertEqual([e['dependency'] for e in self.scan()['diagnostics']], [bad])

    def test_platform_module_consumers(self):
        for repo in ('@digitfactory', '@@digitfactory+'):
            _attr(self.rows, DOMAIN)['stringListValue'] = [repo + SEED]
            _attr(self.rows, SERVICES)['stringListValue'] = [repo + BUS, repo + SEED]
            self.assertEqual(self.scan()['diagnostics'], [])

    def test_forbidden_edges_each_once_even_for_flattened_selects(self):
        _attr(self.rows, DOMAIN)['stringListValue'] += [BUS, BUS, SERVICES, CONTRACTS, TESTS]
        _attr(self.rows, SERVICES)['stringListValue'] += [API, APPLICATION, STORAGE, INTEGRATION, DOMAIN + '.tests',
                                                         DOMAIN + '_files', '//other/src/Journal.Domain:journal_domain']
        rows = self.scan()['diagnostics']
        expected = [(DOMAIN, 'QG001', dep) for dep in (BUS, SERVICES, CONTRACTS, TESTS)]
        expected += [(SERVICES, 'QG107', dep) for dep in (API, APPLICATION, STORAGE, INTEGRATION, DOMAIN + '.tests',
                                                          DOMAIN + '_files', '//other/src/Journal.Domain:journal_domain')]
        self.assertEqual([(e['target'], e['id'], e['dependency']) for e in rows], sorted(expected))
        for item in rows:
            self.assertEqual(item['severity'], 'error')
            self.assertIn(item['dependency'], item['message'])
            self.assertIn('/master/Docs/qg/', item['help_uri'])
            self.assertNotEqual(item['help_uri'], item['help'])
            self.assertEqual(item['formatted'], item['message'] + ' | QG: ' + item['help_uri'])

    def test_extra_product_even_if_named_like_a_test(self):
        self.rows.extend(_crate(DOMAIN + '.extra.tests', [STORAGE]))
        errors = self.scan()['diagnostics']
        self.assertEqual([(e['target'], e['id']) for e in errors], [(DOMAIN + '.extra.tests', 'QG001')])

    def test_shims_and_product_binary(self):
        label = SERVICES + '_main'
        self.rows.extend(_crate(label, [API], kind='_binary'))
        shim = DOMAIN + '_shims'
        self.rows.append({'type': 'RULE', 'rule': {'name': shim, 'ruleClass': 'rust_library_group'}})
        _rule(self.rows, DOMAIN)['attribute'].append({'name': 'shims', 'type': 'LABEL', 'stringValue': shim})
        self.assertEqual([e['dependency'] for e in self.scan()['diagnostics']], [shim, API])

    def test_empty_list_is_not_a_missing_attribute_or_a_complete_journal_dump(self):
        del _attr(self.rows, DOMAIN)['stringListValue']
        self.assertEqual(self.scan()['targets'][DOMAIN], [])
        with self.assertRaisesRegex(ValueError, 'Unexpected Journal'):
            check_journal(ROOT, _lines(self.rows))

    def test_incomplete_or_duplicate_reports(self):
        for layer in (DOMAIN, SERVICES, CONTRACTS, API, APPLICATION, STORAGE, TESTS, INTEGRATION):
            with self.subTest(layer=layer), self.assertRaisesRegex(ValueError, 'Missing Rattle crates'):
                package = layer.partition(':')[0]
                dependencies.analyze(ROOT, _lines(r for r in self.rows if not r['rule']['name'].startswith(package + ':')))
        for rows in ([], self.rows[1:], self.rows[:1] + self.rows[2:], self.rows + self.rows[:1]):
            with self.assertRaises(ValueError):
                dependencies.analyze(ROOT, _lines(rows))

    def test_local_reference_requires_the_actual_target_not_just_its_package(self):
        _attr(self.rows, SERVICES)['stringListValue'].append(DOMAIN + '_omitted')
        with self.assertRaisesRegex(ValueError, 'Missing local target'):
            self.scan()

    def test_mismatched_paths_and_links_between_crates(self):
        for source, replacement in ((PREFIX, '//BC-Journal/src/Journal.'), (PREFIX, '@other' + PREFIX),
                                    ('Journal.Domain:', 'Journal.Domain/sub:'), ('Journal.Domain:', 'Journal.domain:')):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(ValueError, 'Unexpected package'):
                dependencies.analyze(ROOT, StringIO(''.join(_lines(self.rows)).replace(source, replacement)))
        for attr, replacement in (('root', APPLICATION), ('with_tests', DOMAIN + '.dev')):
            rows = deepcopy(self.rows)
            _attr(rows, DOMAIN, attr)['stringValue'] = replacement
            with self.assertRaises(ValueError):
                dependencies.analyze(ROOT, _lines(rows))

    def test_incomplete_attributes_and_malformed_labels_are_input_errors(self):
        for bad in (None, {}, {'name': 'deps', 'type': 'SELECTOR_LIST', 'selectorList': {}},
                    {'name': 'deps', 'type': 'LABEL_LIST', 'string_list_value': [API]},
                    *({'name': 'deps', 'type': 'LABEL_LIST', 'stringListValue': value}
                      for value in (SEED, None, [None], [1], [':target'], ['//a/../b:c'], ['//p:a\n']))):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                rows = deepcopy(self.rows)
                attrs = _rule(rows, DOMAIN)['attribute']
                attrs[attrs.index(_attr(rows, DOMAIN))] = bad
                dependencies.analyze(ROOT, _lines(rows))
        _rule(self.rows, DOMAIN)['attribute'].append(_attr(self.rows, DOMAIN))
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            self.scan()

    def test_cli_status_and_format(self):
        valid = ''.join(_lines(self.rows))
        self.assertEqual(_cli(valid)[0], 0)
        _attr(self.rows, DOMAIN)['stringListValue'].append(BUS)
        bad = ''.join(_lines(self.rows))
        status, stdout, stderr = _cli(bad, '--json')
        self.assertEqual((status, stderr), (1, ''))
        item, = json.loads(stdout)['diagnostics']
        self.assertEqual((item['id'], item['path']), ('QG001', 'src/Journal.Domain'))
        self.assertEqual(_cli(bad), (1, f'{DOMAIN}: error QG001: {item["formatted"]}\n', ''))
        for record in ('[]', '{', 'null', 'not json', '{"type":"RULE","type":"RULE"}', '{"rule":{}}'):
            status, stdout, stderr = _cli(bad + record, '--json')
            self.assertEqual((status, stdout), (2, ''))
            self.assertIn('Query line', stderr)
            self.assertNotIn('Traceback', stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path, metavar='ROOT')
    parser.add_argument('query', type=Path, metavar='QUERY.jsonl')
    args = parser.parse_args(argv)
    try:
        with args.query.open(encoding='utf-8') as lines:
            check_journal(args.root, lines)
    except (OSError, ValueError) as exc:
        print(f'Journal query controls failed: {exc}', file=sys.stderr)
        return 1
    print('Journal query: verified both exact dependency sets; rejected 4 forbidden edges, missing target and missing deps')
    return 0


if __name__ == '__main__':
    sys.exit(main())
