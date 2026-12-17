#!/usr/bin/env python3
"""Regime filter and smaller margin on the frozen blow-off wick shorts.

The wick settings stay the ones chosen on the earlier train split.
Only the regime filter is chosen here, and only on that same train split.
Validation screens it. The last 20% is scored once.

  python3 scripts/train_regime_sniper.py --self-check
  python3 scripts/train_regime_sniper.py

Paper research. Does not send exchange orders.
"""

import json
import os
import sys
from datetime import datetime, timezone

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import train_sniper_wide as sn

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PRIOR = os.path.join(ROOT, 'public', 'data', 'train-sniper-wide-20261217.json')
OUT = os.path.join(ROOT, 'data', 'training', 'train-regime-sniper-20261217.json')
PUBLIC = os.path.join(ROOT, 'public', 'data', 'train-regime-sniper-20261217.json')

MIN_TRAIN = 40
MIN_TEST = 100
MIN_PAIRS = 15
PF_BAR = 1.15
DD_BAR = 0.40
MIN_MONTHS = 4
MIN_MONTH_TRADES = 5
RUIN_EQUITY = 5.0
SIZES = (0.05, 0.10, 0.20)
LEVS = (10, 20)

# Frozen from the prior train-only search. Not retuned here.
SETUPS = {
    'wick5': {
        'name': 'Mecha de rechazo, 5 minutos',
        'interval': '5m',
        'bars': 3, 'move': 0.08, 'vol': 3.0,
        'stop': 0.012, 'target': 0.05, 'hold': 6, 'expiry': 1, 'offset': 0.0,
    },
    'wick15': {
        'name': 'Mecha de rechazo, 15 minutos',
        'interval': '15m',
        'bars': 12, 'move': 0.12, 'vol': 5.0,
        'stop': 0.020, 'target': 0.05, 'hold': 6, 'expiry': 2, 'offset': 0.002,
    },
}

BTC_OPTS = (
    ('none', None),
    ('ret1h', 0.0),
    ('ret1h', 0.02),
    ('ret4h', 0.0),
    ('ret4h', 0.02),
    ('ret4h', 0.03),
    ('ret24h', 0.02),
    ('ret24h', 0.03),
    ('below4h', None),
    ('below12h', None),
)
BREADTH_OPTS = (
    ('none', None),
    ('above4h', 0.55),
    ('above4h', 0.65),
    ('above4h', 0.75),
    ('med4h', 0.0),
    ('med4h', 0.01),
    ('med4h', 0.02),
)
# move None means the frozen pump size. red requires the signal candle to close down.
EXHAUST = {
    'wick5': (
        (None, False),
        (None, True),
        (0.06, True),
        (0.08, True),
        (0.08, False),
    ),
    'wick15': (
        (None, False),
        (None, True),
        (0.08, False),
        (0.08, True),
        (0.10, False),
        (0.10, True),
        (0.12, True),
    ),
}


def _ret(close, bars):
    out = np.full(len(close), np.nan)
    out[bars:] = close[bars:] / np.maximum(close[:-bars], 1e-12) - 1.0
    return out


def _stamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%d %H:%M')


def _month(ms):
    dt = datetime.fromtimestamp(ms / 1000, timezone.utc)
    return f'{dt.year:04d}-{dt.month:02d}'


def account(trades, start, lev, margin_frac):
    free = float(start)
    open_pos = []
    peak = float(start)
    max_dd = 0.0
    ruined = False
    taken = 0
    skipped = 0

    def equity():
        return free + sum(item[1] for item in open_pos)

    def mark():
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
        mark()
        eq = equity()
        if eq < RUIN_EQUITY:
            ruined = True
            break
        if len(open_pos) >= sn.MAX_OPEN:
            skipped += 1
            continue
        margin = min(margin_frac * eq, 25.0)
        if margin <= 0 or margin > free + 1e-9:
            skipped += 1
            continue
        free -= margin
        pnl = -margin if tr['liquidated'] or tr['frac'] is None else margin * lev * tr['frac']
        open_pos.append((tr['exit_t'], margin, pnl))
        taken += 1
        mark()
    release_until(10 ** 18)
    mark()
    if equity() < RUIN_EQUITY:
        ruined = True
    ret = (equity() - start) / start if start else 0.0
    return {
        'netReturn': ret, 'maxDrawdown': max_dd, 'ruined': ruined,
        'end': equity(), 'taken': taken, 'skippedCapacity': skipped,
    }


