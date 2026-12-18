#!/usr/bin/env python3
"""Wide-universe sniper shorts on extreme spikes. Paper research only.

60% train chooses the parameters. 20% validation only screens them.
The last 20% is scored once and never used to pick a setting.

  python3 scripts/train_sniper_wide.py --self-check
  python3 scripts/train_sniper_wide.py

Does not send exchange orders.
"""

import csv
import io
import json
import os
import sys
import zipfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote
from urllib.request import Request, urlopen

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.environ.get('TRAIN_CACHE', '/tmp/bn-vision')
OUT = os.path.join(ROOT, 'data', 'training', 'train-sniper-wide-20261217.json')
PUBLIC = os.path.join(ROOT, 'public', 'data', 'train-sniper-wide-20261217.json')

MONTHS = ['2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11']
MMR = 0.004
TAKER = 0.0005
MAKER = 0.0002
SLIP = 0.0002
THROUGH = 1.0002
TP_THROUGH = 0.9998
MAX_OPEN = 4
MIN_TRAIN = 80
MIN_TEST = 150
MIN_PAIRS = 15
MIN_POSITIVE = 8
PF_BAR = 1.15
MIN_FILL = 0.20
TARGET_PAIRS = 100
# Chosen before any test result existed.
SELECT_LEV = 20

# Stock, index and commodity contracts. They trade a lot, and they are not the
# altcoin squeezes this search is about.
TRADFI = {
    'SOXL', 'SOXS', 'TQQQ', 'SQQQ', 'QQQ', 'SPY', 'UVXY', 'EWY', 'SPCX', 'KORU',
    'CSOPSKHYNIX2L', 'NVDA', 'AMD', 'INTC', 'MU', 'MUU', 'GOOGL', 'AAPL', 'MSFT',
    'AMZN', 'META', 'TSLA', 'AVGO', 'ORCL', 'PLTR', 'TSM', 'ARM', 'DELL', 'WDC',
    'BABA', 'HOOD', 'COIN', 'CRCL', 'MSTR', 'NBIS', 'CRWV', 'RKLB', 'AXTI', 'AAOI',
    'MRVL', 'MVLL', 'INTW', 'SNDK', 'SKHYNIX', 'SKHY', 'ZHONGJI', 'SAMSUNG', 'DRAM',
    'XAU', 'XAG', 'CL', 'BZ', 'NATGAS', 'IREN', 'BMNR', 'SKDD',
}

STABLES = {
    'USDC', 'FDUSD', 'TUSD', 'USDP', 'DAI', 'BUSD', 'USDE', 'USD1', 'BFUSD',
    'EUR', 'EURI', 'USDS', 'RLUSD', 'USDD', 'GUSD', 'AEUR', 'EURC', 'USD0',
    'USDY', 'USDG', 'USTC', 'USDBRL', 'USDEX', 'FDUSD', 'TUSD', 'PYUSD',
}

STOPS = (0.008, 0.012, 0.020, 0.030)
TARGETS = (0.016, 0.030, 0.050)
HOLDS = (6, 12, 24)
EXPIRY = (1, 2, 3)
OFFSET = (0.0, 0.002)
RISK = [
    (stop, target, hold, expiry, offset)
    for stop in STOPS
    for target in TARGETS if target > stop
    for hold in HOLDS
    for expiry in EXPIRY
    for offset in OFFSET
]


def _get(url):
    req = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    with urlopen(req, timeout=40) as resp:
        return resp.read()


def _zip_rows(url):
    os.makedirs(CACHE, exist_ok=True)
    if '/fundingRate/' in url:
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
        try:
            os.remove(path)
        except OSError:
            pass
        return None, str(exc)[:120]
    rows = []
    for row in csv.reader(io.StringIO(text)):
        if not row or not row[0] or row[0][0].isalpha():
            continue
        rows.append(row)
    return rows, None


def list_usdt_bases():
    bases = []
    marker = None
    ns = {'s': 'http://s3.amazonaws.com/doc/2006-03-01/'}
    while True:
        url = (
            'https://s3-ap-northeast-1.amazonaws.com/data.binance.vision'
            '?delimiter=/&prefix=data/futures/um/monthly/klines/'
        )
        if marker:
            url += '&marker=' + quote(marker, safe='')
        root = ET.fromstring(_get(url))
        for node in root.findall('s:CommonPrefixes/s:Prefix', ns):
            name = node.text.rstrip('/').split('/')[-1]
            if name.endswith('USDT'):
                base = name[:-4]
                if base not in STABLES and base not in TRADFI:
                    bases.append(base)
        truncated = (root.findtext('s:IsTruncated', default='', namespaces=ns) or '').lower() == 'true'
        marker = root.findtext('s:NextMarker', default='', namespaces=ns)
        if not truncated or not marker:
            break
    # Keep order, drop duplicates.
    seen = set()
    out = []
    for base in bases:
        if base not in seen:
            seen.add(base)
            out.append(base)
    return out


