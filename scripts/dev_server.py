#!/usr/bin/env python3
"""Local stand-in for `vercel dev`.

Serves public/ at / and dispatches /api/* to the Python handlers in api/.
/api/sentiment mirrors api/sentiment.js (Vercel runs that file on Node).

    python3 scripts/dev_server.py
"""

import json
import os
import sys
import ssl
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PUBLIC = os.path.join(ROOT, 'public')
sys.path.insert(0, os.path.join(ROOT, 'api'))

import analyze  # noqa: E402
import coin  # noqa: E402
import backtest  # noqa: E402
import depth  # noqa: E402
import klines  # noqa: E402
import learning  # noqa: E402
import prices  # noqa: E402
import symbols  # noqa: E402

GET_ROUTES = {
    '/api/prices': prices,
    '/api/coin': coin,
    '/api/backtest': backtest,
    '/api/klines': klines,
    '/api/symbols': symbols,
    '/api/depth': depth,
    '/api/learning': learning,
}
POST_ROUTES = {
    '/api/analyze': analyze,
    '/api/learning': learning,
}

MIME = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.ico': 'image/x-icon',
}


def _get(url, timeout=8):
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    ctx = ssl.create_default_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return json.loads(resp.read().decode())


def sentiment_payload():
    """Same three free sources as api/sentiment.js."""
    fear = None
    global_data = None
    trending = None
    try:
        data = _get('https://api.alternative.me/fng/?limit=7&format=json')
        rows = (data or {}).get('data') or []
        if rows:
            today = int(rows[0].get('value') or 50)
            yesterday = int(rows[1].get('value') or 50) if len(rows) > 1 else today
            week = int(rows[6].get('value') or 50) if len(rows) > 6 else today
            fear = {
                'value': today,
                'label': rows[0].get('value_classification'),
                'yesterday': yesterday,
                'weekAgo': week,
                'trend1d': today - yesterday,
                'trend7d': today - week,
                'history': [{
                    'value': int(d.get('value') or 0),
                    'label': d.get('value_classification'),
                    'timestamp': d.get('timestamp'),
                } for d in rows],
            }
    except Exception as exc:
        fear = {'error': str(exc)}
    try:
        data = _get('https://api.coingecko.com/api/v3/global')
        d = (data or {}).get('data') or {}
        if d:
            global_data = {
                'totalMarketCap': (d.get('total_market_cap') or {}).get('usd') or 0,
                'totalVolume24h': (d.get('total_volume') or {}).get('usd') or 0,
                'btcDominance': (d.get('market_cap_percentage') or {}).get('btc') or 0,
                'ethDominance': (d.get('market_cap_percentage') or {}).get('eth') or 0,
                'marketCapChange24h': d.get('market_cap_change_percentage_24h_usd') or 0,
                'activeCryptos': d.get('active_cryptocurrencies') or 0,
                'markets': d.get('markets') or 0,
            }
    except Exception as exc:
        global_data = {'error': str(exc)}
    try:
        data = _get('https://api.coingecko.com/api/v3/search/trending')
        coins = (data or {}).get('coins') or []
        trending = [{
            'name': (c.get('item') or {}).get('name') or '?',
            'symbol': ((c.get('item') or {}).get('symbol') or '?').upper(),
            'rank': (c.get('item') or {}).get('market_cap_rank'),
            'score': (c.get('item') or {}).get('score') or 0,
        } for c in coins[:7]]
    except Exception as exc:
        trending = {'error': str(exc)}
    return {'fearGreed': fear, 'global': global_data, 'trending': trending}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        sys.stderr.write('%s - %s\n' % (self.address_string(), fmt % args))

    def _send(self, status, data):
        """learning.py and depth.py use this name; the other handlers use _send_json."""
        self._send_json(status, data)

    def _send_json(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path
        if path == '/api/sentiment':
            try:
                self._send_json(200, sentiment_payload())
            except Exception as exc:
                self._send_json(500, {'error': str(exc)})
            return
        mod = GET_ROUTES.get(path)
        if mod:
            mod.handler.do_GET(self)
            return
        if path.startswith('/api/'):
            self._send_json(404, {'error': 'not found'})
            return
        self._static(path)

    def do_POST(self):
        path = urlparse(self.path).path
        mod = POST_ROUTES.get(path)
        if mod:
            mod.handler.do_POST(self)
            return
        self._send_json(404, {'error': 'not found'})

    def _static(self, path):
        rel = unquote(path).lstrip('/') or 'index.html'
        safe = os.path.normpath(rel)
        if safe.startswith('..') or safe.startswith('/'):
            self.send_error(403)
            return
        full = os.path.join(PUBLIC, safe)
        if os.path.isdir(full):
            full = os.path.join(full, 'index.html')
        if not os.path.isfile(full):
            self.send_error(404)
            return
        ext = os.path.splitext(full)[1].lower()
        data = open(full, 'rb').read()
        self.send_response(200)
        self.send_header('Content-Type', MIME.get(ext, 'application/octet-stream'))
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(data)


def main():
    port = int(os.environ.get('PORT', '3000'))
    server = ThreadingHTTPServer(('0.0.0.0', port), Handler)
    print(f'TheRealShortShady local server http://127.0.0.1:{port}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