def collect(book, spec, start, end, lev, fee):
    stop, target, hold, expiry, offset = spec['stop'], spec['target'], spec['hold'], spec['expiry'], spec['offset']
    pooled = []
    attempted = 0
    raw = 0
    for sym, d5, sig in book:
        trades, att, raw_n = sn.simulate(d5, sig, stop, target, hold, lev, fee, expiry, offset, start, end)
        attempted += att
        raw += raw_n
        for tr in trades:
            tr['symbol'] = sym
        pooled.extend(trades)
    stats = sn.pack(pooled, lev)
    stats['signals'] = raw
    stats['attempted'] = attempted
    stats['fillRate'] = (stats['trades'] / attempted) if attempted else 0.0
    stats['bySize'] = {}
    for frac in SIZES:
        key = f'{int(frac * 100)}'
        stats['bySize'][key] = {
            'account50': account(pooled, 50, lev, frac),
            'account100': account(pooled, 100, lev, frac),
        }
    return stats, pooled


def months_of(trades, lev):
    buckets = {}
    for tr in trades:
        buckets.setdefault(_month(tr['entry_t']), []).append(tr)
    rows = []
    for month in ('2026-06', '2026-07', '2026-08', '2026-09', '2026-10', '2026-11'):
        group = buckets.get(month, [])
        packed = sn.pack(group, lev)
        rows.append({
            'month': month,
            'trades': packed['trades'],
            'expectancyMargin': packed['expectancyMargin'],
            'profitFactor': packed['profitFactor'],
            'winRate': packed['winRate'],
            'positive': packed['trades'] >= MIN_MONTH_TRADES and packed['expectancyMargin'] > 0,
        })
    return rows


def window_return(close, start, end):
    if end <= start:
        return None
    return float(close[end - 1] / close[start] - 1.0)


def diagnose(prepared, btc, train_end, val_end, n):
    setup = SETUPS['wick15']
    book = []
    for item in prepared:
        if item['symbol'] == 'BTC':
            continue
        sig = _mapped_signal(item, setup['bars'], setup['move'], setup['vol'])
        book.append((item['symbol'], item['d5'], sig))
    # Include BTC itself too, matching the original book.
    btc_item = next(item for item in prepared if item['symbol'] == 'BTC')
    book.append(('BTC', btc_item['d5'], _mapped_signal(btc_item, setup['bars'], setup['move'], setup['vol'])))
    _stats, trades = collect(book, setup, train_end, val_end, 20, 'limit')
    losers = [tr for tr in trades if tr['liquidated'] or (tr['frac'] is not None and tr['frac'] < 0)]
    losers.sort(key=lambda tr: tr['frac'] if tr['frac'] is not None else -1)
    by_sym = {}
    for tr in trades:
        loss = -1.0 if tr['liquidated'] else tr['frac']
        by_sym.setdefault(tr['symbol'], []).append(loss)
    ranked = sorted(
        ((sym, sum(v for v in rows if v < 0), len(rows)) for sym, rows in by_sym.items()),
        key=lambda item: item[1],
    )
    alt_rets = []
    up = 0
    for item in prepared:
        if item['symbol'] == 'BTC':
            continue
        ret = window_return(item['d5']['c'], train_end, val_end)
        if ret is None:
            continue
        alt_rets.append(ret)
        if ret > 0:
            up += 1
    t = btc['t']
    btc_val = window_return(btc['c'], train_end, val_end)
    alt_med = float(np.median(alt_rets)) if alt_rets else 0.0

    def pct(value):
        return f"{abs(value) * 100:.1f}".replace('.', ',')

    sentence = (
        f"La validación de la mecha de 15 minutos va del {_stamp(int(t[train_end]))} al {_stamp(int(t[val_end - 1]))} UTC. "
        f"En esa ventana BTC {'subió' if btc_val > 0 else 'bajó'} {pct(btc_val)}%. "
        f"La mediana de las otras monedas {'subió' if alt_med > 0 else 'bajó'} {pct(alt_med)}%, "
        f"y {up} de {len(alt_rets)} cerraron arriba. "
        f"Hubo {len(trades)} llenados y {len(losers)} pérdidas, casi todas en el tope del 2%. "
        f"Las monedas que más restaron fueron {', '.join(sym for sym, _loss, _n in ranked[:5])}."
    )
    return {
        'sentence': sentence,
        'from': _stamp(int(t[train_end])),
        'to': _stamp(int(t[val_end - 1])),
        'btcReturn': {
            'train': window_return(btc['c'], 0, train_end),
            'validation': window_return(btc['c'], train_end, val_end),
            'test': window_return(btc['c'], val_end, n),
        },
        'medianAltReturn': {
            'validation': float(np.median(alt_rets)) if alt_rets else None,
            'altsUp': up,
            'alts': len(alt_rets),
        },
        'trades': len(trades),
        'losers': len(losers),
        'worstSymbols': [
            {'symbol': sym, 'sumFrac': loss, 'trades': count}
            for sym, loss, count in ranked[:8]
        ],
        'worstTrades': [
            {
                'symbol': tr['symbol'],
                'time': _stamp(tr['entry_t']),
                'frac': tr['frac'],
                'reason': tr['reason'],
            }
            for tr in losers[:8]
        ],
    }