def november_quote_volume(symbol):
    url = (
        'https://data.binance.vision/data/futures/um/monthly/klines/'
        f'{symbol}USDT/5m/{symbol}USDT-5m-2026-11.zip'
    )
    rows, _err = _zip_rows(url)
    if not rows:
        return 0.0
    total = 0.0
    for row in rows:
        try:
            total += float(row[7])
        except (ValueError, IndexError):
            continue
    return total


def load_klines(symbol):
    pair = symbol + 'USDT'
    bars = []
    missing = []
    for month in MONTHS:
        url = (
            'https://data.binance.vision/data/futures/um/monthly/klines/'
            f'{pair}/5m/{pair}-5m-{month}.zip'
        )
        rows, _err = _zip_rows(url)
        if not rows:
            missing.append(month)
            continue
        for row in rows:
            try:
                bars.append((
                    int(float(row[0])), float(row[1]), float(row[2]),
                    float(row[3]), float(row[4]), float(row[5]),
                ))
            except (ValueError, IndexError):
                continue
    if not bars:
        return None, missing
    bars.sort()
    arr = np.array(bars, dtype=np.float64)
    _, idx = np.unique(arr[:, 0], return_index=True)
    arr = arr[np.sort(idx)]
    data = {
        't': arr[:, 0].astype(np.int64),
        'o': arr[:, 1], 'h': arr[:, 2], 'l': arr[:, 3], 'c': arr[:, 4], 'v': arr[:, 5],
    }
    return data, missing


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
    if not pts:
        return np.array([], dtype=np.int64), np.array([])
    pts.sort()
    arr = np.array(pts, dtype=np.float64)
    return arr[:, 0].astype(np.int64), arr[:, 1]


def covered_pct(bar_t, src_t):
    if len(bar_t) == 0 or len(src_t) == 0:
        return 0.0
    idx = np.searchsorted(src_t, bar_t, side='right') - 1
    return round(float(np.mean(idx >= 0) * 100), 2)


def missing_candle_pct(data):
    if data is None or len(data['t']) < 2:
        return 100.0
    start, end = int(data['t'][0]), int(data['t'][-1])
    expected = max(1, int((end - start) / 300_000) + 1)
    return max(0.0, (expected - len(data['t'])) / expected * 100)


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


def ema(x, n):
    out = np.empty_like(x)
    out[0] = x[0]
    alpha = 2 / (n + 1)
    for i in range(1, len(x)):
        out[i] = out[i - 1] + alpha * (x[i] - out[i - 1])
    return out


def roll_max(x, n):
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    win = sliding_window_view(x, n)
    out[n - 1:] = win.max(axis=1)
    return np.roll(out, 1)


def roll_median(x, n):
    out = np.full(len(x), np.nan)
    if len(x) <= n:
        return out
    from numpy.lib.stride_tricks import sliding_window_view
    win = sliding_window_view(x, n)
    out[n - 1:] = np.median(win, axis=1)
    return np.roll(out, 1)


def roll_vwap(h, l, c, v, n):
    typical = (h + l + c) / 3.0
    pv = np.cumsum(typical * v)
    vv = np.cumsum(v)
    out = np.full(len(c), np.nan)
    if len(c) <= n:
        return out
    vol = vv[n:] - vv[:-n]
    out[n:] = (pv[n:] - pv[:-n]) / np.maximum(vol, 1e-12)
    return out


def enrich(raw, slow):
    h, l, c, v = raw['h'], raw['l'], raw['c'], raw['v']
    return {
        't': raw['t'], 'o': raw['o'], 'h': h, 'l': l, 'c': c, 'v': v,
        'atr': atr(h, l, c),
        'vol_med': roll_median(v, slow),
        'ema': ema(c, slow),
        'vwap': roll_vwap(h, l, c, v, slow),
    }


def to_15m(d5):
    t = d5['t']
    bucket = t // 900_000
    if len(t) == 0:
        return None, np.array([], dtype=np.int64)
    change = np.flatnonzero(np.diff(bucket)) + 1
    starts = np.r_[0, change]
    ends = np.r_[change, len(t)]
    rows = []
    maps = []
    o, h, l, c, v = d5['o'], d5['h'], d5['l'], d5['c'], d5['v']
    for s, e in zip(starts, ends):
        if e - s < 3 or (int(t[s]) % 900_000) != 0:
            continue
        rows.append((int(t[s]), float(o[s]), float(h[s:e].max()), float(l[s:e].min()), float(c[e - 1]), float(v[s:e].sum())))
        maps.append(int(e - 1))
    if not rows:
        return None, np.array([], dtype=np.int64)
    arr = np.array(rows, dtype=np.float64)
    raw = {
        't': arr[:, 0].astype(np.int64),
        'o': arr[:, 1], 'h': arr[:, 2], 'l': arr[:, 3], 'c': arr[:, 4], 'v': arr[:, 5],
    }
    return enrich(raw, 16), np.array(maps, dtype=np.int64)


