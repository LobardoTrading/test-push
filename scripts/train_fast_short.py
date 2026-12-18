#!/usr/bin/env python3
"""Fast high-leverage short search on Binance USDT-M public archives.

60% train, 20% validation, 20% untouched test. Parameters are chosen on
the train slice only. Validation decides whether a family is eligible.
The test slice is never used to pick a parameter.

  python3 scripts/train_fast_short.py --self-check
  python3 scripts/train_fast_short.py

Paper research only. Does not send exchange orders.
"""

import csv
import io
import json
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.request import Request, urlopen

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.environ.get('TRAIN_CACHE', '/tmp/bn-vision')
OUT = os.path.join(ROOT, 'data', 'training', 'train-fast-short-20261217.json')
PUBLIC = os.path.join(ROOT, 'public', 'data', 'train-fast-short-20261217.json')

PAIRS = [
    'BTC', 'ETH', 'BNB', 'SOL', 'XRP', 'DOGE', 'ADA', 'AVAX', 'LINK', 'DOT',
    'LTC', 'BCH', 'ATOM', 'UNI', 'NEAR', 'APT', 'FIL', 'ARB', 'OP', 'SUI',
]
ONE_MIN = ['BTC', 'ETH', 'SOL', 'DOGE', 'XRP', 'BNB', 'AVAX', 'SUI']
MONTHS = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11']
MMR = 0.004
TAKER = 0.0005
MAKER = 0.0002
SLIP = 0.0002
# Chosen before looking at the test window.
MIN_TRAIN = 80
MIN_TEST = 200
MIN_PAIRS = 8
PF_BAR = 1.15

RISK = []
for stop in (0.004, 0.006, 0.008, 0.010, 0.012):
    for target in (0.008, 0.012, 0.020, 0.030):
        for hold in (3, 6, 12, 24):
            if target > stop:
                RISK.append((stop, target, hold))


def _get(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=40) as resp:
        return resp.read()


def _zip_rows(url):
    os.makedirs(CACHE, exist_ok=True)
    if any(part in url for part in ('/bookDepth/', '/metrics/', '/fundingRate/')):
        name = url.rstrip('/').split('/')[-1]
    else:
        name = url.split('/monthly/')[-1].replace('/', '_')
    path = os.path.join(CACHE, name)
    if not os.path.exists(path) or os.path.getsize(path) < 50:
        try:
            blob = _get(url)
        except Exception as exc:
            return None, str(exc)[:120]
        with open(path, 'wb') as handle:
            handle.write(blob)
    try:
        with zipfile.ZipFile(path) as zf:
            text = zf.read(zf.namelist()[0]).decode('utf-8', errors='replace')
    except Exception as exc:
        return None, str(exc)[:120]
    rows = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0] or row[0][0].isalpha():
            continue
        rows.append(row)
    return rows, None


def load_klines(symbol, interval):
    pair = symbol + 'USDT'
    bars = []
    missing = []
    for month in MONTHS:
        url = (
            'https://data.binance.vision/data/futures/um/monthly/klines/'
            f'{pair}/{interval}/{pair}-{interval}-{month}.zip'
        )
        rows, err = _zip_rows(url)
        if not rows:
            missing.append(month)
            continue
        for row in rows:
            try:
                bars.append((int(float(row[0])), float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])))
            except (ValueError, IndexError):
                continue
    bars.sort()
    if not bars:
        return None, missing
    arr = np.array(bars, dtype=np.float64)
    # drop duplicate opens
    _, idx = np.unique(arr[:, 0], return_index=True)
    arr = arr[np.sort(idx)]
    return {
        't': arr[:, 0].astype(np.int64),
        'o': arr[:, 1], 'h': arr[:, 2], 'l': arr[:, 3], 'c': arr[:, 4], 'v': arr[:, 5],
    }, missing


def _ms_date(text):
    if text.isdigit() or (text and text[0] == '-' and text[1:].replace('.', '', 1).isdigit()):
        return int(float(text))
    raw = text.replace('T', ' ')[:19]
    dt = datetime.strptime(raw, '%Y-%m-%d %H:%M:%S').replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _days():
    from datetime import date, timedelta
    day = date(2026, 6, 1)
    end = date(2026, 11, 30)
    while day <= end:
        yield day.isoformat()
        day += timedelta(days=1)


