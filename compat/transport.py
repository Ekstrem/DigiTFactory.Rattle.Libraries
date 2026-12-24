"""Exchange two real DTOs in each direction; never accept an arbitrary crash as a control."""

import copy
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def mutations(source):
    for key, value in [('commandVersion', 42), ('version', 50), ('reason', ''),
                       ('correlationToken', source[0]['aggregateId']), ('boundedContext', 'Other')]:
        altered = copy.deepcopy(source)
        altered[0][key] = value
        yield 'full', key, altered
    inner = 'changedValueObjectsJson'
    for key, field, value in [('Int64Vo', 'large', 2**63 - 2), ('Int64Vo', 'nullable', 0),
                              ('BoolVo', 'flagFalse', True), ('StringVo', 'emoji', '🚀'),
                              ('CollectionVo', 'items', ['one', 'three', 'two']),
                              ('CollectionVo', 'child', {'name': 'inner', 'depth': 8}),
                              ('DictionaryVo', 'map', {'key1': 'value1'}),
                              ('GuidVo', 'optionalId', source[0]['aggregateId'])]:
        altered = copy.deepcopy(source)
        payload = json.loads(source[0][inner])
        payload[key][field] = value
        altered[0][inner] = json.dumps(payload)
        yield 'full', f'{key}.{field}', altered
    for key, value in [('result', 'WithWarnings'), (inner, source[0][inner])]:
        altered = copy.deepcopy(source)
        altered[1][key] = value
        yield 'empty', key, altered


def verify(dotnet, peer, work):
    source, result, wrong = (work / f'{name}.json' for name in ('source', 'result', 'wrong'))
    with source.open('wb') as out:
        subprocess.run(dotnet, stdout=out, check=True)
    with result.open('wb') as out:
        subprocess.run([*peer, source], stdout=out, check=True)
    subprocess.run([*dotnet, result], check=True)
    controls = 0
    for app, path in [(peer, source), (dotnet, result)]:
        vectors = json.loads(path.read_text(encoding='utf-8'))
        for case, key, altered in mutations(vectors):
            if altered == vectors:
                raise ValueError(f'No change in {case}/{key}')
            wrong.write_text(json.dumps(altered), encoding='utf-8')
            rejected = subprocess.run([*app, wrong], capture_output=True)
            if not rejected.returncode or f'Mismatch in transport/{case}'.encode() not in rejected.stderr:
                raise ValueError(f'Expected mismatch in transport/{case} for {key} by {app[-1]}')
            controls += 1
    if controls != 30:
        raise ValueError('Missing transport controls')
    print(f'Transport OK: 2 .NET -> peer, 2 peer -> .NET; {controls} wrong-value controls rejected')


if __name__ == '__main__':
    reference, binary = sys.argv[1:]
    with tempfile.TemporaryDirectory() as work:
        verify(['dotnet', reference], [binary], Path(work))
