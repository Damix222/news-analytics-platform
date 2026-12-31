"""Offline RSS attacks exercise the real shared transport, DNS and policy."""
import io
import socket
from unittest.mock import Mock

import pytest

from app.modules.news import collector, http_client, rss_policy

HOST = 'www.cbr.ru'
FEED = collector.SOURCES['cbr']
ROBOTS = b'User-agent: *\nDisallow: /blocked\n'
RSS = b'<rss><channel/></rss>'


class Response:
    def __init__(self, status=200, data=RSS, headers=None):
        self.status, self.data = status, io.BytesIO(data)
        self.headers = headers or {}

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read1(self, size):
        return self.data.read(size)


@pytest.fixture
def wire(monkeypatch):
    original = http_client.fetch_public
    requests, connections = [], []
    state = {'responses': [Response()], 'robots': ROBOTS, 'ips': ['8.8.8.8']}

    def resolver(host, port, **kwargs):
        ips = state['ips'](host) if callable(state['ips']) else state['ips']
        return [(socket.AF_INET6 if ':' in ip else socket.AF_INET, socket.SOCK_STREAM, 6, '', (ip, port)) for ip in ips]

    class Connection:
        def __init__(self, host, ip, timeout):
            self.host, self.ip, self.timeout, self.sock = host, ip, timeout, None
            self.closed = False
            connections.append(self)
            assert host == HOST and ip == '8.8.8.8' and timeout > 0

        def request(self, method, target, headers):
            self.target = target
            requests.append((self.host, self.ip, target, headers))

        def getresponse(self):
            if self.target == '/robots.txt':
                return state.get('robots_response') or Response(data=state['robots'], headers={'Content-Type': 'text/plain'})
            response = state['responses'].pop(0)
            if isinstance(response, BaseException):
                raise response
            return response

        def close(self):
            self.closed = True

    def fetch(url, hosts, **kwargs):
        return original(url, hosts, resolver=resolver, connection_factory=Connection, **kwargs)

    monkeypatch.setattr(http_client, 'fetch_public', fetch)
    monkeypatch.setattr(rss_policy, 'fetch_public', fetch)
    return state, requests, connections


def test_registered_rss_and_metadata(wire):
    state, requests, connections = wire
    data, meta = collector.fetch_feed(FEED)
    assert data == RSS and meta['final_url'] == FEED.url and meta['attempts'] == 1
    assert [r[2] for r in requests] == ['/robots.txt', '/rss/RssPress']
    assert requests[0][3]['Accept'] == 'text/plain'
    assert requests[1][3]['Accept'] == (
        'text/html, text/plain, application/rss+xml, application/atom+xml, application/xml, text/xml')
    assert all(c.closed for c in connections)


def test_allowed_https_redirect_checks_final_path(wire):
    state, requests, connections = wire
    state['responses'] = [Response(302, headers={'Location': '/rss/official'}), Response()]
    assert collector.fetch_feed(FEED)[1]['final_url'] == 'https://' + HOST + '/rss/official'
    assert len(requests) == 3 and all(c.closed for c in connections)


@pytest.mark.parametrize('target', [
    'https://localhost/rss', 'https://127.0.0.1/rss', 'https://10.0.0.1/rss',
    'https://[fd00::1]/rss', 'https://[fe80::1]/rss',
    'https://169.254.169.254/latest/meta-data/', 'https://evil.example/rss',
    'http://www.cbr.ru/rss', 'https://user:pass@www.cbr.ru/rss',
    'https://www.cbr.ru:444/rss',
])
def test_forbidden_redirect_never_connects_to_target(wire, target):
    state, requests, connections = wire
    state['responses'] = [Response(302, headers={'Location': target})]
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert len(requests) == 2 and all(c.closed for c in connections)


@pytest.mark.parametrize('ip', ['127.0.0.1', '10.1.2.3', 'fd00::1', 'fe80::1', '169.254.169.254'])
def test_allowed_hostname_resolving_to_private_ip_is_rejected(wire, ip):
    state, requests, _ = wire
    state['ips'] = ['8.8.8.8', ip]
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert not requests


def test_rebinding_on_redirect_uses_fresh_checked_dns(wire):
    state, requests, _ = wire
    count = 0
    def addresses(host):
        nonlocal count
        count += 1
        return ['8.8.8.8'] if count <= 2 else ['10.0.0.1']
    state['ips'] = addresses
    state['responses'] = [Response(302, headers={'Location': '/rss/next'})]
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert count == 3 and len(requests) == 2


def test_redirect_limit(wire):
    state, requests, connections = wire
    state['responses'] = [Response(302, headers={'Location': '/rss/again'}) for _ in range(4)]
    with pytest.raises(ValueError, match='too many redirects'):
        collector.fetch_feed(FEED)
    assert len(requests) == 5 and all(c.closed for c in connections)