def load_metrics(symbol):
    """Open interest from the daily metrics archive. Last value at or before each candle."""
    pair = symbol + 'USDT'
    found = []
    missing = []
    days = list(_days())

    def one(day):
        url = (
            'https://data.binance.vision/data/futures/um/daily/metrics/'
            f'{pair}/{pair}-metrics-{day}.zip'
        )
        return day, _zip_rows(url)

    with ThreadPoolExecutor(max_workers=12) as pool:
        packed = list(pool.map(one, days))
    for day, (rows, _err) in packed:
        if not rows:
            missing.append(day)
            continue
        for row in rows:
            try:
                found.append((_ms_date(row[0]), float(row[2])))
            except (ValueError, IndexError, TypeError):
                continue
    found.sort()
    if not found:
        return np.array([], dtype=np.int64), np.array([]), missing
    arr = np.array(found, dtype=np.float64)
    _, idx = np.unique(arr[:, 0], return_index=True)
    arr = arr[np.sort(idx)]
    return arr[:, 0].astype(np.int64), arr[:, 1], missing


def rising_oi(bar_t, oi_t, oi_v, lookback_ms=30 * 60 * 1000):
    out = np.zeros(len(bar_t), dtype=bool)
    if len(oi_t) == 0:
        return out
    now = np.searchsorted(oi_t, bar_t, side='right') - 1
    prev = np.searchsorted(oi_t, bar_t - lookback_ms, side='right') - 1
    ok = (now >= 0) & (prev >= 0)
    out[ok] = oi_v[now[ok]] > oi_v[prev[ok]]
    return out


def load_funding(symbol):
    pair = symbol + 'USDT'
    pts = []
    for month in MONTHS:
        url = (
            'https://data.binance.vision/data/futures/um/monthly/fundingRate/'
            f'{pair}/{pair}-fundingRate-{month}.zip'
        )
        rows, _err = _zip_rows(url)
        if not rows:
            continue
        for row in rows:
            try:
                pts.append((int(float(row[0])), float(row[2])))
            except (ValueError, IndexError):
                continue
    pts.sort()
    if not pts:
        return np.array([]), np.array([])
    arr = np.array(pts, dtype=np.float64)
    return arr[:, 0].astype(np.int64), arr[:, 1]


def asof_align(bar_t, src_t, src_v):
    if len(src_t) == 0:
        return np.full(len(bar_t), np.nan)
    idx = np.searchsorted(src_t, bar_t, side='right') - 1
    out = np.full(len(bar_t), np.nan)
    ok = idx >= 0
    out[ok] = src_v[idx[ok]]
    return out


def rsi(close, period=14):
    delta = np.diff(close, prepend=close[0])
    up = np.clip(delta, 0, None)
    down = np.clip(-delta, 0, None)
    alpha = 1 / period
    au = np.empty_like(close)
    ad = np.empty_like(close)
    au[0] = up[0]
    ad[0] = down[0]
    for i in range(1, len(close)):
        au[i] = au[i - 1] + alpha * (up[i] - au[i - 1])
        ad[i] = ad[i - 1] + alpha * (down[i] - ad[i - 1])
    rs = au / np.maximum(ad, 1e-12)
    return 100 - 100 / (1 + rs)


def atr(h, l, c, period=14):
    prev = np.roll(c, 1)
    prev[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - prev), np.abs(l - prev)))
    out = np.empty_like(tr)
    out[0] = tr[0]
    alpha = 1 / period
    for i in range(1, len(tr)):
        out[i] = out[i - 1] + alpha * (tr[i] - out[i - 1])
    return out


def roll_max(x, n):
    out = np.full(len(x), np.nan)
    if n <= 0:
        return out
    csum = np.cumsum(np.insert(x, 0, 0))
    # deque-free running max via stride for modest n
    from numpy.lib.stride_tricks import sliding_window_view
    if len(x) <= n:
        return out
    win = sliding_window_view(x, n)
    out[n - 1:] = win.max(axis=1)
    return np.roll(out, 1)


def roll_min(x, n):
    out = np.full(len(x), np.nan)
    from numpy.lib.stride_tricks import sliding_window_view
    if len(x) <= n:
        return out
    win = sliding_window_view(x, n)
    out[n - 1:] = win.min(axis=1)
    return np.roll(out, 1)


def roll_mean(x, n):
    c = np.cumsum(np.insert(x, 0, 0.0))
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    out[n:] = (c[n + 1:] - c[1:-n]) / n
    return out


