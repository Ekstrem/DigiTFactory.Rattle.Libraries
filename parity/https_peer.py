"""Check real HTTPS exchanges and handshake counts, independently of client markers."""

import argparse
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
from threading import Thread


CASES = ('configuration', 'certificate_and_breaker', 'typed_exchange', 'methods_and_limits',
         'retry_before_request', 'incomplete_and_timeout', 'cancel_after_submission')
BINARY = 'application/octet-stream'
AUTH = 'Bearer synthetic.token.example'
JSON = '{"key":"Тест"}'.encode()
TARGET = '/json/%2F?q=%25'
REQUESTS = [
    ('GET', '/health', b'', None, None),
    ('POST', '/echo?case=2', b'\x00\x7f\x80\xff', BINARY, AUTH),
    ('GET', '/redirect', b'', None, AUTH), ('HEAD', '/head', b'', None, None),
    *((verb, TARGET, JSON, 'application/json', None) for verb in ('PUT', 'PATCH', 'DELETE')),
    ('GET', '/exact', b'', None, None), ('GET', '/limit', b'', None, None),
    ('GET', '/separator', b'', None, None),
    *(('POST', target, b'data', BINARY, None) for target in ('/incomplete', '/deadline', '/cancel')),
    ('GET', '/after', b'', None, None),
]
RECOVERED = [('GET', '/retry', b'', None, None)]


def certificates(work):
    def run(*args):
        subprocess.run(['openssl', *args], cwd=work, check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)

    base = ['req', '-new', '-newkey', 'rsa:2048', '-nodes', '-sha256']
    run(*base, '-keyout', 'issuer.key', '-out', 'issuer.pem', '-x509', '-days', '1',
        '-subj', '/CN=Ephemeral loopback issuer', '-addext', 'basicConstraints=critical,CA:TRUE')
    run(*base, '-keyout', 'test.key', '-out', 'test.csr', '-subj', '/CN=loopback.invalid')
    (work / 'extensions').write_text('subjectAltName=IP:127.0.0.1\nextendedKeyUsage=serverAuth\n'
                                     'basicConstraints=critical,CA:FALSE\n', encoding='ascii')
    run('x509', '-req', '-in', 'test.csr', '-CA', 'issuer.pem', '-CAkey', 'issuer.key', '-set_serial', '2',
        '-days', '1', '-sha256', '-extfile', 'extensions', '-out', 'test.pem')
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(work / 'test.pem', work / 'test.key')
    return context


