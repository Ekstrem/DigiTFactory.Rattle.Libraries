"""Independent locations and gate expectations for the buildable notifier probes."""

import re
from pathlib import Path


SRC = Path(__file__).parent
SHAPE = ('103',)
DELEGATION = ('017', '023', '103')
ACCEPT = {
    'split': (DELEGATION, 'relay', 7, 'fn apply('),
    'glob': (DELEGATION, 'accepted', 11, 'fn apply('),
    'return': (DELEGATION, 'accepted', 28, 'fn apply('),
    'similar': (SHAPE, 'accepted', 35, 'struct ProxyNotifier;'),
    'non_struct': (SHAPE, 'accepted', 36, 'enum Notifier '),
}
REJECT = {
    'bare': (SHAPE, 'incomplete', 2, 'struct Notifier;'),
    'port_only': (SHAPE, 'incomplete', 7, "struct Notifier<'a>("),
    'aggregate_only': (SHAPE, 'incomplete', 16, 'struct Notifier {'),
    'foreign': (SHAPE, 'incomplete', 28, 'struct Notifier(bool);'),
    'suffix': (SHAPE, 'incomplete', 42, "struct Notifier<'a> {"),
    'unobserved': (DELEGATION, 'changed', 27, 'fn unobserved('),
    'reversed': (DELEGATION, 'changed', 31, 'fn reversed('),
    'stored': (DELEGATION, 'changed', 36, 'fn stored('),
    'other_method': (DELEGATION, 'changed', 41, 'fn other_method('),
    'duplicate': (DELEGATION, 'changed', 46, 'fn duplicate('),
    'synthetic': (SHAPE, 'changed', 52, 'fn synthetic('),
    'shadowed': (DELEGATION, 'changed', 70, 'fn apply('),
}


def inventory():
    modules = {'Notifier', 'aliases', 'subscription', 'relay', 'accepted', 'incomplete', 'changed'}
    root = (SRC / 'lib.rt').read_text(encoding='utf-8')
    if ({p.relative_to(SRC).as_posix() for p in SRC.rglob('*.rt')} != {m + '.rt' for m in modules | {'lib'}}
            or sorted(re.findall(r'^(?:pub )?mod (\w+);$', root, re.M)) != sorted(modules)):
        raise ValueError('Missing or unregistered notifier client module')
    sources = {m: (SRC / (m + '.rt')).read_text(encoding='utf-8').splitlines() for m in modules}
    result = {}
    for probes, kind in ((ACCEPT, 'допуск'), (REJECT, 'отказ')):
        for key, (gates, file, line, snippet) in probes.items():
            if not (line <= len(sources[file]) and sources[file][line - 1].lstrip().startswith(snippet)):
                raise ValueError('Stale notifier client: ' + key)
            result['notifier_' + key] = (gates, kind, f'notifiers/{file}.rt#L{line}')
    if len({link for _, _, link in result.values()}) != len(ACCEPT) + len(REJECT):
        raise ValueError('Duplicate notifier client or location')
    return result