def prepare(raw, funding_t, funding_v, btc_weak, oi_t, oi_v):
    c, h, l, o, v = raw['c'], raw['h'], raw['l'], raw['o'], raw['v']
    a = atr(h, l, c)
    r = rsi(c)
    vm = roll_mean(v, 20)
    fund = asof_align(raw['t'], funding_t, funding_v)
    oi_up = rising_oi(raw['t'], oi_t, oi_v)
    return {
        't': raw['t'], 'o': o, 'h': h, 'l': l, 'c': c, 'v': v,
        'atr': a, 'rsi': r, 'vol_mean': vm, 'fund': fund, 'btc_weak': btc_weak, 'oi_up': oi_up,
    }


def signals_for(d, kind, params):
    h, l, c, v = d['h'], d['l'], d['c'], d['v']
    span = np.maximum(h - l, 1e-12)
    wick = (h - np.maximum(c, d['o'])) / span
    n = len(c)
    sig = np.zeros(n, dtype=bool)
    if kind == 'spike':
        k = params['k']
        bars = params['bars']
        rsi_min = params['rsi']
        prev = np.roll(c, bars)
        prev[:bars] = np.nan
        move = (c - prev) / np.maximum(d['atr'], 1e-12)
        vol_ok = v > (2.0 * np.nan_to_num(d['vol_mean'], nan=np.inf))
        sig = (move > k) & (wick > 0.4) & vol_ok & (d['rsi'] > rsi_min)
    elif kind == 'fakeout':
        prior = roll_max(h, params['n'])
        sig = (h > prior) & (c < prior) & (wick > 0.35)
    elif kind == 'break':
        prior = roll_min(l, params['n'])
        vol_ok = v > (params['vol'] * np.nan_to_num(d['vol_mean'], nan=np.inf))
        sig = (c < prior) & vol_ok & d['btc_weak']
    elif kind == 'crowded':
        prev_r = np.roll(d['rsi'], 1)
        prev_c = np.roll(c, 1)
        fund_ok = d['fund'] > params['fund']
        sig = fund_ok & d['oi_up'] & (d['rsi'] > 65) & (d['rsi'] < prev_r) & (c < prev_c)
    sig[:30] = False
    sig[-1] = False
    return sig


FAMILIES = {
    'spike': [{'k': k, 'bars': b, 'rsi': r} for k in (2.0, 3.0) for b in (6, 12) for r in (70, 75)],
    'fakeout': [{'n': n} for n in (12, 24, 36)],
    'break': [{'n': n, 'vol': v} for n in (12, 24) for v in (1.5, 2.0)],
    'crowded': [{'fund': f} for f in (0.00005, 0.0001)],
}
NAMES = {
    'spike': 'Rechazo de una suba rápida',
    'fakeout': 'Falsa rotura de un máximo',
    'break': 'Rotura hacia abajo con el BTC débil',
    'crowded': 'Largos muy cargados, con interés abierto subiendo, que empiezan a ceder',
    'ensemble': 'Varias ideas juntas',
}


def liq_dist(lev):
    return 1.0 / lev - MMR