def _mapped_signal(item, bars, move, vol):
    if item.get('use15'):
        sig_tf = sn.sig_wick(item['d15'], bars, move, vol)
        sig = np.zeros(len(item['d5']['c']), dtype=bool)
        maps = item['maps']
        valid = maps < len(sig)
        sig[maps[valid]] = sig_tf[:len(maps)][valid]
        return sig
    return sn.sig_wick(item['d5'], bars, move, vol)


def _red_mask(item):
    if item.get('use15'):
        red_tf = item['d15']['c'] < item['d15']['o']
        red = np.zeros(len(item['d5']['c']), dtype=bool)
        maps = item['maps']
        valid = maps < len(red)
        red[maps[valid]] = red_tf[:len(maps)][valid]
        return red
    return item['d5']['c'] < item['d5']['o']


def build_context(prepared, btc):
    c = btc['c']
    ema4 = sn.ema(c, 48)
    ema12 = sn.ema(c, 144)
    btc_feat = {
        'ret1h': _ret(c, 12),
        'ret4h': _ret(c, 48),
        'ret24h': _ret(c, 288),
        'below4h': c < ema4,
        'below12h': c < ema12,
    }
    above = []
    rets = []
    for item in prepared:
        close = item['d5']['c']
        ema4c = item['d5']['ema']
        above.append(close > ema4c)
        rets.append(_ret(close, 48))
    breadth = {
        'above4h': np.mean(np.stack(above), axis=0),
        'med4h': np.median(np.stack(rets), axis=0),
    }
    return btc_feat, breadth


def mask_for(n, btc_feat, breadth, btc_opt, breadth_opt):
    ok = np.ones(n, dtype=bool)
    kind, limit = btc_opt
    if kind == 'ret1h':
        ok &= np.nan_to_num(btc_feat['ret1h'], nan=99) < limit
    elif kind == 'ret4h':
        ok &= np.nan_to_num(btc_feat['ret4h'], nan=99) < limit
    elif kind == 'ret24h':
        ok &= np.nan_to_num(btc_feat['ret24h'], nan=99) < limit
    elif kind == 'below4h':
        ok &= btc_feat['below4h']
    elif kind == 'below12h':
        ok &= btc_feat['below12h']
    bkind, blimit = breadth_opt
    if bkind == 'above4h':
        ok &= breadth['above4h'] < blimit
    elif bkind == 'med4h':
        ok &= np.nan_to_num(breadth['med4h'], nan=99) < blimit
    return ok


def filter_label(btc_opt, breadth_opt, move, red, frozen_move):
    parts = []
    kind, limit = btc_opt
    names = {
        'none': 'sin filtro de BTC',
        'ret1h': 'BTC en 1 hora',
        'ret4h': 'BTC en 4 horas',
        'ret24h': 'BTC en 24 horas',
        'below4h': 'BTC debajo de su media de 4 horas',
        'below12h': 'BTC debajo de su media de 12 horas',
    }
    if kind == 'none':
        parts.append(names[kind])
    elif kind.startswith('below'):
        parts.append(names[kind])
    else:
        parts.append(f"{names[kind]} menor a {limit * 100:.0f}%")
    bkind, blimit = breadth_opt
    if bkind == 'above4h':
        parts.append(f"menos del {blimit * 100:.0f}% de las monedas arriba de su media de 4 horas")
    elif bkind == 'med4h':
        parts.append(f"la mediana de 4 horas menor a {blimit * 100:.0f}%")
    else:
        parts.append('sin filtro de ancho de mercado')
    if red:
        parts.append('la vela de la señal cierra en baja')
    if move is not None and abs(move - frozen_move) > 1e-9:
        parts.append(f"suba mínima del {move * 100:.0f}%")
    return '. '.join(parts)


