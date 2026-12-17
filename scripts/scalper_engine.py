#!/usr/bin/env python3
"""Shared paper-scalp rules for the browser and the 24/7 worker.

A limit short fills only when a real trade prints at or through the limit.
The stop is applied before the target. Nothing here sends an exchange order.

  python3 scripts/scalper_engine.py --self-check
"""

import json
import sys

MAKER = 0.0002
TAKER = 0.0005
SLIP = 0.0002
MMR = 0.004
MAX_OPEN = 4


def liq_distance(leverage):
    lev = float(leverage)
    if lev <= 0:
        return 0.0
    return max(0.0, 1.0 / lev - MMR)


def clamp_stop(stop, leverage):
    """Keep the stop inside the isolated liquidation distance."""
    room = liq_distance(leverage) * 0.75
    if room <= 0:
        return 0.0
    return min(float(stop), room)


def book_view(bids, asks):
    if not bids or not asks:
        return None
    bid = float(bids[0][0])
    ask = float(asks[0][0])
    if bid <= 0 or ask <= 0 or ask < bid:
        return None
    bid_notional = 0.0
    ask_notional = 0.0
    for price, qty in bids:
        bid_notional += float(price) * float(qty)
    for price, qty in asks:
        ask_notional += float(price) * float(qty)
    total = bid_notional + ask_notional
    imbalance = ((bid_notional - ask_notional) / total) if total else 0.0
    mid = (bid + ask) / 2.0
    spread_bps = ((ask - bid) / mid) * 10000.0 if mid else 0.0
    return {
        'bid': bid,
        'ask': ask,
        'imbalance': imbalance,
        'spreadBps': spread_bps,
        'mid': mid,
    }


def flow_delta(trades, now_ms, window_ms):
    """Buy minus sell. A negative number means aggressive sellers are hitting the bid."""
    buy = 0.0
    sell = 0.0
    for trade in trades:
        if now_ms - int(trade['t']) > window_ms:
            continue
        notion = float(trade['price']) * float(trade['qty'])
        if trade.get('sellAggr'):
            sell += notion
        else:
            buy += notion
    return buy - sell


def impulse(samples, now_ms, window_ms):
    """Last price versus the oldest price still inside the window."""
    if not samples:
        return None
    last = None
    old = None
    for sample in samples:
        age = now_ms - int(sample['t'])
        if age < 0 or age > window_ms:
            continue
        if last is None or int(sample['t']) >= int(last['t']):
            last = sample
        if old is None or int(sample['t']) <= int(old['t']):
            old = sample
    if not last or not old or float(old['price']) <= 0:
        return None
    if int(last['t']) == int(old['t']):
        return 0.0
    return float(last['price']) / float(old['price']) - 1.0


def explain(book, impulse15, delta5, delta15, cfg):
    """Plain Spanish reason. action is 'short' or 'skip'."""
    if book is None:
        return {'action': 'skip', 'reason': 'Sin libro'}
    if book['spreadBps'] > float(cfg['maxSpreadBps']):
        return {'action': 'skip', 'reason': 'Spread muy ancho'}
    if impulse15 is None or impulse15 < float(cfg['minImpulse']):
        return {'action': 'skip', 'reason': 'Sin suba corta'}
    if book['imbalance'] > float(cfg['maxImbalance']):
        return {'action': 'skip', 'reason': 'Sin presión vendedora'}
    if delta15 is None or delta15 >= 0 or delta5 is None or delta5 >= 0:
        return {'action': 'skip', 'reason': 'Las compras todavía pegan más'}
    return {
        'action': 'short',
        'reason': 'Suba corta, el libro se puso vendedor y las ventas pegan el bid.',
    }


def short_pnl(entry, exit_price, margin, leverage, fee_in, fee_out, slip):
    if entry <= 0 or margin <= 0:
        return 0.0
    exit_fill = exit_price * (1.0 + slip)
    frac = (entry - exit_fill) / entry - fee_in - fee_out
    return margin * leverage * frac


def on_print(state, price, now_ms, cfg):
    """Advance one pending order or open short on a single trade print.

    Stop and liquidation are decided before the target.
    Returns (state, event or None). event is expired|filled|stop|target|time|liquidation.
    """
    if state is None:
        return None, None
    kind = state.get('status')
    if kind == 'pending':
        if now_ms >= int(state['placedAt']) + int(cfg['expireMs']):
            return None, {'type': 'expired', 'symbol': state['symbol']}
        if price >= float(state['limit']):
            opened = dict(state)
            opened['status'] = 'open'
            opened['entry'] = float(state['limit'])
            opened['openedAt'] = now_ms
            opened['stop'] = opened['entry'] * (1.0 + float(state['stopPct']))
            opened['tp'] = opened['entry'] * (1.0 - float(state['tpPct']))
            opened['liq'] = opened['entry'] * (1.0 + liq_distance(state['leverage']))
            return opened, {'type': 'filled', 'symbol': state['symbol'], 'price': opened['entry']}
        return state, None
    if kind != 'open':
        return state, None
    if price >= float(state['liq']):
        return None, _close(state, float(state['liq']), now_ms, 'liquidacion', TAKER, 0.0, True)
    if price >= float(state['stop']):
        return None, _close(state, float(state['stop']), now_ms, 'tope', TAKER, SLIP, False)
    if now_ms >= int(state['openedAt']) + int(cfg['timeStopMs']):
        return None, _close(state, price, now_ms, 'tiempo', TAKER, SLIP, False)
    if price <= float(state['tp']):
        return None, _close(state, float(state['tp']), now_ms, 'objetivo', MAKER, 0.0, False)
    return state, None