@pytest.mark.parametrize('robots', [b'User-agent: *\nDisallow: /rss', b'<html>unknown</html>', b'User-agent: *\nDisallow: /*Press$'])
def test_robots_denies_before_feed_connection(wire, robots):
    state, requests, _ = wire
    state['robots'] = robots
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert len(requests) == 1


def test_redirect_destination_robots_checked(wire):
    state, requests, _ = wire
    state['responses'] = [Response(302, headers={'Location': '/blocked/page'})]
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert len(requests) == 2


def test_crawl_delay_cannot_exceed_deadline(wire):
    state, requests, _ = wire
    state['robots'] = b'User-agent: *\nCrawl-delay: 60'
    with pytest.raises(TimeoutError):
        collector.fetch_feed(FEED, timeout=0.1, attempts=1)
    assert len(requests) == 1


def test_crawl_delay_observed(wire, monkeypatch):
    state, _, _ = wire
    state['robots'] = b'User-agent: *\nCrawl-delay: 5'
    sleep = Mock()
    monkeypatch.setattr(rss_policy.time, 'sleep', sleep)
    collector.fetch_feed(FEED)
    assert 4 <= sleep.call_args.args[0] <= 5


def test_timeout_retry_is_bounded(wire, monkeypatch):
    state, requests, connections = wire
    state['responses'] = [TimeoutError('synthetic'), Response()]
    monkeypatch.setattr(collector.time, 'sleep', Mock())
    assert collector.fetch_feed(FEED)[1]['attempts'] == 2
    assert len(requests) == 3 and all(c.closed for c in connections)


@pytest.mark.parametrize('response', [
    Response(data=b'x' * 11), Response(headers={'Content-Length': '11'}),
    Response(data=b'x', headers={'Content-Length': '5'}),
    Response(headers={'Content-Encoding': 'gzip'}),
])
def test_oversize_truncated_or_encoded_response_rejected(wire, monkeypatch, response):
    state, _, connections = wire
    state['responses'] = [response]
    monkeypatch.setattr(collector, 'MAX_BYTES', 10)
    with pytest.raises((ValueError, OSError)):
        collector.fetch_feed(FEED, attempts=1)
    assert all(c.closed for c in connections)


def test_malformed_xml_remains_explicit_parse_error(wire):
    state, _, _ = wire
    state['responses'] = [Response(data=b'<rss>broken')]
    data, _ = collector.fetch_feed(FEED)
    with pytest.raises(collector.ET.ParseError):
        collector.parse_feed(data, FEED)


@pytest.mark.parametrize('source', [collector.SOURCES['tass'], collector.Source('cbr', 'fake', 'http://www.cbr.ru/rss', 'x')])
def test_unknown_or_unapproved_source_fails_without_network(wire, source):
    _, requests, _ = wire
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(source)
    assert not requests


def test_pinned_tls_keeps_original_sni_and_verified_context(monkeypatch):
    import ssl
    sock = Mock()
    connect = Mock(return_value=sock)
    monkeypatch.setattr(http_client.socket, 'create_connection', connect)
    connection = http_client.PinnedHTTPS(HOST, '8.8.8.8', 3)
    assert connection._context.verify_mode == ssl.CERT_REQUIRED
    assert connection._context.check_hostname is True
    wrapped = Mock()
    context = Mock(wrap_socket=wrapped)
    connection._context = context
    connection.connect()
    connect.assert_called_once_with(('8.8.8.8', 443), 3)
    wrapped.assert_called_once_with(sock, server_hostname=HOST)


def test_tls_failure_closes_pinned_socket(monkeypatch):
    import ssl
    sock = Mock()
    monkeypatch.setattr(http_client.socket, 'create_connection', Mock(return_value=sock))
    connection = http_client.PinnedHTTPS(HOST, '8.8.8.8', 3)
    connection._context = Mock(wrap_socket=Mock(side_effect=ssl.SSLError('synthetic')))
    with pytest.raises(ssl.SSLError):
        connection.connect()
    sock.close.assert_called_once()


def test_robots_redirect_not_followed(wire):
    state, requests, _ = wire
    state['robots_response'] = Response(302, headers={'Location': 'https://127.0.0.1/'})
    with pytest.raises(ValueError, match='too many redirects'):
        collector.fetch_feed(FEED)
    assert len(requests) == 1 and requests[0][2] == '/robots.txt'


def test_invalid_request_rate_fails_closed(wire):
    state, requests, _ = wire
    state['robots'] = b'User-agent: *\nRequest-rate: 0/5'
    with pytest.raises(http_client.ForbiddenURL):
        collector.fetch_feed(FEED)
    assert len(requests) == 1
