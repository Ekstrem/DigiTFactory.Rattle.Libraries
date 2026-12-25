"""Synthetic: python -m unittest -v analyzers.test_dependencies
Journal dump: python -m analyzers.test_dependencies parity/identity/BC-Journal query.jsonl
"""

import argparse
import json
import subprocess
import sys
import unittest
from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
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
# Independent snapshot of Journal's three checked layers, not a general requirement
# for all services to use every permitted dependency.
EXPECTED = {DOMAIN: {CORE, STD, SEED}, SERVICES: {CORE, STD, SEED, BUS, DOMAIN, CONTRACTS},
            CONTRACTS: {CORE, STD, SEED}}
FORBIDDEN = {DOMAIN: (BUS,), SERVICES: (APPLICATION, STORAGE, API),
             CONTRACTS: (API, APPLICATION, STORAGE, SERVICES, DOMAIN, BUS)}


def _lines(rows):
    return (json.dumps(row) + '\n' for row in rows)


def _rule(rows, label):
    return next(row['rule'] for row in rows if row['rule']['name'].lstrip('@') == label)


def _attr(rows, label, name='deps'):
    return next(a for a in _rule(rows, label)['attribute'] if a['name'] == name)


def _expected_error(label, dependency):
    layer = label.partition(':')[0].rsplit('.', 1)[1]
    code, document = {'Domain': ('QG001', '01-domain'), 'DomainServices': ('QG107', '02-domainservices'),
                      'InternalContracts': ('QG502', '06-internalcontracts')}[layer]
    allowed = ('local Domain/InternalContracts, Rattle core/std, SeedWorks and EventBus'
               if layer == 'DomainServices' else 'Rattle core/std and SeedWorks')
    message = f'{layer} cannot depend on {dependency}: only {allowed} are allowed'
    base = 'https://github.com/Ekstrem/DigiTFactory.Libraries/blob/'
    path = f'/Docs/qg/{document}.md#qg-{code[2:]}'
    url = base + 'master' + path
    return {'id': code, 'severity': 'error', 'target': label, 'dependency': dependency,
            'path': 'src/Journal.' + layer, 'message': message, 'formatted': message + ' | QG: ' + url,
            'help_uri': url, 'help': base + '86813b39ba50c00189b926cfbf6f0d57c764bc05' + path}


def _journal_cli(root, rows, *args):
    # Exercise the installed interpreter and real CLI, not an exception or a
    # mocked reader. Only the temporary copy changes, never the CI query.
    with TemporaryDirectory() as directory:
        query = Path(directory) / 'mutated.jsonl'
        query.write_text(''.join(_lines(rows)), encoding='utf-8')
        return subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'analyzers.dependencies',
                               str(root), str(query), *args], capture_output=True, encoding='utf-8')