class Peer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, context, signal, drops):
        self.context, self.signal, self.drops = context, signal, drops
        self.connections, self.requests, self.errors = 0, [], []
        self.before_retry = []
        super().__init__(('127.0.0.1', 0), Handler)

    def get_request(self):
        conn, address = super().get_request()
        self.connections += 1
        conn.settimeout(8)
        if self.connections <= self.drops:
            # Drop before the TLS handshake, not after reading any HTTP bytes.
            with conn, conn.makefile('rb') as stream:
                header = stream.read(5)
                length = int.from_bytes(header[3:], 'big')
                record = stream.read(length)
                if len(header) != 5 or header[0] != 22 or len(record) != length or record[:1] != b'\x01':
                    self.errors.append('expected ClientHello')
                conn.shutdown(socket.SHUT_WR)
            raise ConnectionAbortedError('deliberate pre-request close')
        return self.context.wrap_socket(conn, server_side=True), address

    def handle_error(self, request, client_address):
        self.errors.append('unexpected handler error')


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *args):
        pass

    def handle_exchange(self):
        self.close_connection = True
        peer = self.server
        authority = f'127.0.0.1:{peer.server_port}'
        if (self.request_version != 'HTTP/1.1' or self.headers.get_all('Host') != [authority]
                or any(len(self.headers.get_all(h, [])) > 1 for h in ('Authorization', 'Content-Length', 'Content-Type'))
                or any(h in self.headers for h in ('Transfer-Encoding', 'Proxy-Authorization', 'Cookie', 'Expect'))):
            raise ValueError('unexpected headers')
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 <= size <= 1048576:
            raise ValueError('invalid length')
        body = self.rfile.read(size)
        path = self.path
        peer.requests.append((self.command, path, body, self.headers.get('Content-Type'), self.headers.get('Authorization')))
        if path == '/separator':
            # The total alone cannot distinguish once + two attempts from two attempts + once.
            peer.before_retry.append(peer.flaky.connections)
        if path in ('/cancel', '/deadline'):
            if path == '/cancel':
                with peer.signal.accept()[0] as waiter:
                    waiter.sendall(b'\x01')
            # No response until the client stops waiting. A read timeout is a test error.
            if self.connection.recv(1):
                raise ValueError('unexpected additional bytes')
            return
        responses = {'/health': (503, b'busy'), '/echo?case=2': (201, body), '/redirect': (307, b'stay'),
                     '/head': (200, b'no body'), TARGET: (200, body), '/retry': (200, b'recovered'),
                     '/separator': (204, b''), '/after': (204, b''), '/incomplete': (200, b'cut')}
        if path in ('/exact', '/limit'):
            status, data = 200, b'a' * (1048576 + int(path == '/limit'))
        else:
            status, data = responses[path]
        self.send_response(status)
        if path == '/redirect':
            self.send_header('Location', f'https://{authority}/must-not-follow')
        if status != 204:
            self.send_header('Content-Length', str(len(data) + int(path == '/incomplete')))
            self.send_header('Content-Type', BINARY)
        self.send_header('Connection', 'close')
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(data)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = handle_exchange


@contextmanager
def serve(context, signal, drops=0):
    with Peer(context, signal, drops) as peer:
        worker = Thread(target=peer.serve_forever, args=(0.05,))
        worker.start()
        try:
            yield peer
        finally:
            peer.shutdown()
            worker.join()


def verify(stdout, main, flaky):
    if stdout.splitlines() != ['ok http::' + name for name in CASES]:
        raise ValueError('missing or unexpected Rattle HTTPS markers')
    if main.before_retry != [1]:
        raise ValueError('expected exactly one handshake before the retry barrier')
    for peer, expected, rejected in ((main, REQUESTS, 11), (flaky, RECOVERED, 2)):
        if peer.errors or peer.connections != len(expected) + rejected or peer.requests != expected:
            raise ValueError(f'HTTPS peer mismatch: {peer.connections} connections, {len(peer.requests)} requests, '
                             f'{len(peer.errors)} handler errors; expected {len(expected)} requests and {rejected} rejections')


def exercise(binary):
    with tempfile.TemporaryDirectory() as folder, socket.socket() as signal:
        work = Path(folder)
        context = certificates(work)
        signal.bind(('127.0.0.1', 0))
        signal.listen(1)
        signal.settimeout(8)
        with serve(context, signal) as main, serve(context, signal, 2) as flaky:
            main.flaky = flaky
            result = subprocess.run([binary.resolve(), work / 'issuer.pem', str(main.server_port), str(flaky.server_port),
                                     str(signal.getsockname()[1])], text=True, stdout=subprocess.PIPE,
                                     env={'https_proxy': 'http://127.0.0.1:1', 'NO_PROXY': ''}, timeout=35)
            print(result.stdout, end='', flush=True)
            if result.returncode:
                for peer in main, flaky:
                    print(f'{peer.connections} connections, {len(peer.requests)} requests, {len(peer.errors)} errors', flush=True)
            result.check_returncode()
        verify(result.stdout, main, flaky)
        print(f'HTTPS live OK: {len(CASES)} scenarios; {len(REQUESTS) + len(RECOVERED)} requests; '
              '11 rejected certificates, 2 dropped handshakes; no replay after submission')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('binary', type=Path)
    exercise(parser.parse_args().binary)