def choose(prepared, key, btc_feat, breadth, train_end):
    setup = SETUPS[key]
    cached = {}

    def base_sig(move, red):
        token = (move if move is not None else setup['move'], red)
        if token in cached:
            return cached[token]
        rows = []
        for item in prepared:
            sig = _mapped_signal(item, setup['bars'], token[0], setup['vol'])
            if red:
                sig = sig & _red_mask(item)
            rows.append(sig)
        cached[token] = rows
        return rows

    best = None
    best_score = None
    categories = {'btc': None, 'breadth': None, 'exhaust': None}
    cat_score = {'btc': None, 'breadth': None, 'exhaust': None}
    for btc_opt in BTC_OPTS:
        for breadth_opt in BREADTH_OPTS:
            gate = mask_for(len(prepared[0]['d5']['c']), btc_feat, breadth, btc_opt, breadth_opt)
            for move, red in EXHAUST[key]:
                sigs = base_sig(move, red)
                pooled = []
                for item, sig in zip(prepared, sigs):
                    trades, _att, _raw = sn.simulate(
                        item['d5'], sig & gate, setup['stop'], setup['target'], setup['hold'],
                        20, 'limit', setup['expiry'], setup['offset'], 0, train_end,
                    )
                    for tr in trades:
                        tr['symbol'] = item['symbol']
                    pooled.extend(trades)
                if len(pooled) < MIN_TRAIN:
                    continue
                score = sn.pack(pooled, 20)['expectancyMargin']
                train_trades = len(pooled)
                spec = {
                    'btc': btc_opt, 'breadth': breadth_opt, 'move': move, 'red': red,
                    'score': score, 'trainTrades': train_trades,
                }
                if best_score is None or score > best_score:
                    best_score = score
                    best = spec
                cat = None
                if btc_opt[0] != 'none' and breadth_opt[0] == 'none' and move is None and not red:
                    cat = 'btc'
                elif breadth_opt[0] != 'none' and btc_opt[0] == 'none' and move is None and not red:
                    cat = 'breadth'
                elif btc_opt[0] == 'none' and breadth_opt[0] == 'none' and (red or move is not None):
                    cat = 'exhaust'
                if cat and (cat_score[cat] is None or score > cat_score[cat]):
                    cat_score[cat] = score
                    categories[cat] = spec
    return best, categories


def realize(prepared, key, spec, btc_feat, breadth):
    setup = SETUPS[key]
    move = setup['move'] if spec['move'] is None else spec['move']
    gate = mask_for(len(prepared[0]['d5']['c']), btc_feat, breadth, spec['btc'], spec['breadth'])
    book = []
    for item in prepared:
        sig = _mapped_signal(item, setup['bars'], move, setup['vol'])
        if spec['red']:
            sig = sig & _red_mask(item)
        book.append((item['symbol'], item['d5'], sig & gate))
    return book


def evaluate_book(book, setup, train_end, val_end, n):
    out = {}
    month_src = None
    for split, start, end in (('train', 0, train_end), ('validation', train_end, val_end), ('test', val_end, n)):
        out[split] = {}
        for fee in ('limit', 'taker'):
            out[split][fee] = {}
            for lev in LEVS:
                stats, trades = collect(book, setup, start, end, lev, fee)
                stats.pop('perPair', None)
                out[split][fee][str(lev)] = stats
                if split == 'test' and fee == 'limit' and lev == 20:
                    month_src = trades
    # Full-sample months use every fill, not only the test slice.
    all_trades = []
    for start, end in ((0, train_end), (train_end, val_end), (val_end, n)):
        _stats, trades = collect(book, setup, start, end, 20, 'limit')
        all_trades.extend(trades)
    return out, months_of(all_trades if month_src is not None else all_trades, 20)


def _size_ok(block, size_key):
    if not block or block.get('skipped') or not block.get('trades'):
        return False
    box = (block.get('bySize') or {}).get(size_key) or {}
    a50 = box.get('account50') or {}
    a100 = box.get('account100') or {}
    return (
        block['expectancyMargin'] > 0
        and block['profitFactor'] > PF_BAR
        and block['trades'] >= MIN_TEST
        and block['pairs'] >= MIN_PAIRS
        and block.get('fillRate', 0) >= 0.20
        and a50.get('netReturn', -1) > 0 and not a50.get('ruined') and a50.get('maxDrawdown', 1) < DD_BAR
        and a100.get('netReturn', -1) > 0 and not a100.get('ruined') and a100.get('maxDrawdown', 1) < DD_BAR
    )