def _wick(d):
    span = np.maximum(d['h'] - d['l'], 1e-12)
    return (d['h'] - np.maximum(d['c'], d['o'])) / span


def sig_wick(d, bars, move, vol_k):
    prev = np.roll(d['c'], bars)
    prev[:bars] = np.nan
    chg = (d['c'] - prev) / np.maximum(np.abs(prev), 1e-12)
    vol_ok = d['v'] > (vol_k * np.nan_to_num(d['vol_med'], nan=np.inf))
    sig = (chg >= move) & (_wick(d) >= 0.50) & vol_ok
    sig[:max(bars, 20)] = False
    sig[-1] = False
    return sig


def sig_stretch(d, k, basis):
    base = d['ema'] if basis == 'ema' else d['vwap']
    stretch = (d['c'] - base) / np.maximum(d['atr'], 1e-12)
    prev = np.roll(d['c'], 1)
    sig = (stretch >= k) & (d['c'] < d['o']) & (d['c'] < prev) & (_wick(d) >= 0.35)
    sig[:20] = False
    sig[-1] = False
    return sig


def sig_climax(d, bars, move):
    """The pump is already in. This bar is the first lower high that closes down."""
    prev_c = np.roll(d['c'], 1)
    base = np.roll(d['c'], bars + 1)
    base[:bars + 1] = np.nan
    chg = (prev_c - base) / np.maximum(np.abs(base), 1e-12)
    prev_h = np.roll(d['h'], 1)
    prev_v = np.roll(d['v'], 1)
    vol_ref = np.nan_to_num(d['vol_med'], nan=np.inf)
    vol_ok = np.maximum(d['v'], prev_v) > (2.0 * vol_ref)
    sig = (chg >= move) & (d['h'] < prev_h) & (d['c'] < prev_c) & vol_ok
    sig[:max(bars + 1, 20)] = False
    sig[-1] = False
    return sig


def sig_fakeout(d, vol_k, day_bars):
    prior = roll_max(d['h'], day_bars)
    vol_ok = d['v'] > (vol_k * np.nan_to_num(d['vol_med'], nan=np.inf))
    sig = (d['h'] > prior) & (d['c'] < prior) & vol_ok & (_wick(d) >= 0.35)
    sig[:max(day_bars, 20)] = False
    sig[-1] = False
    return sig


FAMILIES = {
    'wick5': {
        'name': 'Mecha de rechazo tras una suba extrema',
        'interval': '5m',
        'grid': [{'bars': b, 'move': m, 'vol': v} for b in (3, 12) for m in (0.04, 0.08, 0.12) for v in (3.0, 5.0)],
    },
    'wick15': {
        'name': 'Mecha de rechazo tras una suba extrema',
        'interval': '15m',
        'grid': [{'bars': b, 'move': m, 'vol': v} for b in (3, 12) for m in (0.04, 0.08, 0.12) for v in (3.0, 5.0)],
    },
    'stretch5': {
        'name': 'Precio demasiado estirado',
        'interval': '5m',
        'grid': [{'k': k, 'basis': b} for k in (4.0, 6.0, 8.0) for b in ('ema', 'vwap')],
    },
    'stretch15': {
        'name': 'Precio demasiado estirado',
        'interval': '15m',
        'grid': [{'k': k, 'basis': b} for k in (4.0, 6.0, 8.0) for b in ('ema', 'vwap')],
    },
    'climax15': {
        'name': 'Suba de varias horas que se frena',
        'interval': '15m',
        'grid': [{'bars': b, 'move': m} for b in (4, 8, 16) for m in (0.10, 0.20)],
    },
    'fake5': {
        'name': 'Falsa rotura del máximo del día',
        'interval': '5m',
        'grid': [{'vol': v} for v in (3.0, 5.0)],
    },
    'fake15': {
        'name': 'Falsa rotura del máximo del día',
        'interval': '15m',
        'grid': [{'vol': v} for v in (3.0, 5.0)],
    },
}


def make_signal(kind, d, params):
    if kind.startswith('wick'):
        return sig_wick(d, params['bars'], params['move'], params['vol'])
    if kind.startswith('stretch'):
        return sig_stretch(d, params['k'], params['basis'])
    if kind.startswith('climax'):
        return sig_climax(d, params['bars'], params['move'])
    day = 96 if kind.endswith('15') else 288
    return sig_fakeout(d, params['vol'], day)


