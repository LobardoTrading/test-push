from http.server import BaseHTTPRequestHandler
import json
import urllib.request
import ssl

# Leveraged token suffixes (BTCUP, ETHDOWN). Substring checks would drop JUP.
_KEEP_1000 = {
    '1000PEPE', '1000SHIB', '1000FLOKI', '1000BONK', '1000SATS',
    '1000LUNC', '1000XEC', '1000RATS',
}


def _skip_base(base):
    if base in _KEEP_1000:
        return False
    if '1000' in base or 'HALF' in base:
        return True
    for tag in ('DOWN', 'BULL', 'BEAR', 'UP'):
        if base.endswith(tag) and len(base) > len(tag) + 2:
            return True
    return False

# Binance FUTURES endpoints (USD-M)
FUTURES_HOSTS = [
    "fapi.binance.com",
]

# Fallback: Spot API (si Futures falla)
SPOT_HOSTS = [
    "api.binance.com",
    "api1.binance.com",
    "api2.binance.com",
    "api3.binance.com",
    "api4.binance.com",
    "data-api.binance.vision",
]


def _fetch_with_fallback(hosts, path, ctx, timeout=10):
    """Intenta múltiples hosts de Binance hasta que uno responda"""
    last_error = None
    for host in hosts:
        try:
            url = f"https://{host}{path}"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            resp = urllib.request.urlopen(req, timeout=timeout, context=ctx)
            return json.loads(resp.read().decode())
        except Exception as e:
            last_error = e
            continue
    raise last_error


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            ctx = ssl.create_default_context()

            # Intentar Futures API primero, fallback a Spot
            try:
                data = _fetch_with_fallback(
                    FUTURES_HOSTS, "/fapi/v1/ticker/24hr", ctx
                )
                source = 'futures'
            except Exception:
                data = _fetch_with_fallback(
                    SPOT_HOSTS, "/api/v3/ticker/24hr", ctx
                )
                source = 'spot'

            result = {}
            for t in data:
                sym = t.get('symbol') or ''
                if not sym.endswith('USDT'):
                    continue
                base = sym[:-4]
                if not base or _skip_base(base):
                    continue
                price = float(t.get('lastPrice') or 0)
                if price <= 0:
                    continue
                result[base] = {
                    'price': price,
                    'change': float(t.get('priceChangePercent') or 0),
                    'volume': float(t.get('quoteVolume') or 0),
                    'high24h': float(t.get('highPrice') or 0),
                    'low24h': float(t.get('lowPrice') or 0),
                    'source': source,
                }

            self._send_json(200, result)

        except urllib.error.URLError as e:
            self._send_json(502, {'error': f'Binance no responde: {str(e)}'})
        except json.JSONDecodeError:
            self._send_json(502, {'error': 'Respuesta inválida de Binance'})
        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _send_json(self, status, data):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'public, max-age=3')
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())