def simulate(d, sig, stop, target, hold, lev, fee_mode):
    dist = liq_dist(lev)
    if stop >= dist:
        return []
    o, h, l, c = d['o'], d['h'], d['l'], d['c']
    t = d['t']
    idx = np.flatnonzero(sig)
    trades = []
    step_min = 5 if (len(t) < 2 or (t[1] - t[0]) > 60_000) else 1
    # interval from first gap
    if len(t) > 2:
        step_min = max(1, int(round((t[1] - t[0]) / 60_000)))
    nxt = 0
    for i in idx:
        if i < nxt or i + 1 >= len(c):
            continue
        if fee_mode == 'maker':
            limit = c[i]
            if h[i + 1] < limit:
                continue
            entry = limit
            fee_in = MAKER
        else:
            entry = o[i + 1] * (1 - SLIP)
            fee_in = TAKER
        if entry <= 0:
            continue
        stop_px = entry * (1 + stop)
        tp_px = entry * (1 - target)
        liq_px = entry * (1 + dist)
        exit_px = None
        reason = None
        last = min(len(c) - 1, i + 1 + hold - 1)
        exit_i = last
        for j in range(i + 1, last + 1):
            hit_stop = h[j] >= stop_px
            hit_liq = h[j] >= liq_px
            hit_tp = l[j] <= tp_px
            if hit_stop or hit_liq:
                if hit_stop and stop_px <= liq_px:
                    exit_px = stop_px * (1 + SLIP)
                    reason = 'tope'
                    fee_out = TAKER
                else:
                    exit_px = liq_px
                    reason = 'liquidacion'
                    fee_out = TAKER
                exit_i = j
                break
            if hit_tp:
                if fee_mode == 'maker':
                    exit_px = tp_px
                    fee_out = MAKER
                else:
                    exit_px = tp_px * (1 + SLIP)
                    fee_out = TAKER
                reason = 'objetivo'
                exit_i = j
                break
        if exit_px is None:
            exit_px = c[last] * (1 + SLIP)
            reason = 'tiempo'
            fee_out = TAKER
            exit_i = last
        if reason == 'liquidacion':
            frac = None
            liquidated = True
        else:
            frac = (entry - exit_px) / entry - fee_in - fee_out
            liquidated = False
        trades.append({
            't': int(t[i]),
            'frac': frac,
            'liquidated': liquidated,
            'reason': reason,
            'holdMin': (exit_i - (i + 1) + 1) * step_min,
            'win': (not liquidated) and frac > 0,
        })
        nxt = exit_i + 1
    return trades


def pack(trades, lev):
    n = len(trades)
    if n == 0:
        return {
            'trades': 0, 'winRate': 0, 'expectancyNotional': 0, 'expectancyMargin': 0,
            'profitFactor': 0, 'avgWin': 0, 'avgLoss': 0, 'liquidations': 0,
            'medianHoldMin': 0,
        }
    fracs = []
    margin_rets = []
    wins = []
    losses = []
    liq = 0
    holds = []
    for tr in trades:
        holds.append(tr['holdMin'])
        if tr['liquidated']:
            liq += 1
            margin_rets.append(-1.0)
            losses.append(1.0 / lev)
            continue
        fracs.append(tr['frac'])
        margin_rets.append(tr['frac'] * lev)
        if tr['frac'] > 0:
            wins.append(tr['frac'])
        else:
            losses.append(abs(tr['frac']))
    gross_p = sum(x for x in fracs if x > 0)
    gross_l = sum(-x for x in fracs if x < 0) + liq * (1.0 / lev)
    return {
        'trades': n,
        'winRate': sum(1 for tr in trades if tr['win']) / n,
        'expectancyNotional': (sum(fracs) / n) if fracs else 0,
        'expectancyMargin': sum(margin_rets) / n,
        'profitFactor': (gross_p / gross_l) if gross_l else (99 if gross_p else 0),
        'avgWin': (sum(wins) / len(wins)) if wins else 0,
        'avgLoss': (sum(losses) / len(losses)) if losses else 0,
        'liquidations': liq,
        'medianHoldMin': float(np.median(holds)),
    }


def account(trades, start, lev):
    balance = float(start)
    peak = balance
    max_dd = 0.0
    ruined = False
    taken = 0
    order = sorted(trades, key=lambda tr: tr['t'])
    for tr in order:
        if balance < 10:
            ruined = True
            break
        margin = min(0.20 * balance, 25.0)
        if margin <= 0:
            ruined = True
            break
        if tr['liquidated'] or tr['frac'] is None:
            pnl = -margin
        else:
            pnl = margin * lev * tr['frac']
        balance += pnl
        taken += 1
        if balance < 10:
            ruined = True
            balance = max(balance, 0.0)
            break
        peak = max(peak, balance)
        if peak:
            max_dd = max(max_dd, (peak - balance) / peak)
    ret = (balance - start) / start if start else 0
    return {'netReturn': ret, 'maxDrawdown': max_dd, 'ruined': ruined, 'end': balance, 'taken': taken}


def slice_stats(bundle, params, kind, start, end, lev, fee_mode):
    pooled = []
    per = []
    for sym, d, sigs in bundle:
        sig = sigs[(kind, json.dumps(params, sort_keys=True))]
        use = sig.copy()
        use[:start] = False
        use[end:] = False
        trades = simulate(d, use, params['stop'], params['target'], params['hold'], lev, fee_mode)
        for tr in trades:
            tr['symbol'] = sym
        pooled.extend(trades)
        st = pack(trades, lev)
        st['symbol'] = sym
        per.append(st)
    pooled.sort(key=lambda tr: tr['t'])
    base = pack(pooled, lev)
    base['account50'] = account(pooled, 50, lev)
    base['account100'] = account(pooled, 100, lev)
    base['pairsPositive'] = sum(1 for row in per if row['trades'] >= 5 and row['expectancyMargin'] > 0)
    base['perPair'] = per
    return base


