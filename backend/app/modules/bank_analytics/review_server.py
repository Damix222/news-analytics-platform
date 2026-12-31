"""Loopback-only human QA UI; no FastAPI route, SQLite writer or external service."""
import argparse
import hmac
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
from urllib.parse import parse_qs, urlsplit

from .human_review import HumanReviewStore
from .offline import BankIndexError

ASSETS = Path(__file__).with_name('review_web')
MAX_BODY = 160000  # Bounded JSON including up to 30000 Unicode text characters.


class ReviewHTTP(HTTPServer):
    def __init__(self, store, port=0, renderer=None):
        self.store = store
        self.renderer = renderer or shutil.which('pdftoppm')
        self.token = secrets.token_urlsafe(32)
        super().__init__(('127.0.0.1', port), Handler)
        self.origin = f'http://127.0.0.1:{self.server_port}'
        self.url = self.origin + '/#token=' + self.token


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Private document names, tokens and content do not enter access logs.

    def send(self, status, body, kind='application/json; charset=utf-8', download=False):
        if not isinstance(body, bytes):
            body = (json.dumps(body, ensure_ascii=False) + '\n').encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('X-Content-Type-Options', 'nosniff')
        ancestors = "'self'" if kind == 'application/pdf' else "'none'"
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; frame-src 'self'; object-src 'self'; frame-ancestors " + ancestors + "; base-uri 'none'; form-action 'none'")
        if download:
            self.send_header('Content-Disposition', 'attachment; filename="bank_human_qa.json"')
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        if self.headers.get('Host') != self.server.origin.removeprefix('http://'):
            return False
        supplied = self.headers.get('X-Review-Token') or parse_qs(urlsplit(self.path).query).get('token', [''])[0]
        try:
            return hmac.compare_digest(supplied, self.server.token)
        except TypeError:
            return False

    def do_GET(self):
        path = urlsplit(self.path).path
        assets = {'/': ('review.html', 'text/html'), '/review.js': ('review.js', 'text/javascript'),
                  '/review.css': ('review.css', 'text/css')}
        if path in assets:
            name, kind = assets[path]
            self.send(200, (ASSETS / name).read_bytes(), kind + '; charset=utf-8')
            return
        if not self.allowed():
            self.send(403, {'error': 'Нужна локальная ссылка с токеном доступа.'})
            return
        try:
            if path == '/api/state':
                self.send(200, self.server.store.state())
            elif path == '/api/export':
                self.send(200, self.server.store.export(), download=True)
            elif path == '/source.pdf':
                eid = parse_qs(urlsplit(self.path).query).get('evidence_id', [''])[0]
                self.send(200, self.server.store.pdf(eid), 'application/pdf')
            elif path == '/page.png':
                eid = parse_qs(urlsplit(self.path).query).get('evidence_id', [''])[0]
                self.send(200, self.server.store.page_png(eid, self.server.renderer), 'image/png')
            else:
                self.send(404, {'error': 'Не найдено.'})
        except (BankIndexError, OSError, sqlite3.Error) as exc:
            self.send(409, {'error': str(exc) if isinstance(exc, BankIndexError) else 'Не удалось прочитать локальный источник.'})

    def do_POST(self):
        if not self.allowed() or self.headers.get('Origin') != self.server.origin:
            self.send(403, {'error': 'Нужны локальные Origin и токен.'})
            return
        if self.path != '/api/decision':
            self.send(404, {'error': 'Не найдено.'})
            return
        if self.headers.get('Content-Type') != 'application/json' or self.headers.get('Transfer-Encoding'):
            self.send(400, {'error': 'Ожидается ограниченный JSON-запрос.'})
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= MAX_BODY:
                raise BankIndexError('Слишком большой или пустой запрос.')
            payload = json.loads(self.rfile.read(length))
            self.send(200, self.server.store.save(payload))
        except (ValueError, TypeError, KeyError) as exc:
            self.send(400, {'error': str(exc) if isinstance(exc, BankIndexError) else 'Некорректные данные решения.'})
        except (OSError, sqlite3.Error):
            self.send(500, {'error': 'Сохранение не подтверждено. Обновите страницу и проверьте журнал.'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--index', type=Path, required=True)
    parser.add_argument('--packet', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--port', type=int, default=0)
    parser.add_argument('--open-browser', action='store_true')
    parser.add_argument('--pdftoppm', type=Path, help='Optional local Poppler executable; never an external service')
    args = parser.parse_args()
    store = HumanReviewStore(args.index, args.packet, args.state_dir)
    server = ReviewHTTP(store, args.port, renderer=args.pdftoppm)
    print('OPEN ' + server.url, flush=True)
    print('QA journal: ' + str(store.path), flush=True)
    if args.open_browser:
        import webbrowser
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    finally:
        server.server_close()


if __name__ == '__main__':
    main()
