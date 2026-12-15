"""Order-book proxy. The browser cannot call Binance Futures directly (no CORS)."""

from http.server import BaseHTTPRequestHandler
import json
import re
import ssl
import urllib.request
from urllib.parse import parse_qs, urlparse

SYMBOL_RE = re.compile(r'^[A-Z0-9]{2,20}$')
# fapi.binance.com and api.binance.com return 451 in some regions.
# data-api.binance.vision is the public spot mirror.
DEPTH_HOSTS = [
    ('fapi.binance.com', '/fapi/v1/depth', 'futures'),
    ('api.binance.com', '/api/v3/depth', 'spot'),
    ('data-api.binance.vision', '/api/v3/depth', 'spot'),
]


def _fetch(host, path, ctx):
    req = urllib.request.Request(
        f'https://{host}{path}',
        headers={'User-Agent': 'Mozilla/5.0'},
    )
    with urllib.request.urlopen(req, timeout=8, context=ctx) as resp:
        return json.loads(resp.read().decode())


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            query = parse_qs(urlparse(self.path).query)
            symbol = query.get('symbol', ['BTC'])[0].upper().replace('USDT', '')
            try:
                limit = int(query.get('limit', ['50'])[0])
            except (TypeError, ValueError):
                limit = 50
            limit = min(100, max(5, limit))

            if not SYMBOL_RE.match(symbol):
                self._send(400, {'error': f'Symbol inválido: {symbol}'})
                return

            ctx = ssl.create_default_context()
            book = None
            source = None
            last_error = None
            for host, prefix, kind in DEPTH_HOSTS:
                try:
                    book = _fetch(host, f'{prefix}?symbol={symbol}USDT&limit={limit}', ctx)
                    source = kind
                    break
                except Exception as exc:
                    last_error = exc
            if book is None:
                raise last_error or RuntimeError('depth unavailable')

            bids = book.get('bids') or []
            asks = book.get('asks') or []
            self._send(200, {
                'bids': bids[:limit],
                'asks': asks[:limit],
                'source': source,
                'symbol': symbol,
            })
        except Exception as exc:
            self._send(502, {'error': f'Order book no disponible: {exc}'})

    def _send(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'public, max-age=2')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