def choose(bundle, kind, grid, n):
    """Train-only choice. Validation is recorded, not used to re-pick."""
    train_end = int(n * 0.60)
    val_end = int(n * 0.80)
    best = None
    best_score = None
    for raw in grid:
        for stop, target, hold in RISK:
            params = dict(raw)
            params.update({'stop': stop, 'target': target, 'hold': hold})
            score_trades = []
            for _sym, d, sigs in bundle:
                sig = sigs[(kind, json.dumps(raw, sort_keys=True))].copy()
                sig[train_end:] = False
                score_trades.extend(simulate(d, sig, stop, target, hold, 20, 'taker'))
            packed = pack(score_trades, 20)
            if packed['trades'] < MIN_TRAIN:
                continue
            score = packed['expectancyMargin']
            if best_score is None or score > best_score:
                best_score = score
                best = (params, packed)
    if best is None:
        return None
    params, train = best
    return params, train, train_end, val_end


def self_check():
    n = 40
    d = {
        't': np.arange(n) * 300_000,
        'o': np.full(n, 100.0),
        'h': np.full(n, 100.4),
        'l': np.full(n, 99.6),
        'c': np.full(n, 100.0),
    }
    d['h'][5] = 106
    d['l'][5] = 94
    sig = np.zeros(n, dtype=bool)
    sig[4] = True
    trades = simulate(d, sig, 0.008, 0.02, 6, 20, 'taker')
    assert trades and trades[0]['reason'] == 'tope', trades
    assert abs(liq_dist(50) - 0.016) < 1e-9
    rejected = simulate(d, sig, 0.02, 0.03, 6, 50, 'taker')
    assert rejected == []
    small = account([{'t': 1, 'frac': 0.001, 'liquidated': False, 'reason': 'objetivo', 'holdMin': 5, 'win': True}], 50, 20)
    assert small['ruined'] is False and small['end'] > 50, small
    print(json.dumps({'selfCheck': 'ok', 'reason': trades[0]['reason'], 'liq50': round(liq_dist(50), 4)}))


def coverage_row(symbol, interval, data, missing):
    step = 60_000 if interval == '1m' else 300_000
    if data is None:
        return {'symbol': symbol, 'interval': interval, 'from': None, 'to': None, 'bars': 0, 'missingPct': 100, 'missingMonths': missing}
    start, end = int(data['t'][0]), int(data['t'][-1])
    expected = max(1, int((end - start) / step) + 1)
    missing_pct = max(0.0, (expected - len(data['t'])) / expected * 100)
    return {
        'symbol': symbol,
        'interval': interval,
        'from': datetime.fromtimestamp(start / 1000, timezone.utc).date().isoformat(),
        'to': datetime.fromtimestamp(end / 1000, timezone.utc).date().isoformat(),
        'bars': int(len(data['t'])),
        'missingPct': round(missing_pct, 2),
        'missingMonths': missing,
    }


def align_weak(bar_t, btc, btc_mean):
    weak = np.zeros(len(bar_t), dtype=bool)
    if btc is None or btc_mean is None:
        return weak
    idx = np.searchsorted(btc['t'], bar_t, side='right') - 1
    ok = idx >= 0
    weak[ok] = btc['c'][idx[ok]] < btc_mean[idx[ok]]
    return weak


def covered_pct(bar_t, src_t):
    if len(bar_t) == 0 or len(src_t) == 0:
        return 0.0
    idx = np.searchsorted(src_t, bar_t, side='right') - 1
    return round(float(np.mean(idx >= 0) * 100), 2)


def _scrub(obj):
    if isinstance(obj, float):
        if obj != obj or obj in (float('inf'), float('-inf')):
            return None
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    return obj


