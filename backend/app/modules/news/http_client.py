"""Shared stdlib HTTPS transport: public DNS only, pinned IP, checked redirects."""

import http.client
import ipaddress
import socket
import ssl
import time
from urllib.parse import urljoin, urlsplit

from .collector import MAX_BYTES


class SourceHTTPError(OSError):
    """Preserve source status for bounded retry decisions and diagnostics."""
    def __init__(self, code):
        self.code = code
        super().__init__(f'Source returned HTTP {code}')


class ForbiddenURL(ValueError):
    """Map to HTTP 403 in the API owner’s adapter."""


def validate_target(url, allowed_hosts, resolver=socket.getaddrinfo):
    try:
        parsed = urlsplit(url)
        port = parsed.port
    except ValueError as exc:
        raise ValueError('Malformed URL') from exc
    if parsed.scheme != 'https' or not parsed.hostname:
        raise ForbiddenURL('Only HTTPS destinations are enabled')
    host = parsed.hostname.lower()
    if parsed.username is not None or parsed.password is not None or port not in (None, 443):
        raise ForbiddenURL('Credentials and nonstandard ports are forbidden')
    if host not in allowed_hosts:
        raise ForbiddenURL('Source host is not enabled by the article policy')
    addresses = resolver(host, 443, type=socket.SOCK_STREAM)
    if not addresses:
        raise OSError('DNS returned no addresses')
    ips = []
    for _, _, _, _, sockaddr in addresses:
        ip = ipaddress.ip_address(sockaddr[0])
        if not ip.is_global or ip.is_multicast or getattr(ip, 'ipv4_mapped', None) is not None:
            raise ForbiddenURL('Non-public DNS address')
        ips.append(str(ip))
    # Every address was checked; connect directly to the selected IP and keep
    # the original hostname for TLS SNI/certificate verification and Host.
    return parsed, ips[0]


class PinnedHTTPS(http.client.HTTPSConnection):
    def __init__(self, host, ip, timeout):
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self.ip = ip

    def connect(self):
        sock = socket.create_connection((self.ip, 443), self.timeout)
        try:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        except BaseException:
            sock.close()
            raise


def fetch_public(url, allowed_hosts, *, timeout=15, max_bytes=MAX_BYTES,
                 max_redirects=3, resolver=socket.getaddrinfo, connection_factory=PinnedHTTPS,
                 headers_only=False, before_request=None, accept=None):
    deadline = time.monotonic() + timeout
    for redirect in range(max_redirects + 1):
        parsed, ip = validate_target(url, allowed_hosts, resolver)
        if before_request is not None:
            before_request(url, deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('Download deadline exceeded')
        connection = connection_factory(parsed.hostname, ip, remaining)
        try:
            target = parsed.path or '/'
            if parsed.query:
                target += '?' + parsed.query
            connection.request('GET', target, headers={
                'User-Agent': 'SteelAlgorithms-News/0.2', 'Accept-Encoding': 'identity',
                'Accept': 'text/html, text/plain, application/rss+xml, application/atom+xml, application/xml, text/xml',
                **({'Accept': accept} if accept is not None else {}),
            })
            response = connection.getresponse()
            if response.status in (301, 302, 303, 307, 308):
                location = response.getheader('Location')
                if not location or redirect == max_redirects:
                    raise ValueError('Missing redirect target or too many redirects')
                url = urljoin(url, location)
                continue
            metadata = {
                'http_status': response.status, 'final_url': url,
                'content_type': response.getheader('Content-Type', ''),
            }
            if headers_only:
                # GET diagnostics: preserve final status (including 403) and
                # never read the article body. Redirect/DNS policy still applies.
                return b'', metadata
            if response.status != 200:
                raise SourceHTTPError(response.status)
            if response.getheader('Content-Encoding', 'identity').lower() not in ('', 'identity'):
                raise ValueError('Compressed responses are not enabled')
            length = response.getheader('Content-Length')
            if length is not None and (int(length) < 0 or int(length) > max_bytes):
                raise ValueError('Response exceeds content limit')
            chunks, size = [], 0
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError('Download deadline exceeded')
                if connection.sock is not None:
                    connection.sock.settimeout(remaining)
                chunk = response.read1(min(65536, max_bytes + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise ValueError('Response exceeds content limit')
                chunks.append(chunk)
            if length is not None and size != int(length):
                raise OSError('Truncated source response')
            return b''.join(chunks), metadata
        finally:
            connection.close()
    raise ValueError('Too many redirects')