def liq_dist(lev):
    return 1.0 / lev - MMR


def simulate(d5, sig, stop, target, hold, lev, fee_mode, expiry, offset, start, end):
    """Returns fills, attempted orders, and raw signals inside [start, end)."""
    dist = liq_dist(lev)
    use = sig.copy()
    use[:start] = False
    use[end:] = False
    raw = int(use.sum())
    if stop >= dist or raw == 0:
        return [], 0, raw
    o, h, l, c, t = d5['o'], d5['h'], d5['l'], d5['c'], d5['t']
    last = end - 1
    idx = np.flatnonzero(use)
    trades = []
    attempted = 0
    nxt = start
    for i in idx:
        if i < nxt or i >= last:
            continue
        attempted += 1
        if fee_mode == 'limit':
            limit = c[i] * (1.0 + offset)
            filled_at = None
            expire_at = min(last, i + expiry)
            for j in range(i + 1, expire_at + 1):
                if h[j] >= limit * THROUGH:
                    filled_at = j
                    break
            if filled_at is None:
                nxt = expire_at + 1
                continue
            entry = limit
            fee_in = MAKER
            j0 = filled_at
        else:
            j0 = i + 1
            if j0 > last:
                nxt = end
                continue
            entry = o[j0] * (1.0 - SLIP)
            fee_in = TAKER
        if entry <= 0:
            nxt = j0 + 1
            continue
        stop_px = entry * (1.0 + stop)
        tp_px = entry * (1.0 - target)
        liq_px = entry * (1.0 + dist)
        exit_px = None
        reason = None
        fee_out = TAKER
        walk_last = min(last, j0 + hold - 1)
        exit_i = walk_last
        for j in range(j0, walk_last + 1):
            hit_stop = h[j] >= stop_px
            hit_liq = h[j] >= liq_px
            if hit_stop or hit_liq:
                if hit_stop and stop_px <= liq_px:
                    exit_px = stop_px * (1.0 + SLIP)
                    reason = 'tope'
                else:
                    exit_px = liq_px
                    reason = 'liquidacion'
                fee_out = TAKER
                exit_i = j
                break
            hit_tp = l[j] <= tp_px * (TP_THROUGH if fee_mode == 'limit' else 1.0)
            if hit_tp:
                if fee_mode == 'limit':
                    exit_px = tp_px
                    fee_out = MAKER
                else:
                    exit_px = tp_px * (1.0 + SLIP)
                    fee_out = TAKER
                reason = 'objetivo'
                exit_i = j
                break
        if exit_px is None:
            exit_px = c[walk_last] * (1.0 + SLIP)
            reason = 'tiempo'
            fee_out = TAKER
            exit_i = walk_last
        if reason == 'liquidacion':
            frac = None
            liquidated = True
        else:
            frac = (entry - exit_px) / entry - fee_in - fee_out
            liquidated = False
        trades.append({
            'entry_t': int(t[j0]),
            'exit_t': int(t[exit_i]),
            'frac': frac,
            'liquidated': liquidated,
            'reason': reason,
            'holdMin': (exit_i - j0 + 1) * 5,
            'win': (not liquidated) and frac > 0,
        })
        nxt = exit_i + 1
    return trades, attempted, raw


def pack(trades, lev):
    n = len(trades)
    empty = {
        'trades': 0, 'winRate': 0.0, 'expectancyNotional': 0.0, 'expectancyMargin': 0.0,
        'profitFactor': 0.0, 'avgWin': 0.0, 'avgLoss': 0.0, 'liquidations': 0,
        'medianHoldMin': 0.0, 'pairs': 0, 'pairsPositive': 0,
    }
    if n == 0:
        return empty
    fracs = []
    margin_rets = []
    wins = []
    losses = []
    liq = 0
    holds = []
    by_sym = {}
    for tr in trades:
        holds.append(tr['holdMin'])
        by_sym.setdefault(tr['symbol'], []).append(tr)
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
    positive = 0
    for rows in by_sym.values():
        if len(rows) < 3:
            continue
        rets = [(-1.0 if tr['liquidated'] else tr['frac'] * lev) for tr in rows]
        if sum(rets) / len(rets) > 0:
            positive += 1
    return {
        'trades': n,
        'winRate': sum(1 for tr in trades if tr['win']) / n,
        'expectancyNotional': (sum(fracs) / n) if fracs else 0.0,
        'expectancyMargin': sum(margin_rets) / n,
        'profitFactor': (gross_p / gross_l) if gross_l else (99.0 if gross_p else 0.0),
        'avgWin': (sum(wins) / len(wins)) if wins else 0.0,
        'avgLoss': (sum(losses) / len(losses)) if losses else 0.0,
        'liquidations': liq,
        'medianHoldMin': float(np.median(holds)),
        'pairs': len(by_sym),
        'pairsPositive': positive,
    }