def check_journal(root, lines):
    """Verify the fresh query before exercising the CLI on one mutation at a time."""
    lines = list(lines)
    report = dependencies.analyze(root, lines)
    actual = {name: {dep.replace('@@rattle+//', '@rattle//') for dep in deps}
              for name, deps in report['targets'].items()}
    if report['diagnostics'] or actual != EXPECTED:
        raise ValueError(f'Unexpected Journal product targets or dependencies: {report["targets"]}')
    original = [json.loads(line) for line in lines]
    for label, forbidden in FORBIDDEN.items():
        for dep in forbidden:
            rows = deepcopy(original)
            _attr(rows, label)['stringListValue'].append(dep)
            error = _expected_error(label, dep)
            result = _journal_cli(root, rows, '--json')
            if result.returncode != 1 or result.stderr or json.loads(result.stdout)['diagnostics'] != [error]:
                raise ValueError(f'Expected exactly {error} for the mutated query, got {result}')
            if label == CONTRACTS:
                result = _journal_cli(root, rows)
                expected = f'{label}: error QG502: {error["formatted"]}\n'
                if (result.returncode, result.stdout, result.stderr) != (1, expected, ''):
                    raise ValueError(f'Expected {expected!r}, got {result}')

    for product, owner in ((DOMAIN, SERVICES), (CONTRACTS, CONTRACTS)):
        missing = _rule(original, product)
        no_target = [row for row in original if row['rule'] is not missing]
        no_deps = deepcopy(original)
        _rule(no_deps, owner)['attribute'].remove(_attr(no_deps, owner))
        for rows, reason in ((no_target, 'Incomplete Rattle crate pair'), (no_deps, 'LABEL_LIST attribute: deps')):
            result = _journal_cli(root, rows, '--json')
            if result.returncode != 2 or result.stdout or reason not in result.stderr:
                raise ValueError(f'Expected input error: {reason}, got {result}')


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
    rows.extend(_crate(CONTRACTS, EXPECTED[CONTRACTS], 'Record.rt'))
    rows.extend(_crate(APPLICATION, [CORE, STD, SEED, BUS, DOMAIN, CONTRACTS], 'handlers.rt'))
    rows.extend(_crate(STORAGE, [CORE, STD, SEED, DOMAIN, CONTRACTS], 'projection.rt'))
    for label in (API, TESTS, INTEGRATION):
        rows.extend(_crate(label, [CORE, STD, BUS]))
    for suffix, kind in (('_files', 'filegroup'), ('.dev', '_dev'), ('.tests.dev', '_dev')):
        rows.append({'type': 'RULE', 'rule': {'name': DOMAIN + suffix, 'ruleClass': kind}})
    rows.extend(_crate(TESTS + '_harness', [CORE, STD, TESTS + '.tests'], '@rattle//bazel/harness:plain.rt', '_binary'))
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

    def test_exact_canonical_repositories(self):
        canonical = ''.join(_lines(self.rows)).replace('"//', '"@@//').replace('@rattle//', '@@rattle+//')
        check_journal(ROOT, StringIO(canonical))  # Smoke-test the CI controls on a synthetic fixture.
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
            _attr(self.rows, CONTRACTS)['stringListValue'] = [repo + SEED]
            self.assertEqual(self.scan()['diagnostics'], [])

    def test_forbidden_edges_each_once_even_for_flattened_selects(self):
        _attr(self.rows, DOMAIN)['stringListValue'] += [BUS, BUS, SERVICES, CONTRACTS, TESTS]
        _attr(self.rows, SERVICES)['stringListValue'] += [API, APPLICATION, STORAGE, INTEGRATION, DOMAIN + '.tests',
                                                         DOMAIN + '_files', '//other/src/Journal.Domain:journal_domain']
        _attr(self.rows, CONTRACTS)['stringListValue'] += [API, '@@' + API, STORAGE, STORAGE, SERVICES]
        rows = self.scan()['diagnostics']
        expected = [(DOMAIN, 'QG001', dep) for dep in (BUS, SERVICES, CONTRACTS, TESTS)]
        expected += [(SERVICES, 'QG107', dep) for dep in (API, APPLICATION, STORAGE, INTEGRATION, DOMAIN + '.tests',
                                                          DOMAIN + '_files', '//other/src/Journal.Domain:journal_domain')]
        expected += [(CONTRACTS, 'QG502', dep) for dep in (API, STORAGE, SERVICES)]
        self.assertEqual([(e['target'], e['id'], e['dependency']) for e in rows], sorted(expected))
        for item in rows:
            self.assertEqual(item['severity'], 'error')
            self.assertIn(item['dependency'], item['message'])
            self.assertIn('/master/Docs/qg/', item['help_uri'])
            self.assertNotEqual(item['help_uri'], item['help'])
            self.assertEqual(item['formatted'], item['message'] + ' | QG: ' + item['help_uri'])

    def test_contracts_cli_rejects_every_non_minimal_edge_with_exact_help(self):
        for dep in (API, APPLICATION, STORAGE, SERVICES, DOMAIN, BUS, TESTS, INTEGRATION, DOMAIN + '_files',
                    SERVICES + '.tests', '@other' + SEED, '@@rattle+shadow//library/core:core',
                    '@rattle//library/std:net', '//seedworks:dtf_seedworks.tests', '//testing:dtf_testing'):
            with self.subTest(dep=dep):
                _attr(self.rows, CONTRACTS)['stringListValue'] = [CORE, STD, SEED, dep]
                text = ''.join(_lines(self.rows))
                status, out, err = _cli(text, '--json')
                self.assertEqual((status, err), (1, ''))
                issue = _expected_error(CONTRACTS, dep)
                self.assertEqual(json.loads(out)['diagnostics'], [issue])
                self.assertEqual(_cli(text), (1, f'{CONTRACTS}: error QG502: {issue["formatted"]}\n', ''))

    def test_contracts_checks_all_products_not_reverse_edges_or_test_deps(self):
        extra, binary, shim = CONTRACTS + '.extra.tests', CONTRACTS + '_main', CONTRACTS + '_shims'
        self.rows.extend(_crate(extra, [STORAGE]))
        self.rows.extend(_crate(binary, [APPLICATION], 'main.rt', '_binary'))
        _attr(self.rows, CONTRACTS + '.tests')['stringListValue'].extend([BUS, API, SERVICES])
        self.rows.append({'type': 'RULE', 'rule': {'name': shim, 'ruleClass': 'rust_library_group'}})
        _rule(self.rows, CONTRACTS)['attribute'].append({'name': 'shims', 'type': 'LABEL', 'stringValue': shim})
        report = self.scan()
        self.assertEqual(set(report['targets']), {*EXPECTED, extra, binary})
        self.assertEqual(report['diagnostics'], [_expected_error(CONTRACTS, shim), _expected_error(extra, STORAGE),
                                                 _expected_error(binary, APPLICATION)])

    def test_contracts_query_damage_precedes_violations(self):
        _attr(self.rows, CONTRACTS)['stringListValue'].append(STORAGE)
        for attr, reason in (({'string_list_value': [API]}, 'Invalid shims.stringValue'),
                             ({'selectorList': {}}, 'flattened LABEL'),
                             ({'explicitlySpecified': True}, 'absolute Bazel label'),
                             ({'stringValue': CONTRACTS + '_absent'}, 'Missing local target')):
            with self.subTest(attr=attr):
                rows = deepcopy(self.rows)
                _rule(rows, CONTRACTS)['attribute'].append({'name': 'shims', 'type': 'LABEL', **attr})
                status, out, err = _cli(''.join(_lines(rows)), '--json')
                self.assertEqual((status, out), (2, ''))
                self.assertIn(reason, err)
        _attr(self.rows, CONTRACTS + '.tests', 'root')['stringValue'] = CONTRACTS.partition(':')[0] + ':other.rt'
        with self.assertRaisesRegex(ValueError, 'Mismatched Rattle crate roots'):
            self.scan()

    def test_harness_root_cannot_hide_a_second_contracts_binary(self):
        for deps in ([CONTRACTS + '.tests', STORAGE], [STORAGE], [CONTRACTS + '_absent.tests']):
            with self.subTest(deps=deps), self.assertRaisesRegex(ValueError, 'Invalid Rattle test harness'):
                rows = _crate(CONTRACTS + '_harness', [CORE, STD, *deps], '@rattle//bazel/harness:plain.rt', '_binary')
                dependencies.analyze(ROOT, _lines(self.rows + rows))

    def test_journal_requires_exact_contracts_inventory_not_just_a_clean_scan(self):
        for change in ('missing SeedWorks', 'extra allowed crate'):
            with self.subTest(change=change):
                rows = deepcopy(self.rows)
                if change == 'missing SeedWorks':
                    _attr(rows, CONTRACTS)['stringListValue'].remove(SEED)
                else:
                    rows.extend(_crate(CONTRACTS + '_other', [CORE]))
                self.assertEqual(dependencies.analyze(ROOT, _lines(rows))['diagnostics'], [])
                with self.assertRaisesRegex(ValueError, 'Unexpected Journal'):
                    check_journal(ROOT, _lines(rows))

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
        self.assertEqual(_cli(valid), (0, f'{ROOT}: QG001/QG107/QG502 passed (3 product targets)\n', ''))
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
    print('Journal query: verified 3 exact dependency sets; CLI rejected 10 forbidden edges '
          '(6 QG502), 2 missing targets and 2 missing deps attributes')
    return 0


if __name__ == '__main__':
    sys.exit(main())
