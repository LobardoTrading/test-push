"""Walk-forward backtest of the short signal on closed candles.

Returns one compact bar per closed candle. The browser replays entries
with and without LearningEngine. This file does not place orders.
"""

from http.server import BaseHTTPRequestHandler
import json
import ssl
import sys
import urllib.request
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# Vercel runs this file with sys.path at the project root, not api/.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from analyze import INTERVAL_MS, build_signal

HOSTS = [
    ('fapi.binance.com', '/fapi/v1/klines', 'futures'),
    ('data-api.binance.vision', '/api/v3/klines', 'spot'),
    ('api.binance.com', '/api/v3/klines', 'spot'),
]
INTERVALS = set(INTERVAL_MS)


def _fetch_klines(symbol, interval, limit):
    ctx = ssl.create_default_context()
    last = None
    path = f'?symbol={symbol}USDT&interval={interval}&limit={limit}'
    for host, prefix, source in HOSTS:
        url = f'https://{host}{prefix}{path}'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=20, context=ctx) as resp:
                data = json.loads(resp.read().decode())
            if isinstance(data, list) and data:
                return data, source
        except Exception as exc:
            last = exc
    raise last or RuntimeError('sin klines')


def _bars(symbol, interval, limit):
    raw, source = _fetch_klines(symbol, interval, limit)
    dur = INTERVAL_MS[interval]
    # Drop a still-forming tail so the last bar is closed.
    if raw and int(raw[-1][0]) + dur > int(__import__('time').time() * 1000):
        raw = raw[:-1]
    start = 90
    bars = []
    for i in range(start, len(raw)):
        window = raw[max(0, i - 90):i + 1]
        close = float(window[-1][4])
        prev = float(window[0][4]) if window else close
        change = ((close - prev) / prev * 100) if prev else 0.0
        now_ms = int(window[-1][0]) + dur + 1
        signal = build_signal(
            symbol, 'SHORT', window, interval,
            change, 0.0, 20, None, now_ms, source,
        )
        if signal.get('error'):
            continue
        k = raw[i]
        bars.append({
            't': int(k[0]),
            'o': float(k[1]),
            'h': float(k[2]),
            'l': float(k[3]),
            'c': float(k[4]),
            'decision': signal.get('decision'),
            'confidence': signal.get('confidence'),
            'tp': signal.get('tp'),
            'sl': signal.get('sl'),
            'rsi': signal.get('rsi'),
            'ema_down': bool(signal.get('ema_down')),
            'short_filter': signal.get('short_filter'),
        })
    return {
        'symbol': symbol,
        'interval': interval,
        'source': source,
        'bars': bars,
        'assumptions': {
            'side': 'SHORT',
            'fill': 'apertura de la vela siguiente',
            'fee_per_side': 0.0005,
            'slippage_per_side': 0.0002,
            'max_hold_bars': 16,
            'same_bar': 'si toca TP y SL, cuenta el SL',
            'warmup': 'los primeros 40% de velas entrenan al aprendizaje y no entran en las métricas',
            'macro': 'el bot macro ve el cambio del propio par en la ventana, no un feed de ETH aparte',
            'funding': 'el histórico público de funding no entra en este backtest',
            'learning': 'el filtro con aprendizaje es LearningEngine del navegador, no un ajuste nuevo',
        },
    }


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            query = parse_qs(urlparse(self.path).query)
            symbol = query.get('symbol', ['BTC'])[0].upper().replace('USDT', '')
            interval = query.get('interval', ['15m'])[0]
            try:
                limit = int(query.get('limit', ['360'])[0])
            except (TypeError, ValueError):
                limit = 360
            limit = min(500, max(150, limit))
            if interval not in INTERVALS or not symbol.isalnum() or len(symbol) > 20:
                self._send(400, {'error': 'Par o intervalo inválido'})
                return
            self._send(200, _bars(symbol, interval, limit))
        except Exception as exc:
            self._send(502, {'error': f'Backtest no disponible: {exc}'})

    def _send(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'private, max-age=60')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
