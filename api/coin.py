"""Public futures context for one USDT-M pair. No invented numbers."""

from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlparse
import json
import ssl
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

FUTURES_HOSTS = [
    'fapi.binance.com',
    'fapi1.binance.com',
    'fapi2.binance.com',
    'fapi3.binance.com',
]
SPOT_HOSTS = [
    'data-api.binance.vision',
    'api.binance.com',
    'api1.binance.com',
]


def _now():
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _get(hosts, path, timeout=4):
    ctx = ssl.create_default_context()
    last = None
    for host in hosts:
        url = f'https://{host}{path}'
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
                return json.loads(resp.read().decode()), host
        except Exception as exc:
            last = exc
    raise last or RuntimeError('sin host')


def _field(value, source, reason=None):
    missing = value is None
    return {
        'value': value,
        'source': source,
        'time': _now(),
        'missing': missing,
        'reason': None if not missing else (reason or 'sin respuesta'),
    }


def _closed_ohlc(rows):
    if not isinstance(rows, list) or len(rows) < 2:
        return None
    # Drop the forming candle. Binance returns the open candle last.
    k = rows[-2]
    try:
        return {
            'open': float(k[1]), 'high': float(k[2]), 'low': float(k[3]),
            'close': float(k[4]), 'volume': float(k[5]), 'openTime': int(k[0]),
        }
    except (TypeError, ValueError, IndexError):
        return None


def _corr(a, b):
    n = min(len(a), len(b))
    if n < 20:
        return None
    a, b = a[-n:], b[-n:]
    ma = sum(a) / n
    mb = sum(b) / n
    va = sum((x - ma) ** 2 for x in a)
    vb = sum((y - mb) ** 2 for y in b)
    if va <= 0 or vb <= 0:
        return None
    cov = sum((a[i] - ma) * (b[i] - mb) for i in range(n))
    return cov / (va ** 0.5 * vb ** 0.5)


def _returns(rows):
    closes = []
    for k in rows or []:
        try:
            closes.append(float(k[4]))
        except (TypeError, ValueError, IndexError):
            continue
    if len(closes) > 1:
        closes = closes[:-1]
    out = []
    for i in range(1, len(closes)):
        if closes[i - 1]:
            out.append((closes[i] - closes[i - 1]) / closes[i - 1])
    return out


