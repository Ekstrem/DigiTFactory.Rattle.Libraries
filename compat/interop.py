"""Exercise both real executables on peer output, then inject valid but wrong data."""

import json
import subprocess
import sys
import tempfile
from pathlib import Path


FORMATS = ('JsonEnvelope', 'Protobuf', 'MessagePack')
CASES = ('empty', 'mixed', 'unicode', 'limits')


def read(path):
    values = json.loads(path.read_text(encoding='utf-8'))
    if set(values) != {f'{fmt}/{case}' for fmt in FORMATS for case in CASES}:
        raise ValueError(f'Unexpected wire inventory: {path.name}')
    return values


def verify(dotnet, peer, work):
    source, result, wrong = (work / f'{name}.json' for name in ('source', 'result', 'wrong'))
    with source.open('wb') as out:
        subprocess.run(dotnet, stdout=out, check=True)
    original = read(source)
    if original != read(Path(__file__).with_name('dotnet-vectors.json')):
        raise ValueError('The reference executable did not reproduce the pinned .NET vectors')
    with result.open('wb') as out:
        subprocess.run([*peer, source], stdout=out, check=True)
    encoded = read(result)
    subprocess.run([*dotnet, result], check=True)
    for app, vectors in ((peer, original), (dotnet, encoded)):
        for fmt in FORMATS:
            key = f'{fmt}/unicode'
            # Valid payload of the same format, but different values for all three VOs.
            mutation = {**vectors, key: vectors[f'{fmt}/mixed']}
            wrong.write_text(json.dumps(mutation), encoding='utf-8')
            rejected = subprocess.run([*app, wrong], capture_output=True)
            if not rejected.returncode or f'Mismatch in {key}'.encode() not in rejected.stderr:
                raise ValueError(f'Expected a specific mismatch rejection for {key} by {app[-1]}')
    print(f'Interop OK: {len(original)} .NET -> peer, {len(encoded)} peer -> .NET; '
          f'{2 * len(FORMATS)} wrong-value controls rejected')


if __name__ == '__main__':
    reference, binary = sys.argv[1:]
    with tempfile.TemporaryDirectory() as work:
        verify(['dotnet', reference], [binary], Path(work))