def account(trades, start, lev):
    free = float(start)
    open_pos = []
    peak = float(start)
    max_dd = 0.0
    ruined = False
    taken = 0
    skipped = 0

    def equity():
        return free + sum(item[1] for item in open_pos)

    def mark_dd():
        nonlocal peak, max_dd
        eq = equity()
        peak = max(peak, eq)
        if peak:
            max_dd = max(max_dd, (peak - eq) / peak)

    def release_until(when):
        nonlocal free, open_pos
        still = []
        for exit_t, margin, pnl in open_pos:
            if exit_t <= when:
                free += margin + pnl
            else:
                still.append((exit_t, margin, pnl))
        open_pos = still

    for tr in sorted(trades, key=lambda item: (item['entry_t'], item['symbol'])):
        release_until(tr['entry_t'])
        mark_dd()
        eq = equity()
        if eq < 10:
            ruined = True
            break
        if len(open_pos) >= MAX_OPEN:
            skipped += 1
            continue
        margin = min(0.20 * eq, 25.0)
        if margin <= 0 or margin > free + 1e-9:
            skipped += 1
            continue
        free -= margin
        if tr['liquidated'] or tr['frac'] is None:
            pnl = -margin
        else:
            pnl = margin * lev * tr['frac']
        open_pos.append((tr['exit_t'], margin, pnl))
        taken += 1
        mark_dd()
    release_until(10 ** 18)
    mark_dd()
    if equity() < 10:
        ruined = True
    ret = (equity() - start) / start if start else 0.0
    return {
        'netReturn': ret,
        'maxDrawdown': max_dd,
        'ruined': ruined,
        'end': equity(),
        'taken': taken,
        'skippedCapacity': skipped,
    }


def slice_book(bundle, kind, params, risk, start, end, lev, fee_mode):
    stop, target, hold, expiry, offset = risk
    pooled = []
    attempted = 0
    raw = 0
    per = {}
    if stop >= liq_dist(lev):
        return {
            'skipped': 'el tope no entra antes de la liquidación',
            'liqDistance': round(liq_dist(lev), 4),
        }
    for sym, d5, sig in bundle:
        trades, att, raw_n = simulate(d5, sig, stop, target, hold, lev, fee_mode, expiry, offset, start, end)
        attempted += att
        raw += raw_n
        for tr in trades:
            tr['symbol'] = sym
        per[sym] = trades
        pooled.extend(trades)
    stats = pack(pooled, lev)
    stats['signals'] = raw
    stats['attempted'] = attempted
    stats['fillRate'] = (stats['trades'] / attempted) if attempted else 0.0
    stats['account50'] = account(pooled, 50, lev)
    stats['account100'] = account(pooled, 100, lev)
    rows = []
    for sym, trades_sym in per.items():
        if not trades_sym:
            continue
        one = pack(trades_sym, lev)
        rows.append({'symbol': sym, 'trades': one['trades'], 'expectancyMargin': one['expectancyMargin'], 'winRate': one['winRate']})
    rows.sort(key=lambda item: -item['expectancyMargin'])
    stats['perPair'] = rows
    return stats


def _passes(block):
    if not block or block.get('skipped') or not block.get('trades'):
        return False
    a50 = block.get('account50') or {}
    a100 = block.get('account100') or {}
    return (
        block['expectancyMargin'] > 0
        and block['profitFactor'] > PF_BAR
        and block['trades'] >= MIN_TEST
        and block['pairs'] >= MIN_PAIRS
        and block['pairsPositive'] >= MIN_POSITIVE
        and block.get('fillRate', 0) >= MIN_FILL
        and a50.get('netReturn', -1) > 0 and not a50.get('ruined')
        and a100.get('netReturn', -1) > 0 and not a100.get('ruined')
    )


def _positive_split(block):
    if not block or block.get('skipped'):
        return False
    a100 = block.get('account100') or {}
    return block.get('expectancyMargin', 0) > 0 and a100.get('netReturn', -1) > 0 and not a100.get('ruined')


