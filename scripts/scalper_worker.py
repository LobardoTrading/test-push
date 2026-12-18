#!/usr/bin/env python3
"""24/7 paper scalp worker. Same rules as the browser. No real orders.

  python3 scripts/scalper_worker.py --test-fixture
  python3 scripts/scalper_worker.py --dry-run
  python3 scripts/scalper_worker.py

Supabase writes need SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY.
Without them the worker keeps a local JSON log under data/scalper/.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from urllib.request import Request, urlopen

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scalper_engine as eng

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOG_PATH = os.path.join(ROOT, 'data', 'scalper', 'live-log.jsonl')
DEFAULTS = {
    'symbols': ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'DOGEUSDT', 'XRPUSDT', 'SUIUSDT'],
    'equity': 100.0,
    'marginFrac': 0.10,
    'leverage': 20,
    'tpPct': 0.005,
    'stopPct': 0.004,
    'minImpulse': 0.0012,
    'maxImbalance': -0.12,
    'maxSpreadBps': 4.0,
    'expireMs': 20_000,
    'timeStopMs': 120_000,
    'cooldownMs': 120_000,
}


def stream_urls(symbols):
    """Binance Futures splits the book from trades and the mark price."""
    lows = [symbol.lower() for symbol in symbols]
    depth = '/'.join(f'{symbol}@depth20@100ms' for symbol in lows)
    market = '/'.join(
        part for symbol in lows for part in (f'{symbol}@aggTrade', f'{symbol}@markPrice@1s')
    )
    return {
        'public': 'wss://fstream.binance.com/public/stream?streams=' + depth,
        'market': 'wss://fstream.binance.com/market/stream?streams=' + market,
    }


def _cfg(args):
    cfg = dict(DEFAULTS)
    cfg['marginFrac'] = args.margin
    cfg['leverage'] = args.leverage
    cfg['equity'] = args.equity
    cfg['stopPct'] = eng.clamp_stop(cfg['stopPct'], cfg['leverage'])
    if getattr(args, 'symbols', None):
        picked = [part.strip().upper() for part in args.symbols.split(',') if part.strip()]
        if picked:
            cfg['symbols'] = picked
    return cfg


def supabase_row(trade, client_id):
    """Upsert columns only. origin stays inside the payload."""
    payload = {
        'id': f"scalp-{trade['symbol']}-{trade['closedAt']}",
        'botId': 'scalp-vivo',
        'symbol': trade['symbol'],
        'pnl': round(trade['pnl'], 6),
        'closedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(trade['closedAt'] / 1000)),
        'origin': 'scalper',
        'strategy': 'scalping_vivo',
        'paperOnly': True,
        **trade,
    }
    return {
        'client_id': client_id,
        'id': payload['id'],
        'bot_id': 'scalp-vivo',
        'symbol': trade['symbol'],
        'pnl': payload['pnl'],
        'closed_at': payload['closedAt'],
        'payload': payload,
    }


def _save(trade, client_id, dry_run):
    row = supabase_row(trade, client_id)
    os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
    with open(LOG_PATH, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(row) + '\n')
    if dry_run:
        return
    url = (os.environ.get('SUPABASE_URL') or '').strip().rstrip('/')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or '').strip()
    if not url or not key:
        return
    body = json.dumps([row]).encode()
    req = Request(
        url + '/rest/v1/paper_trades?on_conflict=client_id,id',
        data=body,
        method='POST',
        headers={
            'apikey': key,
            'Authorization': f'Bearer {key}',
            'Content-Type': 'application/json',
            'Prefer': 'resolution=merge-duplicates,return=minimal',
        },
    )
    try:
        with urlopen(req, timeout=15) as resp:
            resp.read()
    except Exception as exc:
        print('supabase', str(exc)[:160], flush=True)


class Book:
    def __init__(self, cfg):
        self.cfg = cfg
        self.equity = float(cfg['equity'])
        self.trades = {sym: [] for sym in cfg['symbols']}
        self.books = {}
        self.pending = []
        self.positions = []
        self.cooldowns = {}
        self.closed = []

    def on_depth(self, symbol, bids, asks):
        self.books[symbol] = eng.book_view(bids, asks)

    def on_agg(self, symbol, price, qty, sell_aggr, now_ms, dry_run, client_id):
        buf = self.trades.setdefault(symbol, [])
        buf.append({'t': now_ms, 'price': price, 'qty': qty, 'sellAggr': sell_aggr})
        cutoff = now_ms - 70_000
        self.trades[symbol] = [item for item in buf if item['t'] >= cutoff]
        self._match(symbol, price, now_ms, dry_run, client_id)

    def on_mark(self, symbol, mark, now_ms, dry_run, client_id):
        nxt = []
        for pos in self.positions:
            if pos['symbol'] != symbol:
                nxt.append(pos)
                continue
            state, event = eng.on_mark(pos, mark, now_ms, self.cfg)
            if event:
                self._apply_close(event, now_ms, dry_run, client_id)
            elif state:
                nxt.append(state)
        self.positions = nxt

    def tick(self, now_ms, dry_run, client_id):
        self._expire(now_ms, dry_run, client_id)
        if self.cfg.get('watchOnly'):
            return
        for symbol in self.cfg['symbols']:
            book = self.books.get(symbol)
            samples = self.trades.get(symbol) or []
            impulse = eng.impulse(samples, now_ms, 15_000)
            delta5 = eng.flow_delta(samples, now_ms, 5_000)
            delta15 = eng.flow_delta(samples, now_ms, 15_000)
            view = eng.explain(book, impulse, delta5, delta15, self.cfg)
            if view['action'] != 'short':
                continue
            gate = eng.can_enter(symbol, now_ms, self.pending, self.positions, self.cooldowns, self.cfg)
            if not gate['ok']:
                continue
            order = eng.place_short(symbol, book['ask'], now_ms, self.equity, self.cfg)
            if order:
                self.pending.append(order)

    def _match(self, symbol, price, now_ms, dry_run, client_id):
        pending = []
        for order in self.pending:
            if order['symbol'] != symbol:
                pending.append(order)
                continue
            state, event = eng.on_print(order, price, now_ms, self.cfg)
            if event and event['type'] == 'filled':
                self.positions.append(state)
            elif event and event['type'] == 'expired':
                pass
            elif state:
                pending.append(state)
        self.pending = pending
        positions = []
        for pos in self.positions:
            if pos['symbol'] != symbol:
                positions.append(pos)
                continue
            state, event = eng.on_print(pos, price, now_ms, self.cfg)
            if event and event['type'] not in ('filled', 'expired'):
                self._apply_close(event, now_ms, dry_run, client_id)
            elif state:
                positions.append(state)
        self.positions = positions

    def _expire(self, now_ms, dry_run, client_id):
        pending = []
        for order in self.pending:
            state, event = eng.on_print(order, 0, now_ms, self.cfg)
            if event and event['type'] == 'expired':
                continue
            # price 0 must not fill a real limit. on_print only fills if price >= limit.
            if state:
                pending.append(state)
        self.pending = pending

    def _apply_close(self, event, now_ms, dry_run, client_id):
        self.equity += event['pnl']
        self.cooldowns[event['symbol']] = now_ms + int(self.cfg['cooldownMs'])
        self.closed.append(event)
        print(json.dumps({'closed': event['reason'], 'symbol': event['symbol'], 'pnl': round(event['pnl'], 4), 'equity': round(self.equity, 4)}), flush=True)
        _save(event, client_id, dry_run)


def run_fixture():
    """A short tape: ask-heavy book, a spike, sell flow, then a print through the ask and a target."""
    cfg = dict(DEFAULTS)
    cfg['symbols'] = ['BTCUSDT']
    cfg['cooldownMs'] = 60_000
    book = Book(cfg)
    now = 1_000_000
    book.on_depth('BTCUSDT', [[100, 1]], [[100.02, 5]])
    for i, price in enumerate((100.0, 100.1, 100.25)):
        book.on_agg('BTCUSDT', price, 0.2, True, now + i * 1000, True, 'fixture')
    book.on_agg('BTCUSDT', 100.24, 0.2, True, now + 12_000, True, 'fixture')
    book.tick(now + 14_000, True, 'fixture')
    assert book.pending, 'the tape should rest a limit'
    limit = book.pending[0]['limit']
    book.on_agg('BTCUSDT', limit, 0.1, False, now + 15_000, True, 'fixture')
    assert book.positions, 'a print at the limit should fill'
    target = book.positions[0]['tp']
    book.on_agg('BTCUSDT', target, 0.1, True, now + 16_000, True, 'fixture')
    assert book.closed and book.closed[0]['reason'] == 'objetivo'
    print(json.dumps({'fixture': 'ok', 'pnl': round(book.closed[0]['pnl'], 6), 'equity': round(book.equity, 4)}))


def _handle_message(book, msg, args):
    data = msg.get('data') or msg
    event = data.get('e')
    now_ms = int(time.time() * 1000)
    symbol = data.get('s')
    if event == 'aggTrade' and symbol:
        book.on_agg(symbol, float(data['p']), float(data['q']), bool(data.get('m')), int(data.get('T') or now_ms), args.dry_run, args.client)
    elif event == 'depthUpdate' or 'bids' in data or 'b' in data:
        bids = data.get('bids') or data.get('b') or []
        asks = data.get('asks') or data.get('a') or []
        if symbol is None:
            stream = msg.get('stream') or ''
            symbol = stream.split('@')[0].upper()
        if symbol and bids and asks:
            book.on_depth(symbol, bids, asks)
    elif event == 'markPriceUpdate' and symbol:
        book.on_mark(symbol, float(data['p']), now_ms, args.dry_run, args.client)


async def _socket(name, url, book, args, ready):
    import websockets
    delay = 1
    while True:
        try:
            async with websockets.connect(url, ping_interval=20, ping_timeout=20) as ws:
                delay = 1
                ready[name] = True
                print(json.dumps({'status': 'conectado', 'canal': name, 'symbols': book.cfg['symbols']}), flush=True)
                async for raw in ws:
                    _handle_message(book, json.loads(raw), args)
        except Exception as exc:
            ready[name] = False
            print(json.dumps({'status': 'reconectando', 'canal': name, 'detail': str(exc)[:160]}), flush=True)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)


async def _clock(book, args):
    while True:
        book.tick(int(time.time() * 1000), args.dry_run, args.client)
        await asyncio.sleep(1)


async def _live(args):
    cfg = _cfg(args)
    cfg['watchOnly'] = args.watch_only
    book = Book(cfg)
    urls = stream_urls(cfg['symbols'])
    ready = {'public': False, 'market': False}
    await asyncio.gather(
        _socket('public', urls['public'], book, args, ready),
        _socket('market', urls['market'], book, args, ready),
        _clock(book, args),
    )


def main():
    parser = argparse.ArgumentParser(description='Paper scalp worker')
    parser.add_argument('--dry-run', action='store_true', help='Do not write Supabase')
    parser.add_argument('--test-fixture', action='store_true', help='Replay a built-in tape and exit')
    parser.add_argument('--watch-only', action='store_true', help='Print signals without resting orders')
    parser.add_argument('--equity', type=float, default=100.0)
    parser.add_argument('--margin', type=float, default=0.10)
    parser.add_argument('--leverage', type=int, default=20)
    parser.add_argument('--client', default=os.environ.get('SCALP_CLIENT_ID') or 'scalp-vivo-paper')
    parser.add_argument('--symbols', default='', help='Comma-separated symbols, e.g. BTCUSDT,ETHUSDT')
    args = parser.parse_args()
    if args.test_fixture:
        run_fixture()
        return
    try:
        asyncio.run(_live(args))
    except KeyboardInterrupt:
        print('stop', flush=True)


if __name__ == '__main__':
    main()
