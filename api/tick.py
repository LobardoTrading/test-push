"""One paper check per running server bot, once per closed 15m candle.

GET /api/tick with Authorization: Bearer $CRON_SECRET
The secret is never included in the response. Vercel Cron only fires
this on a production deployment.
"""

import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import analyze  # noqa: E402
import paper_engine  # noqa: E402
from learning import _configured, _supabase  # noqa: E402

CLIENT = 'server-paper'
INTERVAL = '15m'


def _authorized(handler):
    secret = (os.environ.get('CRON_SECRET') or '').strip()
    if not secret:
        return False
    header = handler.headers.get('Authorization') or ''
    expected = 'Bearer ' + secret
    return hmac.compare_digest(header, expected)


def _sentence(result):
    if not result:
        return 'No entró: no hubo señal.'
    if result.get('short_filter') == 'tendencia_alcista':
        return 'No entró: la moneda viene subiendo y el RSI no está alto.'
    if result.get('short_filter') == 'funding_caro':
        return 'No entró: el funding está muy negativo y el corto sale caro.'
    notes = result.get('short_notes') or []
    reason = result.get('reason') or ''
    if result.get('decision') == 'ENTER' and result.get('direction') == 'SHORT':
        return ' '.join(x for x in ['Entró en corto.', reason, notes[0] if notes else ''] if x)
    if notes:
        return 'No entró: ' + notes[0]
    return 'No entró: ' + (reason or 'la vela cerrada no junta acuerdo.')


def _bars(raw):
    out = []
    for row in raw or []:
        try:
            out.append({
                't': int(row[0]),
                'o': float(row[1]), 'h': float(row[2]),
                'l': float(row[3]), 'c': float(row[4]),
            })
        except (TypeError, ValueError, IndexError):
            continue
    return out


def _iso(ms):
    return analyze.time.strftime('%Y-%m-%dT%H:%M:%SZ', analyze.time.gmtime(int(ms) / 1000))


def _already_closed(bot_id, trade_id, known):
    if trade_id in known:
        return True
    rows = _supabase(
        'GET',
        f'/rest/v1/paper_trades?client_id=eq.{CLIENT}&id=eq.{trade_id}&select=id',
        prefer='return=representation',
    ) or []
    return bool(rows)


def _record_close(bot_id, payload, position, closed):
    trade_id = f"{position.get('id')}-close"
    known = {t.get('id') for t in (payload.get('trades') or []) if isinstance(t, dict)}
    if _already_closed(bot_id, trade_id, known):
        return None
    now = _iso(closed['closeTime'])
    confidence = position.get('confidence') or 0
    trade = {
        'id': trade_id,
        'botId': bot_id,
        'symbol': position.get('symbol'),
        'direction': position.get('direction') or 'SHORT',
        'entry': position.get('entry'),
        'exitPrice': closed['exit'],
        'pnl': closed['pnl'],
        'pnlPercent': round(closed['pnlPct'] * 100, 2),
        'reason': closed['sentence'],
        'exitReason': closed['reason'],
        'confidence': confidence,
        'origin': 'server',
        'source': 'server',
        'closedAt': now,
        'held': closed['held'],
    }
    _supabase(
        'POST',
        '/rest/v1/paper_trades?on_conflict=client_id,id',
        [{
            'client_id': CLIENT,
            'id': trade_id,
            'bot_id': bot_id,
            'symbol': str(position.get('symbol') or '')[:30] or None,
            'pnl': closed['pnl'],
            'closed_at': now,
            'origin': 'server',
            'payload': trade,
        }],
        prefer='resolution=merge-duplicates,return=minimal',
    )
    if position.get('id'):
        _supabase('DELETE', f"/rest/v1/paper_positions?client_id=eq.{CLIENT}&id=eq.{position['id']}")
    learner = paper_engine.Learner()
    for old in payload.get('trades') or []:
        if isinstance(old, dict):
            learner.trades.append({'c': old.get('confidence') or 0, 'pnl': (old.get('pnlPercent') or 0) / 100})
    learned = payload.get('learned') if isinstance(payload.get('learned'), dict) else {}
    learner.min_conf = learned.get('minConfidence')
    learner.observe(confidence, closed['pnlPct'], now)
    learned = {
        'minConfidence': learner.min_conf,
        'lessons': learner.changes[-8:],
        'retrainedAt': now,
        'tradesCount': len(learner.trades),
    }
    _supabase(
        'POST',
        '/rest/v1/learning_snapshots',
        [{'client_id': CLIENT, 'bot_id': bot_id, 'learned': learned}],
        prefer='return=minimal',
    )
    stats = dict(payload.get('stats') or {})
    stats['trades'] = int(stats.get('trades') or 0) + 1
    if closed['pnl'] > 0:
        stats['wins'] = int(stats.get('wins') or 0) + 1
    else:
        stats['losses'] = int(stats.get('losses') or 0) + 1
    stats['totalPnl'] = float(stats.get('totalPnl') or 0) + closed['pnl']
    payload['stats'] = stats
    payload['learned'] = learned
    payload['trades'] = ([trade] + list(payload.get('trades') or []))[:80]
    balance = float(payload.get('currentBalance') or payload.get('initialWallet') or 10000)
    payload['currentBalance'] = balance + closed['pnl']
    return trade


