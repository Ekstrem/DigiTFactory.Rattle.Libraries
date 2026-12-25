import unittest
from types import SimpleNamespace

import https_peer as peer


class Controls(unittest.TestCase):
    def setUp(self):
        self.output = ''.join('ok http::' + name + '\n' for name in peer.CASES)
        self.main = SimpleNamespace(errors=[], requests=peer.REQUESTS.copy(), connections=25, before_retry=[1])
        self.flaky = SimpleNamespace(errors=[], requests=peer.RECOVERED.copy(), connections=3)
        peer.verify(self.output, self.main, self.flaky)

    def test_missing_repeated_or_unexpected_results_are_rejected(self):
        for line in self.output.splitlines(keepends=True):
            for wrong in (self.output.replace(line, ''), self.output + line, self.output.replace(line, 'ok other\n')):
                with self.assertRaises(ValueError):
                    peer.verify(wrong, self.main, self.flaky)

    def test_both_request_and_handshake_counts_must_match(self):
        for host in (self.main, self.flaky):
            host.connections += 1
            with self.assertRaises(ValueError):
                peer.verify(self.output, self.main, self.flaky)
            host.requests.append(host.requests[-1])
            with self.assertRaises(ValueError):
                peer.verify(self.output, self.main, self.flaky)
            host.requests.pop()
            host.connections -= 1
        self.main.errors.append('handler failed')
        with self.assertRaises(ValueError):
            peer.verify(self.output, self.main, self.flaky)

    def test_extra_once_attempt_cannot_be_hidden_by_fewer_retry_attempts(self):
        for observed in ([], [0], [2], [1, 1]):
            self.main.before_retry = observed
            with self.assertRaises(ValueError):
                peer.verify(self.output, self.main, self.flaky)

    def test_each_field_is_checked_even_when_client_reports_success(self):
        for i, request in enumerate(peer.REQUESTS):
            for j in range(len(request)):
                self.main.requests[i] = request[:j] + ('wrong',) + request[j + 1:]
                with self.assertRaises(ValueError):
                    peer.verify(self.output, self.main, self.flaky)
                self.main.requests[i] = request


if __name__ == '__main__':
    unittest.main()