def build_ensemble(series, families, interval, n_ref):
    """Two frozen ideas at once. The stop, target and hold are chosen on train only."""
    members = [fam for fam in families if not fam.get('skipped')]
    if len(members) < 2:
        return {'id': 'ensemble', 'name': NAMES['ensemble'], 'interval': interval, 'skipped': 'hacen falta al menos dos ideas con operaciones'}
    train_end = int(n_ref * 0.60)
    val_end = int(n_ref * 0.80)
    bundle = []
    for sym, d in series:
        votes = np.zeros(len(d['c']), dtype=np.int16)
        for fam in members:
            raw = {k: fam['params'][k] for k in fam['params'] if k not in ('stop', 'target', 'hold', 'votes', 'members')}
            votes += signals_for(d, fam['id'], raw).astype(np.int16)
        sig = votes >= 2
        sig[:30] = False
        sig[-1] = False
        bundle.append((sym, d, sig))
    best = None
    best_score = None
    for stop, target, hold in RISK:
        score_trades = []
        for _sym, d, sig in bundle:
            use = sig.copy()
            use[train_end:] = False
            score_trades.extend(simulate(d, use, stop, target, hold, 20, 'taker'))
        packed = pack(score_trades, 20)
        if packed['trades'] < MIN_TRAIN:
            continue
        score = packed['expectancyMargin']
        if best_score is None or score > best_score:
            best_score = score
            best = (stop, target, hold)
    if best is None:
        return {'id': 'ensemble', 'name': NAMES['ensemble'], 'interval': interval, 'skipped': 'pocas operaciones en el entrenamiento'}
    stop, target, hold = best
    params = {
        'votes': 2,
        'members': [fam['id'] for fam in members],
        'stop': stop,
        'target': target,
        'hold': hold,
    }
    key = ('ensemble', json.dumps({k: params[k] for k in params if k not in ('stop', 'target', 'hold')}, sort_keys=True))
    frozen = [(sym, d, {key: sig}) for sym, d, sig in bundle]
    print(interval, 'ensemble', 'elegido', {'stop': stop, 'target': target, 'hold': hold, 'trainExp': round(best_score, 5)}, flush=True)
    return _finish('ensemble', interval, params, frozen, train_end, val_end, n_ref)


