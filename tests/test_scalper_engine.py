"""Paper scalp rules. No network and no exchange orders."""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'scripts'))

import scalper_engine as eng


CFG = {'expireMs': 20_000, 'timeStopMs': 60_000}


def _pending():
    return eng.place_short('ETH', 100, 1_000, 100, {
        'marginFrac': 0.10, 'stopPct': 0.004, 'tpPct': 0.005, 'leverage': 20,
    })


def test_liquidation_distance():
    assert abs(eng.liq_distance(20) - 0.046) < 1e-12
    assert abs(eng.liq_distance(30) - (1 / 30 - 0.004)) < 1e-12
    assert abs(eng.liq_distance(50) - 0.016) < 1e-12


def test_stop_is_clamped_inside_50x_liquidation():
    assert eng.clamp_stop(0.02, 50) < eng.liq_distance(50)
    assert abs(eng.clamp_stop(0.004, 20) - 0.004) < 1e-12


def test_limit_does_not_fill_without_a_print_through():
    state, event = eng.on_print(_pending(), 99.999, 1_500, CFG)
    assert event is None
    assert state['status'] == 'pending'


def test_limit_fills_when_a_trade_prints_at_the_price():
    state, event = eng.on_print(_pending(), 100, 1_500, CFG)
    assert event['type'] == 'filled'
    assert state['entry'] == 100
    assert state['status'] == 'open'


def test_unfilled_limit_expires():
    state, event = eng.on_print(_pending(), 99, 1_000 + 20_000, CFG)
    assert state is None
    assert event['type'] == 'expired'


def test_stop_is_taken_before_target():
    state, _filled = eng.on_print(_pending(), 100, 1_500, CFG)
    # One print at the stop. The target is not considered on that price.
    state, event = eng.on_print(state, state['stop'], 2_000, CFG)
    assert event['reason'] == 'tope'
    assert event['pnl'] < 0
    assert event['fees'] == 'taker'


def test_maker_target_pays_maker_on_both_sides():
    state, _filled = eng.on_print(_pending(), 100, 1_500, CFG)
    _state, event = eng.on_print(state, state['tp'], 2_000, CFG)
    assert event['reason'] == 'objetivo'
    expected = eng.short_pnl(100, state['tp'], state['margin'], 20, eng.MAKER, eng.MAKER, 0.0)
    assert abs(event['pnl'] - expected) < 1e-9
    assert event['pnl'] > 0


def test_stop_includes_taker_fee_and_slippage():
    state, _filled = eng.on_print(_pending(), 100, 1_500, CFG)
    _state, event = eng.on_print(state, state['stop'], 2_000, CFG)
    expected = eng.short_pnl(100, state['stop'], state['margin'], 20, eng.MAKER, eng.TAKER, eng.SLIP)
    assert abs(event['pnl'] - expected) < 1e-9


def test_liquidation_loses_only_the_isolated_margin():
    state, _filled = eng.on_print(_pending(), 100, 1_500, CFG)
    _state, event = eng.on_print(state, state['liq'], 2_000, CFG)
    assert event['reason'] == 'liquidacion'
    assert event['pnl'] == -state['margin']


def test_mark_liquidation_beats_a_target():
    state, _filled = eng.on_print(_pending(), 100, 1_500, CFG)
    _state, event = eng.on_mark(state, state['liq'], 2_000, CFG)
    assert event['reason'] == 'liquidacion'


def test_cooldown_blocks_the_same_coin():
    blocked = eng.can_enter('SOL', 5_000, [], [], {'SOL': 8_000}, {})
    assert blocked['ok'] is False
    assert blocked['reason'] == 'En enfriamiento'
    later = eng.can_enter('SOL', 8_000, [], [], {'SOL': 8_000}, {})
    assert later['ok'] is True


def test_four_open_slots_block_a_fifth():
    pending = [{'symbol': f'S{i}'} for i in range(4)]
    blocked = eng.can_enter('NEW', 1, pending, [], {}, {})
    assert blocked['reason'] == 'Ya hay 4 operaciones abiertas'


def test_worker_row_keeps_origin_inside_the_payload_only():
    import scalper_worker as worker
    trade = {
        'symbol': 'BTCUSDT', 'closedAt': 1_000, 'pnl': 1.25,
        'reason': 'objetivo', 'entry': 100, 'exit': 99.5,
    }
    row = worker.supabase_row(trade, 'scalp-vivo-paper')
    assert 'origin' not in row
    assert row['bot_id'] == 'scalp-vivo'
    assert row['payload']['origin'] == 'scalper'
    assert row['payload']['strategy'] == 'scalping_vivo'
    urls = worker.stream_urls(['BTCUSDT', 'ETHUSDT'])
    assert urls['public'].startswith('wss://fstream.binance.com/public/stream?streams=')
    assert 'btcusdt@depth20@100ms' in urls['public']
    assert 'ethusdt@depth20@100ms' in urls['public']
    assert '@aggTrade' not in urls['public']
    assert urls['market'].startswith('wss://fstream.binance.com/market/stream?streams=')
    assert 'btcusdt@aggTrade' in urls['market']
    assert 'ethusdt@markPrice@1s' in urls['market']
    assert 'depth20' not in urls['market']


def test_ask_heavy_book_and_sell_flow_can_short():
    book = eng.book_view([[100, 1], [99.9, 1]], [[100.01, 4], [100.02, 4]])
    view = eng.explain(book, 0.002, -5, -8, {
        'maxSpreadBps': 8, 'minImpulse': 0.001, 'maxImbalance': -0.1,
    })
    assert view['action'] == 'short'
    assert 'vendedor' in view['reason']