def _settle(bot_id, payload, bars):
    """Close positions the candles already decided. Safe to call again."""
    still = []
    closed_now = []
    for position in list(payload.get('positions') or []):
        if not isinstance(position, dict):
            continue
        outcome = paper_engine.settle_position(position, bars)
        if not outcome:
            still.append(position)
            continue
        trade = _record_close(bot_id, payload, position, outcome)
        sentence = outcome['sentence']
        if trade is None:
            sentence = outcome['sentence']
        closed_now.append({'id': position.get('id'), 'sentence': sentence})
        log = {
            'at': _iso(outcome['closeTime']),
            'symbol': position.get('symbol'),
            'entered': False,
            'sentence': sentence,
        }
        payload['decisions'] = [log] + list(payload.get('decisions') or [])[:39]
        payload['activity'] = sentence
        payload['lastNote'] = sentence
    payload['positions'] = still
    return closed_now


def _run():
    if not _configured():
        return {'ok': False, 'reason': 'supabase_not_configured'}
    agents = _supabase(
        'GET',
        f'/rest/v1/agents?client_id=eq.{CLIENT}&select=bot_id,payload,learned',
        prefer='return=representation',
    ) or []
    checked = 0
    skipped = 0
    closed = []
    for row in agents:
        payload = row.get('payload') if isinstance(row.get('payload'), dict) else {}
        if isinstance(row.get('learned'), dict) and not payload.get('learned'):
            payload['learned'] = row['learned']
        if payload.get('status') != 'running':
            continue
        symbol = str(payload.get('symbol') or 'BTC').upper().replace('USDT', '')
        ctx = __import__('ssl').create_default_context()
        try:
            klines = analyze._fetch_json(
                analyze.FUTURES_HOSTS,
                f'/fapi/v1/klines?symbol={symbol}USDT&interval={INTERVAL}&limit=120',
                ctx,
            )
            source = 'futures'
        except Exception:
            klines = analyze._fetch_json(
                analyze.SPOT_HOSTS,
                f'/api/v3/klines?symbol={symbol}USDT&interval={INTERVAL}&limit=120',
                ctx,
            )
            source = 'spot'
        closed_rows, meta = analyze.closed_klines(klines, INTERVAL)
        if not closed_rows or not meta:
            continue
        bars = _bars(closed_rows)
        just_closed = _settle(row['bot_id'], payload, bars)
        closed.extend(just_closed)
        candle = int(meta['open'])
        already = int(payload.get('lastCandleOpen') or 0) == candle
        if not already:
            existing = _supabase(
                'GET',
                f'/rest/v1/server_decisions?bot_id=eq.{row["bot_id"]}&candle_open=eq.{candle}&select=bot_id',
                prefer='return=representation',
            ) or []
            already = bool(existing)
        if already:
            skipped += 1
            _supabase(
                'POST',
                '/rest/v1/agents?on_conflict=client_id,bot_id',
                [{'client_id': CLIENT, 'bot_id': row['bot_id'], 'payload': payload, 'learned': payload.get('learned') or {}}],
                prefer='resolution=merge-duplicates,return=minimal',
            )
            continue
        funding = None
        try:
            premium = analyze._fetch_json(analyze.FUTURES_HOSTS, f'/fapi/v1/premiumIndex?symbol={symbol}USDT', ctx)
            if isinstance(premium, dict) and premium.get('lastFundingRate') is not None:
                funding = float(premium['lastFundingRate'])
        except Exception:
            funding = None
        result = analyze.build_signal(symbol, 'SHORT', klines, INTERVAL, 0.0, 0.0, 10, funding, None, source)
        text = _sentence(result)
        entered = result.get('decision') == 'ENTER' and result.get('direction') == 'SHORT'
        positions = list(payload.get('positions') or [])
        if entered and not positions and result.get('price') and result.get('tp') and result.get('sl'):
            leverage = min(50, int(payload.get('maxLeverage') or 10))
            margin = 100.0
            opened = {
                'id': f"{row['bot_id']}-{candle}",
                'symbol': symbol,
                'direction': 'SHORT',
                'entry': result['price'],
                'tp': result['tp'],
                'sl': result['sl'],
                'liq': result['price'] * (1 + max(0.0, 1 / leverage - 0.004)),
                'leverage': leverage,
                'margin': margin,
                'size': margin * leverage,
                'fee': margin * leverage * paper_engine.FEE,
                'confidence': result.get('confidence') or 0,
                'entryCandleOpen': candle,
                'timestamp': _iso(meta['close']),
                'source': 'server',
                'origin': 'server',
            }
            positions = [opened]
            _supabase(
                'POST',
                '/rest/v1/paper_positions?on_conflict=client_id,id',
                [{'client_id': CLIENT, 'id': opened['id'], 'payload': opened}],
                prefer='resolution=merge-duplicates,return=minimal',
            )
        log = {
            'at': _iso(meta['close']),
            'symbol': symbol,
            'entered': bool(positions) and entered,
            'sentence': text,
        }
        payload.update({
            'lastCandleOpen': candle,
            'activity': text,
            'lastNote': text,
            'decisions': [log] + list(payload.get('decisions') or [])[:39],
            'positions': positions,
            'server': True,
            'status': 'running',
            'maxLeverage': min(50, int(payload.get('maxLeverage') or 10)),
        })
        _supabase(
            'POST',
            '/rest/v1/agents?on_conflict=client_id,bot_id',
            [{'client_id': CLIENT, 'bot_id': row['bot_id'], 'payload': payload, 'learned': payload.get('learned') or {}}],
            prefer='resolution=merge-duplicates,return=minimal',
        )
        _supabase(
            'POST',
            '/rest/v1/server_decisions?on_conflict=bot_id,candle_open',
            [{'bot_id': row['bot_id'], 'candle_open': candle, 'symbol': symbol, 'decision': result.get('decision') or 'WAIT', 'sentence': text}],
            prefer='resolution=ignore-duplicates,return=minimal',
        )
        checked += 1
    return {'ok': True, 'checked': checked, 'skipped': skipped, 'closed': closed}


class handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if not (os.environ.get('CRON_SECRET') or '').strip():
            self._send(503, {'ok': False, 'reason': 'cron_secret_missing'})
            return
        if not _authorized(self):
            self._send(401, {'ok': False, 'reason': 'unauthorized'})
            return
        try:
            self._send(200, _run())
        except Exception as exc:
            self._send(500, {'ok': False, 'reason': str(exc)[:180]})

    def _send(self, status, data):
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(raw)
