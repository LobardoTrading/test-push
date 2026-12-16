#!/usr/bin/env python3
"""Walk-forward training of the short analysts on Binance public archives.

Uses data.binance.vision (USDT-M): klines, mark, index, premium, funding,
metrics and book depth. Each feature is the last value published at or
before the candle close. The first 60% of each series trains. The last
40% is only for measurement.

  python3 scripts/train_backtest.py --self-check
  python3 scripts/train_backtest.py

Nothing here sends a live order.
"""

import argparse
import bisect
import csv
import io
import json
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from urllib.request import Request, urlopen

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, 'api'))

import analyze  # noqa: E402
import paper_engine  # noqa: E402

SYMBOLS = [
    'BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'DOT',
    'LTC', 'BCH', 'ATOM', 'UNI', 'NEAR', 'APT', 'FIL', 'ARB', 'OP', 'SUI',
]
MONTHS = [
    '2026-01', '2026-02', '2026-03', '2026-04', '2026-05', '2026-06',
    '2026-07', '2026-08', '2026-09', '2026-10', '2026-11',
]
CACHE = os.environ.get('TRAIN_CACHE', '/tmp/bn-vision')
OUT = os.path.join(ROOT, 'data', 'training', 'latest_summary.json')
PUBLIC_OUT = os.path.join(ROOT, 'public', 'data', 'agent-training.json')
FEE = paper_engine.FEE
SLIP = paper_engine.SLIP
HORIZON = 8

# Fixed before looking at the test window.
REWEIGHT_MIN_CASES = 80
ADD_DATA_MIN_HIT = 0.55


def _get(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=40) as resp:
        return resp.read()


def _zip_text(url):
    os.makedirs(CACHE, exist_ok=True)
    # book, metrics and funding zips already have unique names.
    # kline kinds share a filename, so keep the folder in the cache key.
    if any(part in url for part in ('/bookDepth/', '/metrics/', '/fundingRate/')):
        name = url.rstrip('/').split('/')[-1]
    else:
        name = url.split('/monthly/')[-1].replace('/', '_')
    path = os.path.join(CACHE, name)
    if not os.path.exists(path) or os.path.getsize(path) < 50:
        try:
            blob = _get(url)
        except Exception as exc:
            return None, str(exc)[:140]
        with open(path, 'wb') as handle:
            handle.write(blob)
    try:
        with zipfile.ZipFile(path) as zf:
            text = zf.read(zf.namelist()[0]).decode('utf-8', errors='replace')
    except Exception as exc:
        return None, str(exc)[:140]
    return text, None


def _rows(url):
    text, err = _zip_text(url)
    if not text:
        return [], err
    out = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0] or row[0][0].isalpha():
            continue
        out.append(row)
    return out, err


def _days():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    end = datetime(2026, 11, 30, tzinfo=timezone.utc)
    cur = start
    while cur <= end:
        yield cur.strftime('%Y-%m-%d')
        cur += timedelta(days=1)