def _scrub(obj):
    if isinstance(obj, float):
        if obj != obj or obj in (float('inf'), float('-inf')):
            return None
        return round(obj, 6)
    if isinstance(obj, dict):
        return {k: _scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        return round(float(obj), 6)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    return obj


def self_check():
    n = 30
    d = {
        't': np.arange(n) * 300_000,
        'o': np.full(n, 100.0),
        'h': np.full(n, 100.01),
        'l': np.full(n, 99.99),
        'c': np.full(n, 100.0),
    }
    sig = np.zeros(n, dtype=bool)
    sig[4] = True
    # Does not trade through the limit.
    missed, att, raw = simulate(d, sig, 0.008, 0.02, 6, 20, 'limit', 2, 0.0, 0, n)
    assert missed == [] and att == 1 and raw == 1, (missed, att, raw)
    d['h'][5] = 100.05
    d['l'][5] = 99.0
    d['h'][6] = 101.2
    d['l'][6] = 97.0
    stopped, _att, _raw = simulate(d, sig, 0.008, 0.02, 6, 20, 'limit', 2, 0.0, 0, n)
    assert stopped and stopped[0]['reason'] == 'tope', stopped
    # Maker target needs a print through the price, and the stop is not touched.
    d['h'][6] = 100.2
    d['l'][6] = 97.99
    no_tp, _, _ = simulate(d, sig, 0.012, 0.02, 6, 20, 'limit', 1, 0.0, 0, n)
    assert no_tp and no_tp[0]['reason'] != 'objetivo', no_tp
    d['l'][6] = 97.90
    yes, _, _ = simulate(d, sig, 0.012, 0.02, 6, 20, 'limit', 1, 0.0, 0, n)
    assert yes and yes[0]['reason'] == 'objetivo', yes
    assert abs(liq_dist(50) - 0.016) < 1e-9
    # 15m buckets from aligned 5m bars.
    raw = {
        't': np.arange(6) * 300_000,
        'o': np.arange(6, dtype=float) + 1,
        'h': np.arange(6, dtype=float) + 2,
        'l': np.arange(6, dtype=float),
        'c': np.arange(6, dtype=float) + 1.5,
        'v': np.ones(6),
    }
    m15, maps = to_15m(raw)
    assert m15 is not None and len(m15['c']) == 2 and list(maps) == [2, 5], (None if m15 is None else len(m15['c']), maps)
    # Four slots, fifth signal is left out.
    base = []
    for k in range(5):
        base.append({
            'symbol': f'S{k}', 'entry_t': 1_000 + k, 'exit_t': 50_000,
            'frac': 0.01, 'liquidated': False, 'reason': 'objetivo', 'holdMin': 5, 'win': True,
        })
    booked = account(base, 100, 20)
    assert booked['taken'] == 4 and booked['skippedCapacity'] == 1, booked
    assert booked['ruined'] is False and booked['end'] > 100
    print(json.dumps({'selfCheck': 'ok', 'reason': stopped[0]['reason'], 'taken': booked['taken']}))


def select_universe():
    print('listando contratos', flush=True)
    bases = list_usdt_bases()
    print('candidatos', len(bases), flush=True)
    volumes = {}

    def one(symbol):
        return symbol, november_quote_volume(symbol)

    with ThreadPoolExecutor(max_workers=12) as pool:
        done = 0
        for symbol, vol in pool.map(one, bases):
            volumes[symbol] = vol
            done += 1
            if done % 100 == 0:
                print('volumen noviembre', done, flush=True)
    ranked = [sym for sym, vol in sorted(volumes.items(), key=lambda item: -item[1]) if vol > 0]
    print('con noviembre', len(ranked), 'tope', ranked[:8], flush=True)
    chosen = []
    cover = []
    for symbol in ranked:
        if len(chosen) >= TARGET_PAIRS:
            break
        data, missing = load_klines(symbol)
        miss = missing_candle_pct(data)
        if data is None or missing or miss > 1.0:
            continue
        start_ms = int(data['t'][0])
        end_ms = int(data['t'][-1])
        june1 = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)
        nov30 = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
        # A full June zip can still belong to a coin that listed days later.
        if start_ms > june1 + 86_400_000 or end_ms < nov30:
            continue
        chosen.append(symbol)
        start = datetime.fromtimestamp(int(data['t'][0]) / 1000, timezone.utc).date().isoformat()
        end = datetime.fromtimestamp(int(data['t'][-1]) / 1000, timezone.utc).date().isoformat()
        cover.append({
            'symbol': symbol,
            'from': start,
            'to': end,
            'bars': int(len(data['t'])),
            'missingPct': round(miss, 4),
            'novQuoteVolume': round(volumes[symbol], 0),
        })
        if len(chosen) % 10 == 0:
            print('pares completos', len(chosen), symbol, flush=True)
    return chosen, cover, volumes


