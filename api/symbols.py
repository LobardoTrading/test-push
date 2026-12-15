from http.server import BaseHTTPRequestHandler
import json
import time
import urllib.request
import ssl
from urllib.parse import urlparse, parse_qs

# Binance Futures first, then spot, then the public vision mirror.
# fapi.binance.com and api.binance.com answer 451 in some regions.
TICKER_HOSTS = [
    ("fapi.binance.com", "/fapi/v1/ticker/24hr", "futures"),
    ("api.binance.com", "/api/v3/ticker/24hr", "spot"),
    ("data-api.binance.vision", "/api/v3/ticker/24hr", "spot"),
]
INFO_HOSTS = [
    ("fapi.binance.com", "/fapi/v1/exchangeInfo"),
    ("api.binance.com", "/api/v3/exchangeInfo"),
    ("data-api.binance.vision", "/api/v3/exchangeInfo"),
]


def _fetch(host, path, ctx, timeout=10):
    url = f"https://{host}{path}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    resp = urllib.request.urlopen(req, timeout=timeout, context=ctx)
    return json.loads(resp.read().decode())


_KEEP_1000 = {
    '1000PEPE', '1000SHIB', '1000FLOKI', '1000BONK', '1000SATS',
    '1000LUNC', '1000XEC', '1000RATS',
}


def _skip_leveraged(base):
    """Drop BTCUP / ETHDOWN style contracts. Keep names that merely contain UP (JUP)."""
    if base in _KEEP_1000:
        return False
    if '1000' in base or 'HALF' in base:
        return True
    for tag in ('DOWN', 'BULL', 'BEAR', 'UP'):
        if base.endswith(tag) and len(base) > len(tag) + 2:
            return True
    return False


# Listing dates change rarely. Cache avoids re-downloading exchangeInfo.
_ONBOARD_CACHE = {'ts': 0, 'map': {}}


def _onboard_dates(ctx):
    now = time.time()
    if _ONBOARD_CACHE['map'] and now - _ONBOARD_CACHE['ts'] < 600:
        return _ONBOARD_CACHE['map']
    info = None
    for host, path in INFO_HOSTS:
        try:
            info = _fetch(host, path, ctx, timeout=15)
            break
        except Exception:
            continue
    if not info:
        return _ONBOARD_CACHE['map']
    listing = {}
    for row in info.get('symbols') or []:
        if row.get('quoteAsset') != 'USDT':
            continue
        if row.get('contractType') not in (None, 'PERPETUAL'):
            continue
        base = row.get('baseAsset') or row.get('symbol', '').replace('USDT', '')
        if base:
            listing[base] = row.get('onboardDate') or 0
    _ONBOARD_CACHE['ts'] = now
    _ONBOARD_CACHE['map'] = listing
    return listing


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        try:
            ctx = ssl.create_default_context()
            query = parse_qs(urlparse(self.path).query)
            mode = query.get('mode', ['all'])[0]  # all | top_movers | search
            search = query.get('q', [''])[0].upper()
            listings = {} if mode == 'top_movers' else _onboard_dates(ctx)

            # 24h ticker: futures, then spot mirrors
            tickers = None
            source = 'spot'
            last_error = None
            for host, path, kind in TICKER_HOSTS:
                try:
                    tickers = _fetch(host, path, ctx)
                    source = kind
                    break
                except Exception as exc:
                    last_error = exc
            if tickers is None:
                raise last_error or RuntimeError('ticker unavailable')

            # Filter USDT pairs only
            usdt_pairs = []
            for t in tickers:
                sym = t.get('symbol', '')
                if not sym.endswith('USDT'):
                    continue
                base = sym.replace('USDT', '')
                # Skip leveraged tokens (BTCUP) without dropping names like JUP.
                if _skip_leveraged(base):
                    continue

                price = float(t.get('lastPrice', 0))
                if price <= 0:
                    continue

                change = float(t.get('priceChangePercent', 0))
                volume = float(t.get('quoteVolume', 0))
                high = float(t.get('highPrice', 0))
                low = float(t.get('lowPrice', 0))

                # Volatility = (high - low) / low * 100
                volatility = ((high - low) / low * 100) if low > 0 else 0

                usdt_pairs.append({
                    'symbol': base,
                    'pair': sym,
                    'price': price,
                    'change': round(change, 2),
                    'volume': round(volume, 0),
                    'high': high,
                    'low': low,
                    'volatility': round(volatility, 2),
                    'onboardDate': listings.get(base, 0),
                    'source': source,
                })

            # Apply filters
            if search:
                usdt_pairs = [p for p in usdt_pairs if search in p['symbol']]

            if mode == 'top_movers':
                # Top gainers + top losers + highest volume + highest volatility
                by_change_up = sorted(usdt_pairs, key=lambda x: x['change'], reverse=True)[:15]
                by_change_down = sorted(usdt_pairs, key=lambda x: x['change'])[:15]
                by_volume = sorted(usdt_pairs, key=lambda x: x['volume'], reverse=True)[:15]
                by_volatility = sorted(usdt_pairs, key=lambda x: x['volatility'], reverse=True)[:15]

                result = {
                    'top_gainers': by_change_up,
                    'top_losers': by_change_down,
                    'top_volume': by_volume,
                    'top_volatile': by_volatility,
                    'total': len(usdt_pairs),
                }
            else:
                # Sort by volume descending (most liquid first)
                usdt_pairs.sort(key=lambda x: x['volume'], reverse=True)
                result = {
                    'symbols': usdt_pairs,
                    'total': len(usdt_pairs),
                }

            self._send_json(200, result)

        except Exception as e:
            self._send_json(500, {'error': str(e)})

    def _send_json(self, status, data):
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Cache-Control', 'public, max-age=10')
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())