def snapshot(symbol):
    symbol = (symbol or 'BTC').upper().replace('USDT', '')
    pair = symbol + 'USDT'
    stamp = _now()
    jobs = {}

    def run(key, hosts, path):
        try:
            data, host = _get(hosts, path)
            return key, data, host, None
        except Exception as exc:
            return key, None, None, str(exc)[:180]

    specs = {
        'premium': (FUTURES_HOSTS, f'/fapi/v1/premiumIndex?symbol={pair}'),
        'ticker': (FUTURES_HOSTS, f'/fapi/v1/ticker/24hr?symbol={pair}'),
        'oi': (FUTURES_HOSTS, f'/fapi/v1/openInterest?symbol={pair}'),
        'oiHist': (FUTURES_HOSTS, f'/futures/data/openInterestHist?symbol={pair}&period=1h&limit=2'),
        'global': (FUTURES_HOSTS, f'/futures/data/globalLongShortAccountRatio?symbol={pair}&period=1h&limit=1'),
        'topAcc': (FUTURES_HOSTS, f'/futures/data/topLongShortAccountRatio?symbol={pair}&period=1h&limit=1'),
        'topPos': (FUTURES_HOSTS, f'/futures/data/topLongShortPositionRatio?symbol={pair}&period=1h&limit=1'),
        'liq': (FUTURES_HOSTS, f'/fapi/v1/allForceOrders?symbol={pair}&limit=20'),
        'depth': (FUTURES_HOSTS, f'/fapi/v1/depth?symbol={pair}&limit=20'),
        'k15': (FUTURES_HOSTS, f'/fapi/v1/klines?symbol={pair}&interval=15m&limit=3'),
        'k1h': (FUTURES_HOSTS, f'/fapi/v1/klines?symbol={pair}&interval=1h&limit=3'),
        'k4h': (FUTURES_HOSTS, f'/fapi/v1/klines?symbol={pair}&interval=4h&limit=3'),
        'k1d': (FUTURES_HOSTS, f'/fapi/v1/klines?symbol={pair}&interval=1d&limit=3'),
        'btc': (FUTURES_HOSTS, '/fapi/v1/klines?symbol=BTCUSDT&interval=1h&limit=48'),
        'self1h': (FUTURES_HOSTS, f'/fapi/v1/klines?symbol={pair}&interval=1h&limit=48'),
    }
    raw = {}
    err = {}
    host = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(run, k, h, p) for k, (h, p) in specs.items()]
        for fut in as_completed(futs):
            key, data, used, error = fut.result()
            raw[key] = data
            err[key] = error
            host[key] = used

    if raw.get('ticker') is None:
        try:
            data, used = _get(SPOT_HOSTS, f'/api/v3/ticker/24hr?symbol={pair}', timeout=4)
            raw['ticker'] = data
            host['ticker'] = used
            err['ticker'] = None
        except Exception as exc:
            err['ticker'] = str(exc)[:180]

    ticker = raw.get('ticker') if isinstance(raw.get('ticker'), dict) else {}
    premium = raw.get('premium') if isinstance(raw.get('premium'), dict) else {}

    def num(source, key):
        try:
            return float(source[key])
        except (TypeError, ValueError, KeyError):
            return None

    price = num(ticker, 'lastPrice')
    change = num(ticker, 'priceChangePercent')
    volume = num(ticker, 'quoteVolume')
    mark = num(premium, 'markPrice')
    index = num(premium, 'indexPrice')
    funding = num(premium, 'lastFundingRate')
    nxt = premium.get('nextFundingTime')
    try:
        nxt = int(nxt) if nxt is not None else None
    except (TypeError, ValueError):
        nxt = None

    oi_now = None
    if isinstance(raw.get('oi'), dict):
        oi_now = num(raw['oi'], 'openInterest')
    oi_change = None
    hist = raw.get('oiHist') if isinstance(raw.get('oiHist'), list) else []
    if len(hist) >= 2:
        try:
            prev = float(hist[-2].get('sumOpenInterest'))
            last = float(hist[-1].get('sumOpenInterest'))
            if prev:
                oi_change = (last - prev) / prev * 100
                if oi_now is None:
                    oi_now = last
        except (TypeError, ValueError, AttributeError):
            oi_change = None

    def ratio(key, field='longShortRatio'):
        rows = raw.get(key)
        if isinstance(rows, list) and rows:
            try:
                return float(rows[-1].get(field))
            except (TypeError, ValueError, AttributeError):
                return None
        return None

    bids = asks = None
    book = raw.get('depth') if isinstance(raw.get('depth'), dict) else None
    if book:
        try:
            bids = sum(float(p) * float(q) for p, q in book.get('bids') or [])
            asks = sum(float(p) * float(q) for p, q in book.get('asks') or [])
        except (TypeError, ValueError):
            bids = asks = None
    imbalance = None
    if bids is not None and asks is not None and (bids + asks) > 0:
        imbalance = (bids - asks) / (bids + asks)

    basis_index = ((mark - index) / index * 100) if mark and index else None
    basis_last = ((mark - price) / price * 100) if mark and price else None

    ohlc = {}
    for label, key in (('15m', 'k15'), ('1h', 'k1h'), ('4h', 'k4h'), ('1d', 'k1d')):
        candle = _closed_ohlc(raw.get(key))
        src = f'https://{host.get(key)}/fapi/v1/klines' if host.get(key) else None
        ohlc[label] = _field(candle, src, err.get(key) or 'sin vela cerrada')

    corr = None
    if symbol == 'BTC':
        corr = 1.0
    else:
        corr = _corr(_returns(raw.get('self1h')), _returns(raw.get('btc')))

    liq_rows = raw.get('liq') if isinstance(raw.get('liq'), list) else None
    liq_reason = 'Binance no publica liquidaciones recientes sin clave.'
    if err.get('liq'):
        liq_reason = 'Binance no publica liquidaciones recientes sin clave.'
    if liq_rows is not None:
        liq_value = []
        for row in liq_rows[:8]:
            if not isinstance(row, dict):
                continue
            try:
                liq_value.append({
                    'side': row.get('side'),
                    'price': float(row.get('price')),
                    'qty': float(row.get('origQty') or row.get('executedQty') or 0),
                    'time': int(row.get('time') or 0),
                })
            except (TypeError, ValueError):
                continue
        liq_field = _field(liq_value, f'https://{host.get("liq")}/fapi/v1/allForceOrders' if host.get('liq') else None)
    else:
        liq_field = _field(None, None, liq_reason)

    src_ticker = f'https://{host.get("ticker")}' if host.get('ticker') else None
    src_prem = f'https://{host.get("premium")}/fapi/v1/premiumIndex' if host.get('premium') else None

    return {
        'symbol': symbol,
        'time': stamp,
        'price': _field(price, src_ticker, err.get('ticker')),
        'change24h': _field(change, src_ticker, err.get('ticker')),
        'volumeQuote': _field(volume, src_ticker, err.get('ticker')),
        'fundingRate': _field(funding, src_prem, err.get('premium')),
        'nextFundingTime': _field(nxt, src_prem, err.get('premium')),
        'markPrice': _field(mark, src_prem, err.get('premium')),
        'indexPrice': _field(index, src_prem, err.get('premium')),
        'basisIndexPct': _field(basis_index, src_prem, err.get('premium') or 'faltan mark o index'),
        'basisLastPct': _field(basis_last, src_prem, err.get('premium') or 'faltan mark o último'),
        'openInterest': _field(oi_now, f'https://{host.get("oi")}/fapi/v1/openInterest' if host.get('oi') else None, err.get('oi')),
        'openInterestChangePct': _field(oi_change, 'fapi /futures/data/openInterestHist 1h', err.get('oiHist') or 'hacen falta dos lecturas'),
        'globalLongShort': _field(ratio('global'), 'fapi /futures/data/globalLongShortAccountRatio', err.get('global')),
        'topTraderAccounts': _field(ratio('topAcc'), 'fapi /futures/data/topLongShortAccountRatio', err.get('topAcc')),
        'topTraderPositions': _field(ratio('topPos'), 'fapi /futures/data/topLongShortPositionRatio', err.get('topPos')),
        'liquidations': liq_field,
        'bookImbalance': _field(imbalance, f'https://{host.get("depth")}/fapi/v1/depth' if host.get('depth') else None, err.get('depth')),
        'ohlc': ohlc,
        'btcCorrelation1h': _field(
            None if corr is None else round(corr, 3),
            'velas 1h cerradas, futuros' if symbol != 'BTC' else 'el propio BTC',
            None if corr is not None else (err.get('btc') or err.get('self1h') or 'menos de 20 retornos'),
        ),
    }


def short_sentence(snap):
    """A note for the short. Does not change the closed-candle decision."""
    if not isinstance(snap, dict):
        return None
    funding = (snap.get('fundingRate') or {}).get('value')
    ratio = (snap.get('globalLongShort') or {}).get('value')
    if funding is None or ratio is None:
        return None
    if ratio >= 1.15 and funding > 0:
        return 'Hay más cuentas en largo y el funding es positivo: el posicionamiento acompaña al corto.'
    if ratio <= 0.85 and funding < 0:
        return 'Hay más cuentas en corto y el funding es negativo: el corto está más cargado.'
    return None


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        symbol = (parse_qs(urlparse(self.path).query).get('symbol') or ['BTC'])[0]
        try:
            data = snapshot(symbol)
            note = short_sentence(data)
            if note:
                data['shortNote'] = note
            self._send(200, data)
        except Exception as exc:
            self._send(200, {'symbol': symbol, 'error': str(exc)[:180]})

    def _send(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(raw)
