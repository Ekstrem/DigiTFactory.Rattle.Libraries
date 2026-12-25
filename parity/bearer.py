"""Issue disposable test JWTs using OpenSSL; observe both HTTP routes through native Rattle."""

import argparse
import base64
import json
import subprocess
import tempfile
import time
from pathlib import Path


GRANTS = {'writer': (201, 403), 'reader': (403, 200), 'both': (201, 200), 'audience_list': (201, 403),
          'no_scope': (403, 403), 'different_scope': (403, 403), 'case_sensitive': (403, 403)}
INVALID = ('missing', 'bad_scheme', 'invalid', 'bad_spacing', 'extra_part', 'bad_encoding', 'wrong_key',
           'wrong_algorithm', 'wrong_type', 'extra_header', 'duplicate_alg', 'duplicate_sub', 'non_object',
           'invalid_utf8', 'wrong_issuer', 'wrong_audience', 'no_audience', 'invalid_audience_list', 'expired',
           'string_exp', 'fractional_exp', 'missing_exp', 'future_nbf', 'invalid_nbf', 'future_iat', 'invalid_iat',
           'missing_sub', 'empty_sub', 'padded_sub', 'invalid_sub', 'long_sub', 'invalid_scope', 'blank_scope')
CASES = {**GRANTS, **dict.fromkeys(INVALID, (401, 401))}


def expected():
    return ['ok bearer::configuration', 'ok bearer::health',
            *(f'ok bearer::{name} {write} {read}' for name, (write, read) in CASES.items()), 'ok bearer::probe_count']


def check(code, out, err):
    if code or err or out.splitlines() != expected():
        # Do not echo arbitrary subprocess output, credentials or token fragments into CI.
        lines = out.splitlines()
        index = next((i for i, pair in enumerate(zip(lines, expected())) if pair[0] != pair[1]), len(lines))
        label = expected()[index].split()[1] if index < len(expected()) else 'exit/stderr/extra output'
        raise ValueError(f'Unexpected JWT verification result at {label} (exit={code})')


def generate(root, openssl):
    def run(*args, data=None):
        return subprocess.run([openssl, *args], input=data, capture_output=True, timeout=15, check=True).stdout

    first, second = root / 'first.pem', root / 'second.pem'
    for file in (first, second):
        run('genpkey', '-algorithm', 'RSA', '-pkeyopt', 'rsa_keygen_bits:2048', '-out', file)
    public = root / 'public.der'
    run('pkey', '-in', first, '-pubout', '-outform', 'DER', '-out', public)
    other = root / 'other.der'
    ec = run('genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:prime256v1')
    run('pkey', '-pubout', '-outform', 'DER', '-out', other, data=ec)
    now = int(time.time())
    original = dict(iss='https://issuer.example', aud='records', sub='tester', exp=now + 600,
                    iat=now - 1, nbf=now - 1, scope='records.write')

    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b'=')

    def issue(*, key=first, header=b'{"typ":"JWT","alg":"RS256"}', raw=None, remove=None, **changes):
        claims = {**original, **changes}
        if remove:
            del claims[remove]
        payload = json.dumps(claims, separators=(',', ':')).encode() if raw is None else raw
        message = encode(header) + b'.' + encode(payload)
        signature = run('dgst', '-sha256', '-sign', key, data=message)
        return 'Bearer ' + (message + b'.' + encode(signature)).decode('ascii')

    normal = issue()
    vectors = dict(writer=normal, reader=issue(sub='second', scope='records.read'),
                   both=issue(scope='records.read records.write').replace('Bearer ', 'bEaReR '),
                   audience_list=issue(aud=['other', 'records']), no_scope=issue(remove='scope'),
                   different_scope=issue(scope='records.write.extra'), case_sensitive=issue(scope='Records.write'),
                   missing='', bad_scheme=normal.replace('Bearer ', 'Basic '), invalid='Bearer invalid',
                   bad_spacing=normal.replace('Bearer ', 'Bearer  '), extra_part=normal + '.part',
                   bad_encoding=normal + '=', wrong_key=issue(key=second),
                   wrong_algorithm=issue(header=b'{"typ":"JWT","alg":"RS512"}'),
                   wrong_type=issue(header=b'{"typ":"other","alg":"RS256"}'),
                   extra_header=issue(header=b'{"typ":"JWT","alg":"RS256","kid":"other"}'),
                   duplicate_alg=issue(header=b'{"typ":"JWT","alg":"RS256","alg":"RS256"}'),
                   duplicate_sub=issue(raw=b'{"sub":"other",' + json.dumps(original).encode()[1:]),
                   non_object=issue(raw=b'[]'), invalid_utf8=issue(raw=b'"\xff"'),
                   wrong_issuer=issue(iss='https://issuer.example/'), wrong_audience=issue(aud='Records'),
                   no_audience=issue(remove='aud'), invalid_audience_list=issue(aud=['records', 3]),
                   expired=issue(exp=now), string_exp=issue(exp=str(now + 600)), fractional_exp=issue(exp=now + 600.5),
                   missing_exp=issue(remove='exp'), future_nbf=issue(nbf=now + 300), invalid_nbf=issue(nbf=None),
                   future_iat=issue(iat=now + 300), invalid_iat=issue(iat=False), missing_sub=issue(remove='sub'),
                   empty_sub=issue(sub=''), padded_sub=issue(sub=' tester'), invalid_sub=issue(sub=1),
                   long_sub=issue(sub='x' * 257), invalid_scope=issue(scope=['records.write']),
                   blank_scope=issue(scope='records.write  records.read'))
    if list(vectors) != list(CASES) or len(set(vectors.values())) != len(CASES):
        raise ValueError('Missing or duplicated JWT case')
    # Do not give the process under test access to signing keys.
    first.unlink()
    second.unlink()
    inputs = root / 'synthetic.tsv'
    inputs.write_text(''.join(f'{name}\t{value}\n' for name, value in vectors.items()), encoding='ascii', newline='\n')
    return public, other, inputs


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        files = generate(Path(root), 'openssl')
        result = subprocess.run([args.binary.resolve(), *files], capture_output=True, text=True, timeout=45)
        check(result.returncode, result.stdout, result.stderr)
    print(f'QG408 live OK: {len(CASES)} bearer cases x POST/GET; {len(INVALID)} invalid; '
          'public /health and /hc, six probes; invalid configuration rejected')