def run():
    symbols, cover, _volumes = select_universe()
    print('universo', len(symbols), flush=True)
    if len(symbols) < 80:
        raise SystemExit(f'solo {len(symbols)} pares completos')
    prepared = []
    fund_cover = []
    for symbol in symbols:
        data, _missing = load_klines(symbol)
        d5 = enrich(data, 48)
        d15, maps = to_15m(data)
        ft, fv = load_funding(symbol)
        fund_cover.append(covered_pct(data['t'], ft))
        prepared.append({'symbol': symbol, 'd5': d5, 'd15': d15, 'maps': maps, 'n': len(d5['c'])})
        print(symbol, '5m', len(d5['c']), '15m', 0 if d15 is None else len(d15['c']), 'funding', fund_cover[-1], flush=True)
    n_ref = min(item['n'] for item in prepared)
    train_end = int(n_ref * 0.60)
    val_end = int(n_ref * 0.80)
    families = []
    adopted = []
    for kind, spec in FAMILIES.items():
        print(kind, 'señales', len(spec['grid']), flush=True)
        bundle = []
        interval = spec['interval']
        for item in prepared:
            if interval == '15m':
                if item['d15'] is None:
                    continue
                frame = item['d15']
            else:
                frame = item['d5']
            bundle.append((item['symbol'], frame, item['d5'], item['maps'], interval))
        # Signals depend on the raw params. Build them inside choose via a cache.
        cached = {}

        def signal_for(raw):
            key = json.dumps(raw, sort_keys=True)
            if key in cached:
                return cached[key]
            out = []
            for sym, frame, d5, maps, _interval in bundle:
                sig_tf = make_signal(kind, frame, raw)
                if interval == '15m':
                    sig = np.zeros(len(d5['c']), dtype=bool)
                    valid = maps < len(sig)
                    sig[maps[valid]] = sig_tf[valid]
                else:
                    sig = sig_tf
                out.append((sym, frame, d5, sig))
            cached[key] = out
            return out

        best = None
        best_score = None
        for raw in spec['grid']:
            rows = signal_for(raw)
            print(kind, raw, 'probando riesgo', flush=True)
            for risk in RISK:
                if risk[0] >= liq_dist(SELECT_LEV):
                    continue
                pooled = []
                for sym, _frame, d5, sig in rows:
                    trades, _att, _raw_n = simulate(
                        d5, sig, risk[0], risk[1], risk[2], SELECT_LEV, 'limit', risk[3], risk[4], 0, train_end,
                    )
                    for tr in trades:
                        tr['symbol'] = sym
                    pooled.extend(trades)
                if len(pooled) < MIN_TRAIN:
                    continue
                score = pack(pooled, SELECT_LEV)['expectancyMargin']
                if best_score is None or score > best_score:
                    best_score = score
                    best = (raw, risk, score)
        if best is None:
            families.append({
                'id': kind, 'name': spec['name'], 'interval': interval,
                'skipped': 'pocas operaciones llenadas en el entrenamiento',
            })
            print(kind, 'sin muestra', flush=True)
            continue
        raw, risk, score = best
        print(kind, 'elegido', raw, risk, round(score, 5), flush=True)
        rows = signal_for(raw)
        book = [(sym, d5, sig) for sym, _frame, d5, sig in rows]
        params = dict(raw)
        params.update({
            'stop': risk[0], 'target': risk[1], 'hold': risk[2],
            'expiry': risk[3], 'offset': risk[4],
        })

        def block(start, end):
            out = {}
            for fee in ('limit', 'taker'):
                out[fee] = {}
                for lev in (10, 20, 30, 50):
                    out[fee][str(lev)] = slice_book(book, kind, params, risk, start, end, lev, fee)
            return out

        train = block(0, train_end)
        val = block(train_end, val_end)
        test = block(val_end, n_ref)
        fam = {
            'id': kind,
            'name': spec['name'],
            'interval': interval,
            'params': params,
            'trainScore': score,
            'train': train,
            'validation': val,
            'test': test,
        }
        families.append(fam)
        for lev in ('10', '20', '30', '50'):
            limit_train = train['limit'][lev]
            limit_val = val['limit'][lev]
            limit_test = test['limit'][lev]
            if _positive_split(limit_train) and _positive_split(limit_val) and _passes(limit_test):
                adopted.append({
                    'id': kind,
                    'name': spec['name'],
                    'interval': interval,
                    'leverage': int(lev),
                    'fee': 'limit',
                    'validationExpectancy': limit_val['expectancyMargin'],
                })
    adopted.sort(key=lambda row: -row['validationExpectancy'])
    verdict, installed = _verdict(families, adopted)
    # Funding coverage is the share of 5m bars with a funding print at or before them.
    summary = _scrub({
        'id': 'train-sniper-wide-20261217',
        'generatedAt': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'installed': installed,
        'adopted': adopted if installed else [],
        'paperOnly': True,
        'universe': {
            'pairs': len(symbols),
            'symbols': symbols,
            'from': min(row['from'] for row in cover),
            'to': max(row['to'] for row in cover),
            'bars': int(sum(row['bars'] for row in cover)),
            'missingPct': round(sum(row['missingPct'] for row in cover) / len(cover), 4),
            'fundingCoveredPct': round(sum(fund_cover) / len(fund_cover), 2) if fund_cover else 0,
        },
        'rule': (
            '60% entrena, 20% valida, 20% no se toca. El parámetro sale solo del entrenamiento, '
            'con órdenes límite y 20x. La validación solo confirma. Se adopta un apalancamiento '
            'solo si entrenamiento, validación y prueba ganan, y en la prueba el factor supera 1,15, '
            'hay al menos 150 llenados, 15 monedas, 8 de ellas a favor, el llenado es de al menos 20%, '
            'y ni la cuenta de 50 ni la de 100 se funden.'
        ),
        'costs': {
            'limit': 'Entrada y objetivo a 0,02%. El tope y la liquidación pagan 0,05% y 0,02% de deslizamiento. La orden límite solo se llena si el precio pasa el nivel.',
            'taker': '0,05% y 0,02% de deslizamiento por lado, para comparar.',
            'isolated': 'Cada operación arriesga el 20% de la cuenta, con tope de 25 USDT. Como máximo 4 cortos abiertos a la vez.',
            'liquidation': 'Distancia = 1/apalancamiento − 0,4%. 50x queda en 1,6%, 30x en 2,9%, 20x en 4,6%, 10x en 9,6%.',
        },
        'coverage': cover,
        'families': families,
        'verdict': verdict,
    })
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    os.makedirs(os.path.dirname(PUBLIC), exist_ok=True)
    blob = json.dumps(summary, ensure_ascii=False)
    for path in (OUT, PUBLIC):
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(blob)
    print('wrote', OUT, 'pairs', len(symbols), 'installed', installed, 'adopted', len(adopted))