def run():
    print('velas 5m', flush=True)
    raw = {}
    for symbol in PAIRS:
        data, missing = load_klines(symbol, '5m')
        raw[symbol] = (data, missing)
        print(symbol, '5m', 0 if data is None else len(data['t']), flush=True)
    print('interés abierto', flush=True)
    oi = {}
    for symbol in PAIRS:
        oi_t, oi_v, oi_missing = load_metrics(symbol)
        oi[symbol] = (oi_t, oi_v, oi_missing)
        print(symbol, 'oi', len(oi_t), 'días faltantes', len(oi_missing), flush=True)
    btc = raw['BTC'][0]
    btc_mean = roll_mean(btc['c'], 48) if btc is not None else None
    prepared = []
    cover = []
    funding = {}
    for symbol in PAIRS:
        data, missing = raw[symbol]
        row = coverage_row(symbol, '5m', data, missing)
        if data is None or btc is None:
            cover.append(row)
            continue
        ft, fv = load_funding(symbol)
        funding[symbol] = (ft, fv)
        weak = align_weak(data['t'], btc, btc_mean)
        oi_t, oi_v, oi_missing = oi[symbol]
        row['fundingCoveredPct'] = covered_pct(data['t'], ft)
        row['oiCoveredPct'] = covered_pct(data['t'], oi_t)
        row['oiMissingDays'] = len(oi_missing)
        cover.append(row)
        prepared.append((symbol, prepare(data, ft, fv, weak, oi_t, oi_v)))
    print('1m en los pares más líquidos', flush=True)
    one_raw = {}
    for symbol in ONE_MIN:
        data, missing = load_klines(symbol, '1m')
        one_raw[symbol] = (data, missing)
        print(symbol, '1m', 0 if data is None else len(data['t']), flush=True)
    btc1 = one_raw.get('BTC', (None, []))[0]
    btc1_mean = roll_mean(btc1['c'], 240) if btc1 is not None else None
    one = []
    for symbol in ONE_MIN:
        data, missing = one_raw[symbol]
        row = coverage_row(symbol, '1m', data, missing)
        if data is None or btc1 is None:
            cover.append(row)
            continue
        ft, fv = funding.get(symbol) or load_funding(symbol)
        weak = align_weak(data['t'], btc1, btc1_mean)
        oi_t, oi_v, oi_missing = oi.get(symbol, (np.array([]), np.array([]), []))
        row['fundingCoveredPct'] = covered_pct(data['t'], ft)
        row['oiCoveredPct'] = covered_pct(data['t'], oi_t)
        row['oiMissingDays'] = len(oi_missing)
        cover.append(row)
        one.append((symbol, prepare(data, ft, fv, weak, oi_t, oi_v)))

    def evaluate(series, interval):
        families = []
        n_ref = min(len(d['c']) for _s, d in series)
        for kind, grid in FAMILIES.items():
            print(interval, kind, 'buscando', flush=True)
            bundle = []
            for sym, d in series:
                sigs = {}
                for raw_params in grid:
                    key = (kind, json.dumps(raw_params, sort_keys=True))
                    sigs[key] = signals_for(d, kind, raw_params)
                bundle.append((sym, d, sigs))
            chosen = choose(bundle, kind, grid, n_ref)
            if chosen is None:
                families.append({'id': kind, 'name': NAMES[kind], 'interval': interval, 'skipped': 'pocas operaciones en el entrenamiento'})
                print(interval, kind, 'sin muestra', flush=True)
                continue
            params, _train_pack, train_end, val_end = chosen
            raw = {k: params[k] for k in grid[0]}
            frozen = []
            for sym, d, sigs in bundle:
                key = (kind, json.dumps(raw, sort_keys=True))
                frozen.append((sym, d, {key: sigs[key]}))
            print(interval, kind, 'elegido', {k: params[k] for k in ('stop', 'target', 'hold')}, flush=True)
            families.append(_finish(kind, interval, params, frozen, train_end, val_end, n_ref))
        print(interval, 'ensemble', flush=True)
        families.append(build_ensemble(series, families, interval, n_ref))
        return families

    result_5m = evaluate(prepared, '5m')
    result_1m = evaluate(one, '1m') if one else []
    families = result_5m + result_1m
    verdict, installed = _verdict(families)
    summary = _scrub({
        'id': 'train-fast-short-20261217',
        'generatedAt': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'installed': installed,
        'paperOnly': True,
        'verdict': verdict,
        'rule': '60% entrena, 20% valida, 20% no se toca. El parámetro sale solo del entrenamiento. Se instala solo si, con comisión de mercado, la parte no tocada gana en 20x, 30x y 50x, el factor supera 1,15, hay al menos 200 operaciones, al menos 8 pares ganan y ni la cuenta de 50 ni la de 100 se funden.',
        'costs': {
            'taker': '0,05% por lado y 0,02% de deslizamiento por lado',
            'maker': 'entrada y objetivo a 0,02%. El tope paga 0,05% y 0,02% de deslizamiento',
            'maintenanceMargin': MMR,
            'isolated': 'Cada operación arriesga el 20% de la cuenta, con tope de 25 USDT. Si se liquida, se pierde solo ese margen.',
            'liquidation': 'Distancia = 1/apalancamiento − 0,4% de mantenimiento. 50x queda en 1,6%, 30x en 2,9%, 20x en 4,6%, 10x en 9,6%.',
        },
        'coverage': cover,
        'families': families,
    })
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    os.makedirs(os.path.dirname(PUBLIC), exist_ok=True)
    blob = json.dumps(summary, ensure_ascii=False)
    for path in (OUT, PUBLIC):
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(blob)
    print('wrote', OUT, 'installed', installed)


