"""Identity probes and their original xUnit lines. No dependency on analyzer code."""

from pathlib import Path


HERE = Path(__file__).resolve().parent
SERVICE = HERE / 'BC-Journal'
SRC = SERVICE / 'src'
MASTER = 'ContextIdentityAnalyzerTests'
NAMING = 'CommandQueryControllerNamingAnalyzerTests'
ORIGINS = {
    (MASTER, 15): 'journal_context', (MASTER, 27): 'wrong_marker', (MASTER, 42): 'wrong_folder',
    (MASTER, 57): 'project_only', (MASTER, 69): 'non_marker',
    (NAMING, 9): 'command_controller', (NAMING, 19): 'query_controller', (NAMING, 29): 'internal',
    (NAMING, 39): 'context_controller', (NAMING, 51): 'privacy_controller',
    (NAMING, 62): 'non_controller', (NAMING, 76): 'no_attribute',
}
REJECT = {'wrong_marker', 'wrong_folder', 'context_controller', 'privacy_controller', 'no_marker', 'no_description'}
CASES = {
    'command_controller': ('410', 'Journal.Api/CommandController.rt', 'pub struct CommandController;'),
    'query_controller': ('410', 'Journal.Api/QueryController.rt', 'pub struct QueryController;'),
    'internal': ('410', None, 'pub struct InternalJournalController;'),
    'context_controller': ('410', None, 'pub struct JournalController;'),
    'privacy_controller': ('410', None, 'pub struct PrivacyController;'),
    'non_controller': ('410', None, 'struct SomeDomainService;'),
    'no_attribute': ('410', None, 'impl ControllerBase for SomeController {}'),
    'journal_context': ('619', 'Journal.Domain/IJournal.rt', 'pub trait IJournal: BoundedContext {}'),
    'wrong_marker': ('619', None, 'pub trait IPrivacy: Base {}'),
    'wrong_folder': ('619', None, 'pub trait IJournal: dtf_seedworks::BoundedContext {}'),
    'project_only': ('619', None, 'pub trait IJournal: BoundedContext {}'),
    'non_marker': ('619', None, 'pub trait IUnrelated {}'),
    'no_marker': ('002', None, 'pub struct Amount(pub i32);'),
    'no_description': ('003', None, 'pub trait IJournal: dtf_seedworks::BoundedContext {}'),
    'journal_description': ('003', 'Journal.Domain/Amount.rt', 'impl BoundedContext for Amount {'),
}


def inventory():
    clients = {}
    probes = set()
    for key, (gate, path, text) in CASES.items():
        if path:
            file = SRC / path
        else:
            [file] = (HERE / 'probes' / key).rglob('*.rt')
            probes.add(file)
        lines = file.read_text(encoding='utf-8').splitlines()
        [line] = [i for i, code in enumerate(lines, 1) if code == text]
        gates = (gate, '002') if key == 'journal_context' else (gate,)
        clients[key] = (gates, 'отказ' if key in REJECT else 'допуск',
                        f'identity/{file.relative_to(HERE).as_posix()}#L{line}')
    if probes != set((HERE / 'probes').rglob('*.rt')) or not set(ORIGINS.values()) <= set(clients):
        raise ValueError('Missing or unregistered identity probe')
    return clients