def _line(fam, split_name, fee, lev):
    block = fam[split_name][fee].get(lev) or {}
    if block.get('skipped'):
        return f'{lev}x tope fuera de la liquidación'
    if not block.get('trades'):
        return f'{lev}x sin llenados'
    a100 = block['account100']
    return (
        f"{lev}x {block['trades']} op, margen {block['expectancyMargin'] * 100:.2f}%, "
        f"factor {block['profitFactor']:.2f}, llenado {block['fillRate'] * 100:.0f}%, "
        f"monedas {block['pairs']}, cuenta de 100 {a100['netReturn'] * 100:.1f}%"
        f"{', fundida' if a100['ruined'] else ''}"
    )


def _verdict(families, adopted):
    lines = []
    closest = None
    for fam in families:
        label = f"{fam['name']} ({fam.get('interval') or ''})"
        if fam.get('skipped'):
            lines.append(f'{label}: {fam["skipped"]}.')
            continue
        for split, title in (('train', 'entrenamiento'), ('validation', 'validación'), ('test', 'prueba')):
            bits = [_line(fam, split, 'limit', lev) for lev in ('10', '20', '30', '50')]
            lines.append(f'{label}, límite, {title}: ' + '; '.join(bits) + '.')
        lines.append(f'{label}, tomador, prueba, 20x: {_line(fam, "test", "taker", "20")}.')
        test20 = fam['test']['limit'].get('20') or {}
        if test20.get('trades') and (closest is None or test20['expectancyMargin'] > closest[0]):
            train20 = fam['train']['limit'].get('20') or {}
            val20 = fam['validation']['limit'].get('20') or {}
            closest = (test20['expectancyMargin'], label, test20, train20, val20)
    if closest:
        lines.append(
            f"Lo más cercano con límite a 20x en la prueba fue {closest[1]}, "
            f"con {closest[0] * 100:.2f}% del margen por operación "
            f"({closest[2]['trades']} llenados, factor {closest[2]['profitFactor']:.2f}, "
            f"llenado {closest[2]['fillRate'] * 100:.0f}%). "
            f"Entrenamiento {closest[3].get('expectancyMargin', 0) * 100:.2f}%. "
            f"Validación {closest[4].get('expectancyMargin', 0) * 100:.2f}%."
        )
    if adopted:
        names = ', '.join(f"{row['name']} {row['interval']} a {row['leverage']}x" for row in adopted)
        lines.append(f'Se puede usar en simulado: {names}. No se manda dinero real.')
        return ' '.join(lines), True
    lines.append('Ningún apalancamiento pasa entrenamiento, validación y prueba a la vez. No se instala en el bot.')
    return ' '.join(lines), False


if __name__ == '__main__':
    if '--self-check' in sys.argv:
        self_check()
    else:
        run()