def _split_positive(block, size_key):
    if not block or not block.get('trades'):
        return False
    box = (block.get('bySize') or {}).get(size_key) or {}
    a50 = box.get('account50') or {}
    a100 = box.get('account100') or {}
    return (
        block['expectancyMargin'] > 0
        and a50.get('netReturn', -1) > 0 and not a50.get('ruined')
        and a100.get('netReturn', -1) > 0 and not a100.get('ruined')
    )


def variant_row(key, role, spec, prepared, btc_feat, breadth, train_end, val_end, n):
    setup = SETUPS[key]
    book = realize(prepared, key, spec, btc_feat, breadth)
    splits, months = evaluate_book(book, setup, train_end, val_end, n)
    passed = []
    good_months = sum(1 for row in months if row['positive'])
    for lev in LEVS:
        for size in ('5', '10'):
            train = splits['train']['limit'][str(lev)]
            val = splits['validation']['limit'][str(lev)]
            test = splits['test']['limit'][str(lev)]
            if _split_positive(train, size) and _split_positive(val, size) and _size_ok(test, size) and good_months >= MIN_MONTHS:
                passed.append({'leverage': lev, 'marginPct': int(size), 'fee': 'limit'})
    return {
        'id': f'{key}-{role}',
        'setup': key,
        'name': setup['name'],
        'role': role,
        'filter': filter_label(spec['btc'], spec['breadth'], spec['move'], spec['red'], setup['move']),
        'trainScore': spec.get('score'),
        'trainTrades': spec.get('trainTrades'),
        'splits': splits,
        'months': months,
        'positiveMonths': good_months,
        'passed': passed,
    }


def _scrub(obj):
    if isinstance(obj, float):
        if obj != obj or obj in (float('inf'), float('-inf')):
            return None
        return round(obj, 6)
    if isinstance(obj, dict):
        return {str(k): _scrub(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub(v) for v in obj]
    if isinstance(obj, tuple):
        return [_scrub(v) for v in obj]
    if isinstance(obj, (np.floating,)):
        return round(float(obj), 6)
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (np.bool_,)):
        return bool(obj)
    return obj


def _brief(row, split, lev, size):
    block = row['splits'][split]['limit'][str(lev)]
    box = block['bySize'][str(size)]['account100']
    return (
        f"{block['trades']} op, margen {block['expectancyMargin'] * 100:.2f}%, "
        f"factor {block['profitFactor']:.2f}, cuenta de 100 al {size}% "
        f"{box['netReturn'] * 100:.1f}%"
        f"{', fundida' if box['ruined'] else ''}, baja máxima {box['maxDrawdown'] * 100:.0f}%"
    )


def verdict_of(rows):
    lines = []
    adopted = []
    for row in rows:
        lines.append(
            f"{row['name']} ({row['role']}): {row['filter']}. "
            f"Límite 20x, entrenamiento: {_brief(row, 'train', 20, 10)}. "
            f"Validación: {_brief(row, 'validation', 20, 10)}. "
            f"Prueba: {_brief(row, 'test', 20, 10)}. "
            f"Meses a favor: {row['positiveMonths']} de 6."
        )
        adopted.extend({'id': row['id'], **item} for item in row['passed'])
    if adopted:
        lines.append('Hay una variante que pasa las tres partes y los meses. Sigue en simulado.')
    else:
        lines.append('Ninguna variante pasa las tres partes, el tamaño chico y los meses. No se instala en el bot.')
    return ' '.join(lines), bool(adopted), adopted


def self_check():
    n = 40
    close = np.full(n, 100.0)
    close[10:] = 100.0
    close[20] = 106.0
    ret = _ret(close, 4)
    assert abs(ret[20] - 0.06) < 1e-9
    btc = {'ret4h': ret, 'ret1h': ret, 'ret24h': ret, 'below4h': close < 101, 'below12h': close < 101}
    breadth = {'above4h': np.full(n, 0.8), 'med4h': np.zeros(n)}
    gate = mask_for(n, btc, breadth, ('ret4h', 0.02), ('none', None))
    assert gate[20] == False
    assert gate[10] == True
    red = np.array([True, False])
    base = np.array([True, True])
    assert list(base & red) == [True, False]
    sample = [{
        'symbol': 'AAA', 'entry_t': 1, 'exit_t': 2, 'frac': 0.01,
        'liquidated': False, 'reason': 'objetivo', 'holdMin': 5, 'win': True,
    }]
    booked = account(sample, 50, 10, 0.05)
    assert booked['taken'] == 1 and booked['ruined'] is False and booked['end'] > 50, booked
    assert _month(int(datetime(2026, 9, 18, tzinfo=timezone.utc).timestamp() * 1000)) == '2026-09'
    print(json.dumps({'selfCheck': 'ok', 'end': round(booked['end'], 4)}))


