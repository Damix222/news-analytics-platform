"""Conservative policies for registered RSS; robots are not a content license.

CBR/ECB official RSS is enabled for attributed local QA. TASS remains disabled
until rights are confirmed. No arbitrary Source object can expand this allowlist.
"""
import re
import time
from urllib.parse import unquote, urlsplit
from urllib.robotparser import RobotFileParser

from .collector import SOURCES
from .http_client import ForbiddenURL, fetch_public

USER_AGENT = 'SteelAlgorithms-News/0.2'
FEED_HOSTS = {'cbr': frozenset({'www.cbr.ru'}),
              'ecb': frozenset({'www.ecb.europa.eu'})}


def source_hosts(source):
    if source.key not in FEED_HOSTS or source != SOURCES.get(source.key):
        raise ForbiddenURL('RSS source is not enabled by the reviewed source policy')
    return FEED_HOSTS[source.key]


class FeedPolicy:
    def __init__(self, hosts, timeout):
        self.hosts, self.timeout = hosts, timeout
        self.cache = {}
        self.last_request = {}

    def __call__(self, url, deadline):
        parsed = urlsplit(url)
        origin = 'https://' + parsed.hostname
        if origin not in self.cache:
            remaining = min(self.timeout, deadline - time.monotonic())
            if remaining <= 0:
                raise TimeoutError('RSS policy deadline exceeded')
            data, _ = fetch_public(origin + '/robots.txt', self.hosts,
                timeout=remaining, max_bytes=256 * 1024, max_redirects=0,
                accept='text/plain')
            # Unknown, absent, malformed or redirected policies fail closed.
            text = data.decode('utf-8-sig', errors='strict')
            if not any(line.strip().lower().startswith('user-agent:') for line in text.splitlines()):
                raise ForbiddenURL('RSS robots policy is unknown')
            parser = RobotFileParser()
            parser.parse(text.splitlines())
            # urllib.robotparser does not implement wildcard rules. Apply every
            # wildcard Disallow conservatively, even for other user agents; do
            # not let an Allow exception accidentally open a forbidden path.
            patterns = []
            for line in text.splitlines():
                key, sep, value = line.partition(':')
                value = value.split('#', 1)[0].strip()
                if sep and key.strip().lower() == 'disallow' and ('*' in value or value.endswith('$')):
                    end = '$' if value.endswith('$') else ''
                    value = value[:-1] if end else value
                    patterns.append(re.compile('^' + re.escape(unquote(value)).replace(r'\*', '.*') + end))
            self.cache[origin] = parser, patterns
            self.last_request[origin] = time.monotonic()
        parser, patterns = self.cache[origin]
        target = unquote(parsed.path or '/') + ('?' + unquote(parsed.query) if parsed.query else '')
        if not parser.can_fetch(USER_AGENT, url) or any(p.match(target) for p in patterns):
            raise ForbiddenURL('RSS robots policy disallows this destination')
        delay = parser.crawl_delay(USER_AGENT) or 0
        rate = parser.request_rate(USER_AGENT)
        if rate and (rate.requests <= 0 or rate.seconds <= 0):
            raise ForbiddenURL('Invalid RSS robots request rate')
        if rate:
            delay = max(delay, rate.seconds / rate.requests)
        wait = max(0, self.last_request.get(origin, 0) + delay - time.monotonic())
        if wait >= deadline - time.monotonic():
            raise TimeoutError('RSS robots delay exceeds download deadline')
        if wait:
            time.sleep(wait)
        self.last_request[origin] = time.monotonic()