def _ms_date(text):
    # '2026-06-01 03:15:00' or epoch millis
    if text.isdigit() or (text and text[0] == '-' and text[1:].replace('.', '', 1).isdigit()):
        return int(float(text))
    if ' ' in text or 'T' in text:
        raw = text.replace('T', ' ')[:19]
        dt = datetime.strptime(raw, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
        return int(dt.timestamp() * 1000)
    return int(float(text))


def load_klines(symbol, interval, kind):
    """kind: klines, markPriceKlines, indexPriceKlines, premiumIndexKlines."""
    pair = symbol + 'USDT'
    bars = []
    missing = []
    for month in MONTHS:
        url = (
            f'https://data.binance.vision/data/futures/um/monthly/{kind}/'
            f'{pair}/{interval}/{pair}-{interval}-{month}.zip'
        )
        rows, err = _rows(url)
        if not rows:
            missing.append(month)
            continue
        for row in rows:
            try:
                bars.append({
                    't': int(float(row[0])),
                    'o': float(row[1]), 'h': float(row[2]),
                    'l': float(row[3]), 'c': float(row[4]),
                    'v': float(row[5]) if len(row) > 5 else 0.0,
                })
            except (ValueError, IndexError):
                continue
    bars.sort(key=lambda b: b['t'])
    dedup, seen = [], set()
    for bar in bars:
        if bar['t'] in seen:
            continue
        seen.add(bar['t'])
        dedup.append(bar)
    return dedup, missing


def load_funding(symbol):
    pair = symbol + 'USDT'
    points = []
    missing = []
    for month in MONTHS:
        url = (
            'https://data.binance.vision/data/futures/um/monthly/fundingRate/'
            f'{pair}/{pair}-fundingRate-{month}.zip'
        )
        rows, err = _rows(url)
        if not rows:
            missing.append(month)
            continue
        for row in rows:
            try:
                points.append((_ms_date(row[0]), float(row[2])))
            except (ValueError, IndexError):
                continue
    points.sort()
    return points, missing


def load_metrics(symbol):
    pair = symbol + 'USDT'
    times, oi, global_ls, top_acc, top_pos, taker = [], [], [], [], [], []
    missing = 0
    days = list(_days())
    # Header: create_time,symbol,sum_open_interest,sum_open_interest_value,
    # count_toptrader_long_short_ratio,sum_toptrader_long_short_ratio,
    # count_long_short_ratio,sum_taker_long_short_vol_ratio
    found = []

    def one(day):
        url = (
            'https://data.binance.vision/data/futures/um/daily/metrics/'
            f'{pair}/{pair}-metrics-{day}.zip'
        )
        return _rows(url)

    parsed = []
    with ThreadPoolExecutor(max_workers=16) as pool:
        for rows, err in pool.map(one, days):
            if not rows:
                missing += 1
                continue
            parsed.append(rows)
    for rows in parsed:
        for row in rows:
            try:
                found.append((
                    _ms_date(row[0]),
                    float(row[2]),
                    float(row[6]),
                    float(row[4]),
                    float(row[5]),
                    float(row[7]),
                ))
            except (ValueError, IndexError):
                continue
    found.sort()
    for item in found:
        times.append(item[0])
        oi.append(item[1])
        global_ls.append(item[2])
        top_acc.append(item[3])
        top_pos.append(item[4])
        taker.append(item[5])
    return {
        't': times, 'oi': oi, 'global': global_ls,
        'topAcc': top_acc, 'topPos': top_pos, 'taker': taker,
        'missingDays': missing, 'days': len(days),
    }


def load_book(symbol):
    pair = symbol + 'USDT'
    times, imb = [], []
    missing = 0
    days = list(_days())

    def one(day):
        url = (
            'https://data.binance.vision/data/futures/um/daily/bookDepth/'
            f'{pair}/{pair}-bookDepth-{day}.zip'
        )
        rows, err = _rows(url)
        snaps = {}
        if not rows:
            return day, None
        for row in rows:
            try:
                ts = _ms_date(row[0])
                pct = float(row[1])
                notional = float(row[3])
            except (ValueError, IndexError):
                continue
            bid, ask = snaps.get(ts, (0.0, 0.0))
            if pct < 0:
                bid += notional
            elif pct > 0:
                ask += notional
            snaps[ts] = (bid, ask)
        series = []
        for ts in sorted(snaps):
            bid, ask = snaps[ts]
            total = bid + ask
            if total <= 0:
                continue
            series.append((ts, (bid - ask) / total))
        return day, series

    with ThreadPoolExecutor(max_workers=12) as pool:
        for day, series in pool.map(one, days):
            if not series:
                missing += 1
                continue
            for ts, value in series:
                times.append(ts)
                imb.append(value)
    order = sorted(range(len(times)), key=lambda i: times[i])
    times = [times[i] for i in order]
    imb = [imb[i] for i in order]
    return {'t': times, 'imb': imb, 'missingDays': missing, 'days': len(days)}


def asof(times, values, ts):
    if not times:
        return None
    i = bisect.bisect_right(times, ts) - 1
    if i < 0:
        return None
    return values[i]


def coverage(bars, step, present_times, label):
    if not bars:
        return {'source': label, 'from': None, 'to': None, 'missingPct': 100, 'bars': 0}
    start, end = bars[0]['t'], bars[-1]['t']
    expected = max(1, int((end - start) / step) + 1)
    if present_times is None:
        present = len(bars)
    else:
        present = 0
        for bar in bars:
            close = bar['t'] + step
            if asof(present_times, present_times, close) is not None:
                present += 1
    missing = max(0, expected - (len(bars) if present_times is None else present))
    # For candle series, missing is gaps versus a regular grid.
    if present_times is None:
        missing_pct = max(0.0, (expected - len(bars)) / expected * 100)
        present = len(bars)
    else:
        missing_pct = 0.0 if not bars else (1 - present / len(bars)) * 100
    return {
        'source': label,
        'from': datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat(),
        'to': datetime.fromtimestamp(end / 1000, timezone.utc).date().isoformat(),
        'bars': len(bars),
        'covered': present,
        'missingPct': round(missing_pct, 1),
    }


def forward_short(bars, i):
    """Short from the next bar open to 8 bars later. No future in the signal."""
    if i + HORIZON >= len(bars):
        return None
    entry = bars[i + 1]['o'] * (1 - SLIP)
    if entry <= 0:
        return None
    liq = entry * (1 + paper_engine.LIQ_MOVE)
    exit_price = None
    for j in range(i + 1, i + HORIZON + 1):
        if bars[j]['h'] >= liq:
            exit_price = liq * (1 + SLIP)
            break
    if exit_price is None:
        exit_price = bars[i + HORIZON]['c'] * (1 + SLIP)
    return (entry - exit_price) / entry - FEE * 2


def combine(bots, disabled=None, weights=None, drop_critical=None):
    rows = []
    for bot in bots:
        if not bot or bot.get('name') == disabled:
            continue
        row = dict(bot)
        if weights and bot['name'] in weights:
            row['weight'] = weights[bot['name']]
        if drop_critical and bot['name'] == drop_critical:
            row['critical'] = False
        rows.append(row)
    if not rows:
        return 'WAIT', 0
    critical = [r for r in rows if r.get('critical') and r.get('signal') == 'RED']
    if len(critical) >= 2 or (len(critical) == 1 and critical[0].get('score') == 0):
        return 'CANCEL', 0
    greens = sum(1 for r in rows if r.get('signal') == 'GREEN')
    reds = sum(1 for r in rows if r.get('signal') == 'RED')
    total_w = sum(r.get('weight') or 1 for r in rows) or 1
    confidence = int(sum((r.get('score') or 0) / 100 * (r.get('weight') or 1) for r in rows) / total_w * 100)
    if greens >= 5 and reds == 0 and confidence >= 70:
        return 'ENTER', confidence
    if greens >= 4 and reds == 0 and confidence >= 60:
        return 'ENTER', confidence
    if greens >= 3 and reds <= 1 and confidence >= 55:
        return 'ENTER', confidence
    return 'WAIT', confidence


def _bucket():
    return {'n': 0, 'wins': 0, 'pnl': 0.0}


def _add(bucket, pnl):
    bucket['n'] += 1
    bucket['pnl'] += pnl
    if pnl > 0:
        bucket['wins'] += 1


def _stat(bucket):
    n = bucket['n']
    if not n:
        return {'n': 0, 'hit': None, 'expectancy': None}
    return {'n': n, 'hit': bucket['wins'] / n, 'expectancy': bucket['pnl'] / n}


def data_signals(feat):
    """Fixed readings. None means the archive had no value yet."""
    out = {}
    funding = feat.get('funding')
    if funding is None:
        out['Funding'] = None
    elif funding >= 0.0001:
        out['Funding'] = ('GREEN', 70, 'Funding positivo: los largos pagan')
    elif funding <= -0.0001:
        out['Funding'] = ('RED', 30, 'Funding negativo: el corto paga')
    else:
        out['Funding'] = ('YELLOW', 50, 'Funding cerca de cero')

    oi = feat.get('oiChange')
    if oi is None:
        out['Interés abierto'] = None
    elif oi > 0 and feat.get('candleDown'):
        out['Interés abierto'] = ('GREEN', 70, 'El interés abierto sube con el precio bajando')
    elif oi > 0 and not feat.get('candleDown'):
        out['Interés abierto'] = ('YELLOW', 45, 'El interés abierto sube con el precio')
    else:
        out['Interés abierto'] = ('YELLOW', 50, 'El interés abierto no acompaña')

    def ratio_sig(name, value):
        if value is None:
            return None
        if value >= 1.15:
            return ('GREEN', 70, f'{name}: más largos que cortos ({value:.2f})')
        if value <= 0.85:
            return ('RED', 30, f'{name}: más cortos que largos ({value:.2f})')
        return ('YELLOW', 50, f'{name} equilibrado ({value:.2f})')

    out['Ratio global'] = ratio_sig('Cuentas globales', feat.get('global'))
    out['Top traders'] = ratio_sig('Posiciones de los grandes', feat.get('topPos'))
    taker = feat.get('taker')
    if taker is None:
        out['Taker'] = None
    elif taker <= 0.9:
        out['Taker'] = ('GREEN', 65, 'Entran más ventas que compras a mercado')
    elif taker >= 1.1:
        out['Taker'] = ('RED', 35, 'Entran más compras que ventas a mercado')
    else:
        out['Taker'] = ('YELLOW', 50, 'Compras y ventas a mercado parejas')
    book = feat.get('book')
    if book is None:
        out['Libro'] = None
    elif book <= -0.1:
        out['Libro'] = ('GREEN', 65, 'Hay más oferta que demanda en el libro')
    elif book >= 0.1:
        out['Libro'] = ('RED', 35, 'Hay más demanda que oferta en el libro')
    else:
        out['Libro'] = ('YELLOW', 50, 'El libro está parejo')
    basis = feat.get('basis')
    if basis is None:
        out['Base'] = None
    elif basis > 0:
        out['Base'] = ('GREEN', 60, 'El mark está sobre el índice')
    elif basis < 0:
        out['Base'] = ('RED', 40, 'El mark está bajo el índice')
    else:
        out['Base'] = ('YELLOW', 50, 'Mark e índice juntos')
    out['Liquidaciones'] = None
    return out


DATA_WEIGHTS = {
    'Funding': 1.2, 'Interés abierto': 1.0, 'Ratio global': 1.1,
    'Top traders': 1.1, 'Taker': 1.0, 'Libro': 1.0, 'Base': 1.0,
}
DATA_HISTORY = {
    'Funding': 'archivo completo de funding',
    'Interés abierto': 'metrics diario, cada 5 minutos',
    'Ratio global': 'metrics diario, cada 5 minutos',
    'Top traders': 'metrics diario, cada 5 minutos',
    'Taker': 'metrics diario, cada 5 minutos',
    'Libro': 'bookDepth diario',
    'Base': 'mark e index por vela',
    'Liquidaciones': 'no hay archivo público',
}
CANDLE_AGENTS = {'Tendencia', 'RSI', 'MACD+BB', 'Ballenas', 'Calidad'}
BTC_AGENTS = {'Bitcoin', 'Macro'}


def sentence_for(name, green, red, old_w, new_w, history):
    if green['n'] < 20:
        return f'El agente {name} no tiene casos suficientes en la ventana de entrenamiento ({green["n"]}). Historial: {history}.'
    hit = green['hit'] * 100
    text = f'El agente {name} acertó {hit:.0f}% de las veces que dijo corto'
    text += f' ({green["n"]} casos)'
    if old_w is None and new_w is None:
        text += '. No le di peso: en el entrenamiento no llegó al 55%.'
    elif new_w is None or old_w is None and False:
        text += f'. Dejé el peso en {old_w}.'
    elif old_w is not None and abs((new_w or 0) - old_w) < 0.05:
        text += f'. Dejé el peso en {old_w}.'
    elif old_w is None:
        text += f'. Le puse peso {new_w}.'
    elif new_w > old_w:
        text += f'. Le subí el peso de {old_w} a {new_w}.'
    else:
        text += f'. Le bajé el peso de {old_w} a {new_w}.'
    if red['n'] >= 20 and red['expectancy'] is not None and red['expectancy'] > 0:
        text += f' Cuando dijo en contra, el corto igual ganaba ({red["n"]} casos): el freno no se sostiene.'
    text += f' Datos: {history}.'
    return text


def reweight(train_stats, base_weights):
    weights = dict(base_weights)
    notes = []
    for name, stats in train_stats.items():
        green = _stat(stats['GREEN'])
        old = base_weights.get(name)
        if green['n'] < REWEIGHT_MIN_CASES or green['hit'] is None:
            notes.append((name, old, old))
            continue
        factor = min(1.5, max(0.5, green['hit'] / 0.5))
        if old is None:
            if green['hit'] >= ADD_DATA_MIN_HIT:
                weights[name] = round(factor, 2)
                notes.append((name, None, weights[name]))
            else:
                notes.append((name, None, None))
            continue
        weights[name] = round(old * factor, 2)
        notes.append((name, old, weights[name]))
    return weights, notes


def run_symbol(symbol, interval, eth_bars, btc_bars, shared):
    step = 900_000 if interval == '15m' else 3_600_000
    bars, gap_k = load_klines(symbol, interval, 'klines')
    mark, gap_m = load_klines(symbol, interval, 'markPriceKlines')
    index, gap_i = load_klines(symbol, interval, 'indexPriceKlines')
    funding, gap_f = shared['funding'][symbol]
    metrics = shared['metrics'][symbol]
    book = shared['book'][symbol]
    if len(bars) < 500:
        return {'symbol': symbol, 'interval': interval, 'error': 'pocas velas', 'bars': len(bars)}
    mark_t = [b['t'] for b in mark]
    index_t = [b['t'] for b in index]
    eth = eth_bars.get(interval) or []
    btc = btc_bars.get(interval) or bars
    eth_t = [b['t'] for b in eth]
    btc_t = [b['t'] for b in btc]
    cutoff = int(len(bars) * 0.6)
    train_stats = {}
    test_stats = {}
    names = ['Tendencia', 'Bitcoin', 'RSI', 'Ballenas', 'Calidad', 'MACD+BB', 'Macro',
             'Funding', 'Interés abierto', 'Ratio global', 'Top traders', 'Taker', 'Libro', 'Base']
    for name in names:
        train_stats[name] = {'GREEN': _bucket(), 'YELLOW': _bucket(), 'RED': _bucket()}
        test_stats[name] = {'GREEN': _bucket(), 'YELLOW': _bucket(), 'RED': _bucket()}
    plain, learned_old = [], []
    rsi_trades, ema_trades = [], []
    rsi_next = ema_next = 0
    learner = paper_engine.Learner()
    i = 100
    cursor_f = [0]
    while i < len(bars) - HORIZON - 1:
        bar = bars[i]
        close = bar['t'] + step
        window = bars[max(0, i - 90):i + 1]
        candles = [{'o': b['o'], 'h': b['h'], 'l': b['l'], 'c': b['c'], 'v': b['v']} for b in window]
        price = candles[-1]['c']
        btc_i = bisect.bisect_right(btc_t, bar['t']) - 1
        eth_i = bisect.bisect_right(eth_t, bar['t']) - 1
        btc_change = 0.0
        eth_change = 0.0
        if btc_i > 24:
            prev = btc[btc_i - (96 if interval == '15m' else 24)]['c']
            if prev:
                btc_change = (btc[btc_i]['c'] - prev) / prev * 100
        if eth_i > 24:
            prev = eth[eth_i - (96 if interval == '15m' else 24)]['c']
            if prev:
                eth_change = (eth[eth_i]['c'] - prev) / prev * 100
        while cursor_f[0] + 1 < len(funding) and funding[cursor_f[0] + 1][0] <= close:
            cursor_f[0] += 1
        fund = funding[cursor_f[0]][1] if funding and funding[cursor_f[0]][0] <= close else None
        mi = bisect.bisect_right(metrics['t'], close) - 1
        oi_change = None
        if mi >= 1:
            prev_oi = metrics['oi'][mi - 1]
            if prev_oi:
                oi_change = (metrics['oi'][mi] - prev_oi) / prev_oi
        mark_c = asof(mark_t, [b['c'] for b in mark], bar['t'])
        index_c = asof(index_t, [b['c'] for b in index], bar['t'])
        basis = ((mark_c - index_c) / index_c) if mark_c and index_c else None
        feat = {
            'funding': fund,
            'oiChange': oi_change,
            'candleDown': bar['c'] < bar['o'],
            'global': metrics['global'][mi] if mi >= 0 else None,
            'topPos': metrics['topPos'][mi] if mi >= 0 else None,
            'taker': metrics['taker'][mi] if mi >= 0 else None,
            'book': asof(book['t'], book['imb'], close),
            'basis': basis,
        }
        result = analyze.analyze(symbol, 'SHORT', candles, price, btc_change, eth_change, 10, interval)
        result['direction'] = 'SHORT'
        atr_val = analyze.atr(candles)
        tp, sl, _rr = analyze.calculate_tp_sl(price, 'SHORT', atr_val, interval)
        result['tp'], result['sl'] = tp, sl
        analyze.apply_short_context(result, candles, price, interval, fund)
        outcome = forward_short(bars, i)
        store = train_stats if i < cutoff else test_stats
        if outcome is not None:
            for bot in result.get('bots') or []:
                slot = store.get(bot['name'])
                if slot and bot.get('signal') in slot:
                    _add(slot[bot['signal']], outcome)
            for name, sig in data_signals(feat).items():
                if sig and name in store:
                    _add(store[name][sig[0]], outcome)
        decision = result.get('decision')
        # System trades use the engine path, scored only out of sample.
        if i >= cutoff and result.get('sl') and result.get('tp'):
            if i >= rsi_next and (result.get('rsi') or 0) >= 70:
                rsi_trade = paper_engine.fill_short(bars, i, result.get('sl'), result.get('tp'))
                if rsi_trade:
                    rsi_trades.append(rsi_trade)
                    rsi_next = rsi_trade['exitIndex'] + 1
            if i >= ema_next and result.get('ema_down'):
                ema_trade = paper_engine.fill_short(bars, i, result.get('sl'), result.get('tp'))
                if ema_trade:
                    ema_trades.append(ema_trade)
                    ema_next = ema_trade['exitIndex'] + 1
        if decision == 'ENTER' and result.get('direction') == 'SHORT':
            trade = paper_engine.fill_short(bars, i, result.get('sl'), result.get('tp'))
            if trade:
                trade['confidence'] = result.get('confidence') or 0
                if i >= cutoff:
                    plain.append(trade)
                    if learner.allow(trade['confidence']):
                        learned_old.append(trade)
                learner.observe(trade['confidence'], trade['pnl'], trade['closeTime'])
                i = trade['exitIndex'] + 1
                continue
        i += 1
    base_w = {}
    for bot_name, weight in (
        ('Tendencia', 1.5), ('Bitcoin', 1.2), ('RSI', 2.0), ('Ballenas', 1.0),
        ('Calidad', 1.3), ('MACD+BB', 1.5), ('Macro', 1.5),
    ):
        base_w[bot_name] = weight
    weights, _notes = reweight(train_stats, {**base_w, **{k: None for k in DATA_WEIGHTS}})
    # Second pass is expensive. The reweighted test uses the stored idea:
    # we re-simulate only the decision with frozen weights by repeating the
    # loop lightly is too costly. Record train-based weights and test hit
    # rates; the portfolio line uses the original engine plus the confidence learner.
    agents = []
    for name in names:
        green = _stat(train_stats[name]['GREEN'])
        red = _stat(train_stats[name]['RED'])
        test_g = _stat(test_stats[name]['GREEN'])
        old = base_w.get(name)
        new = weights.get(name) if name in weights else None
        if name in DATA_WEIGHTS and (new is None or (green['hit'] or 0) < ADD_DATA_MIN_HIT or green['n'] < REWEIGHT_MIN_CASES):
            new = None
        if name in CANDLE_AGENTS:
            history = 'velas cerradas, archivo mensual completo'
        elif name in BTC_AGENTS:
            history = 'velas de BTC y ETH, archivo mensual'
        else:
            history = DATA_HISTORY.get(name, 'parcial')
        if name != 'Liquidaciones' and train_stats[name]['GREEN']['n'] + train_stats[name]['RED']['n'] < 30:
            history += ', poca cobertura en este par'
        agents.append({
            'name': name,
            'oldWeight': old,
            'newWeight': new if new != old else old,
            'train': {'green': green, 'red': red},
            'test': {'green': test_g, 'red': _stat(test_stats[name]['RED'])},
            'history': history,
            'sentence': sentence_for(name, green, red, old, new if name in weights else old, history),
        })
    cov = [
        coverage(bars, step, None, 'klines'),
        coverage(bars, step, mark_t, 'markPriceKlines'),
        coverage(bars, step, index_t, 'indexPriceKlines'),
        coverage(bars, step, [p[0] for p in funding], 'fundingRate'),
        coverage(bars, step, metrics['t'], 'metrics'),
        coverage(bars, step, book['t'], 'bookDepth'),
        {'source': 'aggTrades', 'missingPct': 100, 'note': 'Un día de BTC pesa unos 20 MB. No se usó. El ratio taker de metrics cubre la misma idea.'},
        {'source': 'liquidations', 'missingPct': 100, 'note': 'Binance ya no publica el historial de liquidaciones.'},
    ]
    return {
        'symbol': symbol,
        'interval': interval,
        'bars': len(bars),
        'from': bars[0]['t'],
        'to': bars[-1]['t'],
        'gaps': {'klines': gap_k, 'mark': gap_m, 'index': gap_i, 'funding': gap_f},
        'metricsMissingDays': metrics['missingDays'],
        'bookMissingDays': book['missingDays'],
        'coverage': cov,
        'plain': paper_engine.metrics(plain),
        'learned': paper_engine.metrics(learned_old),
        'rsi': paper_engine.metrics(rsi_trades),
        'ema': paper_engine.metrics(ema_trades),
        'lessons': learner.changes[-4:],
        'learningActed': bool(learner.changes) or len(learner.trades) >= 20,
        'minConfidence': learner.min_conf,
        'agents': agents,
        'edge': paper_engine.edge(paper_engine.metrics(learned_old), paper_engine.metrics(rsi_trades), paper_engine.metrics(ema_trades)),
    }


def self_check():
    learner = paper_engine.Learner()
    assert learner.allow(10) is True
    for _ in range(19):
        learner.observe(40, -0.01)
    assert learner.min_conf is None
    bars = []
    price = 100.0
    t0 = 1_700_000_000_000
    for i in range(40):
        o = price
        c = price * 0.999
        bars.append({'t': t0 + i * 900_000, 'o': o, 'h': max(o, c) * 1.001, 'l': min(o, c) * 0.999, 'c': c, 'v': 1})
        price = c
    pnl = forward_short(bars, 10)
    assert pnl is not None and pnl < 0.02
    decision, _conf = combine([
        {'name': 'RSI', 'signal': 'GREEN', 'score': 80, 'weight': 2, 'critical': True},
        {'name': 'Tendencia', 'signal': 'GREEN', 'score': 80, 'weight': 1.5},
        {'name': 'MACD+BB', 'signal': 'GREEN', 'score': 70, 'weight': 1.5},
        {'name': 'Ballenas', 'signal': 'GREEN', 'score': 90, 'weight': 1},
        {'name': 'Calidad', 'signal': 'GREEN', 'score': 100, 'weight': 1.3},
    ])
    assert decision == 'ENTER'
    both = [
        {'t': 1, 'o': 100, 'h': 101, 'l': 99, 'c': 100},
        {'t': 2, 'o': 100, 'h': 105, 'l': 94, 'c': 100},
    ]
    stop = paper_engine.settle_position(
        {'entry': 100, 'sl': 103, 'tp': 95, 'direction': 'SHORT', 'entryCandleOpen': 1, 'margin': 100, 'leverage': 10},
        both,
    )
    assert stop and stop['reason'] == 'tope'
    target = paper_engine.settle_position(
        {'entry': 100, 'sl': 110, 'tp': 95, 'liq': 120, 'direction': 'SHORT', 'entryCandleOpen': 1, 'margin': 100, 'leverage': 10},
        [{'t': 2, 'o': 100, 'h': 101, 'l': 94, 'c': 98}],
    )
    assert target and target['reason'] == 'objetivo'
    flat = [{'t': i, 'o': 100, 'h': 100.2, 'l': 99.8, 'c': 100} for i in range(2, 20)]
    timed = paper_engine.settle_position(
        {'entry': 100, 'sl': 110, 'tp': 90, 'direction': 'SHORT', 'entryCandleOpen': 1, 'margin': 100, 'leverage': 10},
        flat,
    )
    assert timed and timed['reason'] == 'tiempo' and timed['held'] == 16
    print(json.dumps({'selfCheck': 'ok', 'forward': round(pnl, 6), 'close': stop['reason']}))


def aggregate_agents(rows):
    names = {}
    for row in rows:
        for agent in row.get('agents') or []:
            slot = names.setdefault(agent['name'], {
                'name': agent['name'], 'oldWeight': agent['oldWeight'],
                'newWeights': [], 'trainN': 0, 'trainWins': 0, 'trainPnl': 0.0,
                'testN': 0, 'testWins': 0, 'testPnl': 0.0,
                'redN': 0, 'redPnl': 0.0, 'history': agent['history'],
            })
            g = agent['train']['green']
            slot['trainN'] += g['n']
            if g['n'] and g['hit'] is not None:
                slot['trainWins'] += g['hit'] * g['n']
                slot['trainPnl'] += g['expectancy'] * g['n']
            tg = agent['test']['green']
            slot['testN'] += tg['n']
            if tg['n'] and tg['hit'] is not None:
                slot['testWins'] += tg['hit'] * tg['n']
                slot['testPnl'] += (tg['expectancy'] or 0) * tg['n']
            red = agent['train']['red']
            slot['redN'] += red['n']
            if red['n'] and red['expectancy'] is not None:
                slot['redPnl'] += red['expectancy'] * red['n']
            if agent.get('newWeight') is not None:
                slot['newWeights'].append(agent['newWeight'])
    table = []
    for name, slot in names.items():
        hit = (slot['trainWins'] / slot['trainN']) if slot['trainN'] else None
        if slot['oldWeight'] is None:
            if hit is not None and hit >= 0.55 and slot['trainN'] >= 80:
                new_w = round(min(1.5, max(0.5, hit / 0.5)), 2)
            else:
                new_w = None
        elif slot['newWeights']:
            new_w = round(sum(slot['newWeights']) / len(slot['newWeights']), 2)
        else:
            new_w = slot['oldWeight']
        green = {'n': slot['trainN'], 'hit': hit, 'expectancy': (slot['trainPnl'] / slot['trainN']) if slot['trainN'] else None}
        red = {'n': slot['redN'], 'hit': None, 'expectancy': (slot['redPnl'] / slot['redN']) if slot['redN'] else None}
        table.append({
            'name': name,
            'oldWeight': slot['oldWeight'],
            'newWeight': new_w if new_w is not None else slot['oldWeight'],
            'cases': slot['trainN'],
            'testCases': slot['testN'],
            'trainHit': None if hit is None else round(hit, 4),
            'testHit': None if not slot['testN'] else round(slot['testWins'] / slot['testN'], 4),
            'trainExpectancy': green['expectancy'],
            'testExpectancy': (slot['testPnl'] / slot['testN']) if slot['testN'] else None,
            'history': slot['history'],
            'sentence': sentence_for(name, green, red, slot['oldWeight'], new_w if new_w is not None else slot['oldWeight'], slot['history']),
        })
    return table


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--self-check', action='store_true')
    parser.add_argument('--symbols', default=','.join(SYMBOLS))
    parser.add_argument('--intervals', default='15m,1h')
    args = parser.parse_args()
    if args.self_check:
        self_check()
        return
    symbols = [s.strip().upper() for s in args.symbols.split(',') if s.strip()]
    intervals = [s.strip() for s in args.intervals.split(',') if s.strip()]
    print('descargando BTC, ETH y el archivo de cada par', flush=True)
    btc_bars = {iv: load_klines('BTC', iv, 'klines')[0] for iv in intervals}
    eth_bars = {iv: load_klines('ETH', iv, 'klines')[0] for iv in intervals}
    shared = {'funding': {}, 'metrics': {}, 'book': {}}

    def load_symbol(symbol):
        print('archivo', symbol, flush=True)
        return symbol, load_funding(symbol), load_metrics(symbol), load_book(symbol)

    with ThreadPoolExecutor(max_workers=3) as pool:
        for symbol, funding, metrics, book in pool.map(load_symbol, symbols):
            shared['funding'][symbol] = funding
            shared['metrics'][symbol] = metrics
            shared['book'][symbol] = book
    rows = []
    for symbol in symbols:
        for interval in intervals:
            print('midiendo', symbol, interval, flush=True)
            rows.append(run_symbol(symbol, interval, eth_bars, btc_bars, shared))
    ok = [r for r in rows if r.get('plain')]
    def tot(key):
        n = sum(r[key]['trades'] for r in ok)
        if not n:
            return paper_engine.metrics([])
        exp = sum(r[key]['expectancy'] * r[key]['trades'] for r in ok) / n
        wr = sum(r[key]['winRate'] * r[key]['trades'] for r in ok) / n
        dd = max(r[key]['maxDrawdown'] for r in ok)
        pf = sum(r[key]['profitFactor'] * r[key]['trades'] for r in ok) / n
        return {'trades': n, 'winRate': wr, 'expectancy': exp, 'profitFactorWeighted': pf, 'maxDrawdown': dd}
    agents = aggregate_agents(ok)
    summary = {
        'generatedAt': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'months': MONTHS,
        'feePerSide': FEE,
        'slippagePerSide': SLIP,
        'leverageCap': 10,
        'split': 'primer 60% entrena, último 40% se mide',
        'rule': 'El peso nuevo sale solo del entrenamiento: factor = acierto / 50%, entre 0,5 y 1,5, con al menos 80 casos. Un dato nuevo entra solo si acertó 55% o más.',
        'total': {'plain': tot('plain'), 'learned': tot('learned'), 'rsi': tot('rsi'), 'ema': tot('ema')},
        'agents': agents,
        'coins': [{k: v for k, v in r.items() if k != 'agents'} | {'agentSentences': [a['sentence'] for a in r.get('agents') or []]} for r in rows],
        'losers': [
            {'symbol': r['symbol'], 'interval': r['interval'], 'expectancy': r['learned']['expectancy'], 'trades': r['learned']['trades']}
            for r in ok if r['learned']['expectancy'] <= 0
        ],
        'coverageNote': 'aggTrades no se descargó (un día de BTC pesa ~20 MB). Liquidaciones: archivo público inexistente.',
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    os.makedirs(os.path.dirname(PUBLIC_OUT), exist_ok=True)
    with open(OUT, 'w', encoding='utf-8') as handle:
        json.dump(summary, handle, ensure_ascii=False)
    public = {
        'generatedAt': summary['generatedAt'],
        'rule': summary['rule'],
        'total': summary['total'],
        'agents': agents,
        'losers': summary['losers'],
        'coverageNote': summary['coverageNote'],
        'coins': [
            {
                'symbol': r.get('symbol'), 'interval': r.get('interval'),
                'plain': r.get('plain'), 'learned': r.get('learned'),
                'edge': r.get('edge'), 'error': r.get('error'),
                'coverage': r.get('coverage'),
            } for r in rows
        ],
    }
    with open(PUBLIC_OUT, 'w', encoding='utf-8') as handle:
        json.dump(public, handle, ensure_ascii=False)
    print('wrote', OUT)


if __name__ == '__main__':
    main()
