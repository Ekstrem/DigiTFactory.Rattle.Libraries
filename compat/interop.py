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


def verify_history(dotnet, peer, work, current):
    source, result, probe = (work / f'{name}.json' for name in ('history', 'migrated', 'probe'))
    with source.open('wb') as out:
        subprocess.run([*dotnet, '--history'], stdout=out, check=True)
    with result.open('wb') as out:
        subprocess.run([*peer, source, '--history'], stdout=out, check=True)
    before = json.loads(source.read_text(encoding='utf-8'))
    after = json.loads(result.read_text(encoding='utf-8'))
    shapes = ('Legacy', 'Qualified')
    keys = {f'{shape}/{case}' for shape in shapes for case in CASES}
    if set(before) != keys or set(after) != keys:
        raise ValueError('Historical vector inventory mismatch')
    for shape in shapes:
        # Check canonical aliases before passing any converted data to the original .NET reader.
        canonical = dict(current)
        for case in CASES:
            key = f'{shape}/{case}'
            target = f'JsonEnvelope/{case}'
            original = json.loads(before[key])
            if shape == 'Legacy':
                if not isinstance(original, dict) or any(set(x) != {'$type', 'value'} for x in original.values()):
                    raise ValueError(f'Expected legacy VO dictionary for {key}')
                types = [x['$type'] for x in original.values()]
            else:
                if not isinstance(original, list):
                    raise ValueError(f'Expected envelope array for {key}')
                types = [x['type'] for x in original]
            if (case != 'empty' and not types) or any(', Reference, Version=' not in t for t in types):
                raise ValueError(f'Missing historical discriminator for {key}')
            expected = sorted(json.loads(current[target]), key=lambda row: row['key'])
            actual = sorted(json.loads(after[key]), key=lambda row: row['key'])
            if json.dumps(actual, sort_keys=True) != json.dumps(expected, sort_keys=True):
                raise ValueError(f'Non-canonical migration of {key}')
            canonical[target] = after[key]
        probe.write_text(json.dumps(canonical), encoding='utf-8')
        subprocess.run([*dotnet, probe], check=True)
        key = f'{shape}/unicode'
        wrong = {**before, key: before[f'{shape}/mixed']}
        probe.write_text(json.dumps(wrong), encoding='utf-8')
        rejected = subprocess.run([*peer, probe, '--history'], capture_output=True)
        if not rejected.returncode or f'Mismatch in {key}'.encode() not in rejected.stderr:
            raise ValueError(f'Missing historical control for {key}')
    print(f'History OK: {len(keys)} .NET -> peer -> canonical .NET; {len(shapes)} wrong-value controls rejected')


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
    verify_history(dotnet, peer, work, original)


if __name__ == '__main__':
    reference, binary = sys.argv[1:]
    with tempfile.TemporaryDirectory() as work:
        verify(['dotnet', reference], [binary], Path(work))