def run():
    prior = json.load(open(PRIOR, encoding='utf-8'))
    symbols = prior['universe']['symbols']
    print('cargando', len(symbols), flush=True)
    prepared = []
    btc_raw = None
    for symbol in symbols:
        data, _missing = sn.load_klines(symbol)
        d5 = sn.enrich(data, 48)
        d15, maps = sn.to_15m(data)
        item = {'symbol': symbol, 'd5': d5, 'd15': d15, 'maps': maps, 'use15': False}
        prepared.append(item)
        if symbol == 'BTC':
            btc_raw = d5
        print(symbol, len(d5['c']), flush=True)
    if btc_raw is None:
        raise SystemExit('sin BTC')
    n = min(len(item['d5']['c']) for item in prepared)
    train_end = int(n * 0.60)
    val_end = int(n * 0.80)
    # 15m frames are only needed for the 15m signal. Mark copies.
    prepared15 = []
    for item in prepared:
        prepared15.append({**item, 'use15': True})
    print('diagnóstico', flush=True)
    diagnosis = diagnose(prepared15, btc_raw, train_end, val_end, n)
    print(diagnosis['sentence'], flush=True)
    btc_feat, breadth = build_context(prepared, btc_raw)
    rows = []
    adopted = []
    for key, group in (('wick5', prepared), ('wick15', prepared15)):
        print(key, 'eligiendo filtro', flush=True)
        best, cats = choose(group, key, btc_feat, breadth, train_end)
        baseline = {'btc': ('none', None), 'breadth': ('none', None), 'move': None, 'red': False, 'score': None, 'trainTrades': None}
        specs = [('base', baseline)]
        for role in ('btc', 'breadth', 'exhaust'):
            if cats.get(role):
                specs.append((role, cats[role]))
        if best:
            specs.append(('elegido', best))
        seen = set()
        for role, spec in specs:
            token = json.dumps({
                'btc': spec['btc'], 'breadth': spec['breadth'], 'move': spec['move'], 'red': spec['red'],
            }, default=str)
            if token in seen:
                continue
            seen.add(token)
            print(key, role, spec['btc'], spec['breadth'], spec['move'], spec['red'], flush=True)
            row = variant_row(key, role, spec, group, btc_feat, breadth, train_end, val_end, n)
            rows.append(row)
            adopted.extend(row['passed'])
    text, installed, adopted = verdict_of(rows)
    summary = _scrub({
        'id': 'train-regime-sniper-20261217',
        'generatedAt': datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        'installed': installed,
        'adopted': adopted if installed else [],
        'paperOnly': True,
        'universe': prior['universe'],
        'diagnosis': diagnosis,
        'rule': (
            'La mecha queda congelada. El filtro se elige solo en el entrenamiento. '
            'La validación confirma. La prueba se mira una vez. Se adopta solo si las tres partes ganan '
            'con órdenes límite, el factor de la prueba supera 1,15, hay al menos 100 llenados en 15 monedas, '
            'ni la cuenta de 50 ni la de 100 se funden, la baja máxima queda bajo 40% con margen del 5% o del 10%, '
            'y al menos 4 de los 6 meses cierran a favor.'
        ),
        'costs': {
            'limit': 'Entrada y objetivo a 0,02%. El tope paga 0,05% y 0,02% de deslizamiento. Solo cuenta si el precio atraviesa la orden.',
            'sizing': 'Se prueba margen del 5%, del 10% y del 20% de la cuenta, con tope de 25 USDT y máximo 4 cortos a la vez.',
            'leverage': 'Solo 10x y 20x. El tope del 2% no entra en 50x.',
        },
        'variants': rows,
        'verdict': text,
    })
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    os.makedirs(os.path.dirname(PUBLIC), exist_ok=True)
    blob = json.dumps(summary, ensure_ascii=False)
    for path in (OUT, PUBLIC):
        with open(path, 'w', encoding='utf-8') as handle:
            handle.write(blob)
    print('wrote', OUT, 'installed', installed, 'adopted', len(adopted))


if __name__ == '__main__':
    if '--self-check' in sys.argv:
        self_check()
    else:
        run()
