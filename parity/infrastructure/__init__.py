"""Compile-only service clients: consuming ports versus replacing platform infrastructure."""

from pathlib import Path


SRC = Path(__file__).parent
CASES = {
    'lib': {
        'reexport': 'pub use dtf_seedworks::ReadRepository as IReadRepository;',
        'type_alias': 'pub type EventWriter<',
        'dto': 'pub struct IRepositoryDto ',
        'variants': 'pub enum Destination ',
        'bound': 'pub trait Projection<',
        'injected_bus': 'pub struct Ports<',
        'injected_model': 'pub fn inject<',
        'load': 'pub fn lookup<',
        'foreign_alias': 'impl EventBusProducer for Receiver ',
        'local_module': 'impl dtf_seedworks::EventWriter for Audit ',
    },
    'names': {
        'repository': 'pub trait IRepository<',
        'read_repository': 'pub struct IReadRepository;',
        'query_repository': 'pub trait IQueryRepository ',
        'command_repository': 'pub trait ICommandRepository ',
        'event_bus': 'pub struct IEventBus<',
        'anemic_repository': 'pub trait IAnemicModelRepository ',
        'db_context': 'pub struct ICommandDbContext;',
        'adapter': 'pub trait IBusAdapter ',
        'notifier': 'pub trait INotifier ',
        'read_store': 'pub trait IReadModelStore ',
        'model_port': 'pub trait ModelRepository ',
        'read_port': 'pub struct ReadRepository;',
        'store_port': 'pub enum ReadModelStore ',
        'writer_port': 'pub trait EventWriter ',
        'bus_port': 'pub struct EventBusProducer;',
    },
    'replacements': {
        'impl_model': 'impl<V> dtf_seedworks::ModelRepository<',
        'impl_read': 'impl Read<',
        'impl_store': 'impl ReadModelStore<',
        'impl_writer': 'impl<V> platform::EventWriter<',
        'impl_bus': 'impl<V> EventBusProducer<',
    },
}


def inventory():
    if {f'{m}.rt' for m in CASES} != {p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')}:
        raise ValueError('Unregistered or missing infrastructure clients')
    modules = {m: (SRC / f'{m}.rt').read_text(encoding='utf-8').splitlines() for m in CASES}
    result = {}
    for module, clients in CASES.items():
        if module != 'lib' and f'pub mod {module};' not in modules['lib']:
            raise ValueError(f'Missing infrastructure client module: {module}')
        for key, prefix in clients.items():
            line, = [i for i, row in enumerate(modules[module], 1) if row.lstrip().startswith(prefix)]
            result['infra_' + key] = (('106',), 'допуск' if module == 'lib' else 'отказ',
                                      f'infrastructure/{module}.rt#L{line}')
    if len({link for _, _, link in result.values()}) != sum(map(len, CASES.values())):
        raise ValueError('Duplicate infrastructure client key or location')
    return result