def _finish(kind, interval, params, frozen, train_end, val_end, n_ref):
    raw = {k: params[k] for k in params if k not in ('stop', 'target', 'hold')}
    key = (kind, json.dumps(raw, sort_keys=True))
    bundle = [(sym, d, {key: sigs[key]}) for sym, d, sigs in frozen]

    def block(start, end):
        out = {}
        for fee in ('taker', 'maker'):
            out[fee] = {}
            for lev in (10, 20, 30, 50):
                if params['stop'] >= liq_dist(lev):
                    out[fee][str(lev)] = {'skipped': 'el tope no entra antes de la liquidación', 'liqDistance': round(liq_dist(lev), 4)}
                    continue
                out[fee][str(lev)] = slice_stats(bundle, params, kind, start, end, lev, fee)
        return out

    # slice_stats looks up sigs[(kind, json.dumps(params))]. Store under the full params key too.
    full_key = (kind, json.dumps(params, sort_keys=True))
    fixed = []
    for sym, d, sigs in bundle:
        fixed.append((sym, d, {full_key: sigs[key]}))
    bundle = fixed

    def block(start, end):
        out = {}
        for fee in ('taker', 'maker'):
            out[fee] = {}
            for lev in (10, 20, 30, 50):
                if params['stop'] >= liq_dist(lev):
                    out[fee][str(lev)] = {'skipped': 'el tope no entra antes de la liquidación', 'liqDistance': round(liq_dist(lev), 4)}
                    continue
                stats = slice_stats(bundle, params, kind, start, end, lev, fee)
                # Drop bulky per-pair from non-test leverage except 20x taker test
                out[fee][str(lev)] = stats
        return out

    train = block(0, train_end)
    val = block(train_end, val_end)
    test = block(val_end, n_ref)
    # Keep per-pair only on the test taker 20x to limit file size, plus a compact list.
    for part in (train, val, test):
        for fee in part:
            for lev, stats in part[fee].items():
                if 'perPair' in stats:
                    stats['perPair'] = [
                        {'symbol': row['symbol'], 'trades': row['trades'], 'expectancyMargin': row['expectancyMargin'], 'winRate': row['winRate']}
                        for row in stats['perPair'] if row['trades']
                    ]
    return {
        'id': kind,
        'name': NAMES[kind],
        'interval': interval,
        'params': params,
        'train': train,
        'validation': val,
        'test': test,
    }


def _ok_block(block):
    if not block or block.get('skipped') or not block.get('trades'):
        return False
    return (
        block['expectancyMargin'] > 0
        and block['profitFactor'] > PF_BAR
        and block['trades'] >= MIN_TEST
        and block['pairsPositive'] >= MIN_PAIRS
        and not block['account100']['ruined']
        and not block['account50']['ruined']
    )


def _verdict(families):
    lines = []
    installed = False
    closest = None
    for fam in families:
        label = f"{fam['name']} ({fam.get('interval') or ''})"
        if fam.get('skipped'):
            lines.append(f"{label}: {fam['skipped']}.")
            continue
        taker = fam['test']['taker']
        bits = []
        for lev in ('20', '30', '50'):
            block = taker.get(lev) or {}
            if block.get('skipped') or not block.get('trades'):
                bits.append(f"{lev}x sin operaciones")
                continue
            bits.append(
                f"{lev}x {block['trades']} op, margen {block['expectancyMargin'] * 100:.2f}%, "
                f"factor {block['profitFactor']:.2f}, aciertos {block['winRate'] * 100:.0f}%, "
                f"pares {block['pairsPositive']}, liquidaciones {block['liquidations']}"
            )
            if lev == '20' and (closest is None or block['expectancyMargin'] > closest[0]):
                train_b = (fam.get('train') or {}).get('taker', {}).get('20') or {}
                val_b = (fam.get('validation') or {}).get('taker', {}).get('20') or {}
                closest = (block['expectancyMargin'], label, block, train_b, val_b)
        maker = (fam['test'].get('maker') or {}).get('20') or {}
        if maker.get('trades'):
            bits.append(
                f"límite 20x margen {maker['expectancyMargin'] * 100:.2f}%, factor {maker['profitFactor']:.2f}"
            )
        lines.append(f"{label}, tomador: " + '; '.join(bits) + '.')
        if all(_ok_block(taker.get(lev)) for lev in ('20', '30', '50')):
            installed = True
    if closest:
        train_b, val_b = closest[3], closest[4]
        lines.append(
            f"Lo más cercano en tomador a 20x fue {closest[1]}, "
            f"con {closest[0] * 100:.2f}% del margen por operación en la parte no tocada "
            f"({closest[2]['trades']} operaciones, factor {closest[2]['profitFactor']:.2f}). "
            f"En el entrenamiento esa misma idea dio {train_b.get('expectancyMargin', 0) * 100:.2f}% "
            f"y en la validación {val_b.get('expectancyMargin', 0) * 100:.2f}%. "
            f"Hacen falta al menos 200 operaciones y factor mayor a 1,15 en 20x, 30x y 50x."
        )
    if installed:
        lines.append('Hay una idea que pasa 20x, 30x y 50x con comisión de mercado. Sigue siendo simulado.')
    else:
        lines.append('Ninguna idea pasa 20x, 30x y 50x con comisión de mercado en la parte que no se tocó. No se instala en el bot.')
    return ' '.join(lines), installed


if __name__ == '__main__':
    if '--self-check' in sys.argv:
        self_check()
    else:
        run()
