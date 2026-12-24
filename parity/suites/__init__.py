"""Independent QG-706/707 project layout and syntax expectations, keyed by xUnit source line."""

from pathlib import Path


HERE = Path(__file__).resolve().parent
API = 'ApiSuitePresenceAnalyzerTests'
SCOPE = 'ServiceLocalScopeTests'
ORIGINS = {
    (API, 17): 'unqualified', (API, 29): 'qualified', (API, 41): 'identifier', (API, 54): 'no_factory',
    (SCOPE, 11): 'client_pair', (SCOPE, 12): 'consumer_e2e', (SCOPE, 13): 'analytics_pair',
    (SCOPE, 14): 'partners_pair', (SCOPE, 15): 'somatic_pair', (SCOPE, 16): 'gateway_pair',
    (SCOPE, 17): 'api_consumer', (SCOPE, 29): 'empty_owner',
}
CONSUMERS = {
    'client_pair': 'BC-Client/src/Client.ApiTests/ContractClientJournal.IntegrationTests',
    'consumer_e2e': 'BC-Client/src/Client.ApiTests/E2E.IntegrationTests',
    'analytics_pair': 'BC-Analytics/src/AnalyticsPrivacy.IntegrationTests',
    'partners_pair': 'BC-Catalog/src/Catalog.ApiTests/PartnersCatalog.IntegrationTests',
    'somatic_pair': 'BC-DailyMetrics/src/DailyMetrics.ApiTests/SomaticDaily.IntegrationTests',
    'gateway_pair': 'BC-Portability/src/Portability.ApiTests/PortabilityGateway.IntegrationTests',
    'api_consumer': 'BC-Client/src/Client.ApiTests',
}
PROBE = 'BC-Probe/src/Probe.IntegrationTests'
JOURNAL = 'BC-Journal/src/Journal.IntegrationTests'
FACTORIES = {
    'unqualified': 'pub type ApiSuite = WebApplicationFactory<Program>;',
    'qualified': 'pub type ApiSuite = dtf_testing::WebApplicationFactory<Program>;',
    'identifier': '    let _suite = WebApplicationFactory::new(Program);',
}
MISSING = {
    'no_factory': '    pub fn happy_path(&self) {}',
    'no_rebuild': '    Check::Redelivery.verify_by(',
    'no_redelivery': '    ProjectionCheck::Rebuild.verify(',
}


def projects():
    for key in (*FACTORIES, *MISSING, *CONSUMERS, 'empty_owner'):
        yield key, HERE / key / CONSUMERS.get(key, JOURNAL if key == 'empty_owner' else PROBE)
    yield 'journal_suites', HERE.parent / 'identity' / JOURNAL


def inventory():
    clients, files = {}, set()
    for key, project in projects():
        path = project / 'lib.rt'
        if key == 'journal_suites':
            path = project / 'tests.rt'
            prefix = 'fn http_record_and_find_enforce_grants_and_preserve_read_only_state('
        else:
            files.add(path)
            prefix = FACTORIES.get(key) or MISSING.get(key) or 'pub struct ContractOrE2ETests;'
        lines = path.read_text(encoding='utf-8').splitlines()
        [line] = [i for i, code in enumerate(lines, 1) if code.startswith(prefix)]
        gates = ('706', '707')
        if key in FACTORIES or key == 'no_factory':
            gates = ('706',)  # Original tests only run the API analyzer, not QG-707.
        elif key in MISSING:
            gates = ('707',)
        kind = 'отказ' if key in MISSING or key == 'empty_owner' else 'допуск'
        if key in CONSUMERS:
            kind = 'вне области'
        clients[key] = (gates, kind, f'{path.relative_to(HERE.parent).as_posix()}#L{line}')
    if files != set(HERE.rglob('*.rt')) or len(set(ORIGINS.values())) != 12:
        raise ValueError('Missing or unregistered testing probe')
    return clients