def on_mark(state, mark, now_ms, cfg):
    """Isolated liquidation follows the mark price, and it beats the target."""
    if not state or state.get('status') != 'open':
        return state, None
    if mark >= float(state['liq']):
        return None, _close(state, float(state['liq']), now_ms, 'liquidacion', TAKER, 0.0, True)
    if now_ms >= int(state['openedAt']) + int(cfg['timeStopMs']):
        return None, _close(state, mark, now_ms, 'tiempo', TAKER, SLIP, False)
    return state, None


def _close(state, exit_price, now_ms, reason, fee_out, slip, liquidated):
    margin = float(state['margin'])
    if liquidated:
        pnl = -margin
    else:
        pnl = short_pnl(
            float(state['entry']), exit_price, margin, float(state['leverage']),
            MAKER, fee_out, slip,
        )
    return {
        'type': reason,
        'symbol': state['symbol'],
        'entry': float(state['entry']),
        'exit': float(exit_price),
        'pnl': pnl,
        'reason': reason,
        'openedAt': int(state['openedAt']),
        'closedAt': int(now_ms),
        'durationSec': max(0, int((now_ms - int(state['openedAt'])) / 1000)),
        'leverage': state['leverage'],
        'margin': margin,
        'liquidated': liquidated,
        'fees': 'maker' if reason == 'objetivo' else 'taker',
    }


def can_enter(symbol, now_ms, pending, positions, cooldowns, cfg):
    if symbol in cooldowns and now_ms < int(cooldowns[symbol]):
        return {'ok': False, 'reason': 'En enfriamiento'}
    if any(item.get('symbol') == symbol for item in pending) or any(item.get('symbol') == symbol for item in positions):
        return {'ok': False, 'reason': 'Ya hay una orden en esta moneda'}
    if len(pending) + len(positions) >= MAX_OPEN:
        return {'ok': False, 'reason': 'Ya hay 4 operaciones abiertas'}
    return {'ok': True, 'reason': ''}


def place_short(symbol, ask, now_ms, equity, cfg):
    margin = min(float(cfg['marginFrac']) * equity, 25.0)
    if margin <= 0 or margin > equity:
        return None
    stop_pct = clamp_stop(cfg['stopPct'], cfg['leverage'])
    return {
        'status': 'pending',
        'symbol': symbol,
        'limit': float(ask),
        'placedAt': int(now_ms),
        'stopPct': stop_pct,
        'tpPct': float(cfg['tpPct']),
        'leverage': int(cfg['leverage']),
        'margin': margin,
    }


def self_check():
    assert abs(liq_distance(50) - 0.016) < 1e-12
    assert abs(liq_distance(30) - (1 / 30 - 0.004)) < 1e-12
    assert abs(liq_distance(20) - 0.046) < 1e-12
    assert abs(clamp_stop(0.02, 50) - 0.012) < 1e-12
    book = book_view([[100, 1]], [[100.02, 3]])
    assert book['spreadBps'] > 0 and book['imbalance'] < 0
    view = explain(book, 0.002, -1, -1, {
        'maxSpreadBps': 1, 'minImpulse': 0.001, 'maxImbalance': -0.05,
    })
    assert view['reason'] == 'Spread muy ancho'
    wide = dict(book)
    wide['spreadBps'] = 1
    view = explain(wide, 0.0001, -1, -1, {
        'maxSpreadBps': 5, 'minImpulse': 0.001, 'maxImbalance': -0.05,
    })
    assert view['reason'] == 'Sin suba corta'
    view = explain(wide, 0.002, 1, -1, {
        'maxSpreadBps': 5, 'minImpulse': 0.001, 'maxImbalance': -0.05,
    })
    assert view['reason'] == 'Las compras todavía pegan más'
    view = explain(wide, 0.002, -1, -1, {
        'maxSpreadBps': 5, 'minImpulse': 0.001, 'maxImbalance': -0.05,
    })
    assert view['action'] == 'short'
    pending = place_short('BTC', 100, 1_000, 100, {
        'marginFrac': 0.10, 'stopPct': 0.004, 'tpPct': 0.005, 'leverage': 20,
    })
    still, event = on_print(pending, 99.99, 1_100, {'expireMs': 20_000, 'timeStopMs': 60_000})
    assert event is None and still['status'] == 'pending'
    opened, event = on_print(still, 100, 1_200, {'expireMs': 20_000, 'timeStopMs': 60_000})
    assert event['type'] == 'filled' and opened['entry'] == 100
    # A print through the stop happens before any target on that same price.
    stopped, event = on_print(opened, opened['stop'], 2_000, {'expireMs': 20_000, 'timeStopMs': 60_000})
    assert stopped is None and event['reason'] == 'tope' and event['pnl'] < 0
    fresh = dict(opened)
    fresh['openedAt'] = 2_000
    targeted, event = on_print(fresh, fresh['tp'], 3_000, {'expireMs': 20_000, 'timeStopMs': 60_000})
    assert event['reason'] == 'objetivo' and event['pnl'] > 0
    target_pnl = event['pnl']
    expired, event = on_print(pending, 99, 1_000 + 20_000, {'expireMs': 20_000, 'timeStopMs': 60_000})
    assert event['type'] == 'expired'
    blocked = can_enter('BTC', 5_000, [], [], {'BTC': 9_000}, {})
    assert blocked['reason'] == 'En enfriamiento'
    print(json.dumps({'selfCheck': 'ok', 'liq50': liq_distance(50), 'targetPnl': round(target_pnl, 6)}))


if __name__ == '__main__':
    if '--self-check' in sys.argv:
        self_check()
    else:
        print('use --self-check or import the functions')
        sys.exit(0)
