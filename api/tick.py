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
    for row in agents:
        payload = row.get('payload') if isinstance(row.get('payload'), dict) else {}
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
        closed, meta = analyze.closed_klines(klines, INTERVAL)
        if not closed or not meta:
            continue
        candle = int(meta['open'])
        if int(payload.get('lastCandleOpen') or 0) == candle:
            skipped += 1
            continue
        existing = _supabase(
            'GET',
            f'/rest/v1/server_decisions?bot_id=eq.{row["bot_id"]}&candle_open=eq.{candle}&select=bot_id',
            prefer='return=representation',
        ) or []
        if existing:
            skipped += 1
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
            leverage = min(20, int(payload.get('maxLeverage') or 10))
            margin = 100.0
            positions = [{
                'id': f"{row['bot_id']}-{candle}",
                'symbol': symbol,
                'direction': 'SHORT',
                'entry': result['price'],
                'tp': result['tp'],
                'sl': result['sl'],
                'leverage': leverage,
                'margin': margin,
                'size': margin * leverage,
                'fee': margin * leverage * 0.0005,
                'timestamp': analyze.time.strftime('%Y-%m-%dT%H:%M:%SZ', analyze.time.gmtime()),
                'source': 'server',
                'origin': 'server',
            }]
            _supabase(
                'POST',
                '/rest/v1/paper_positions?on_conflict=client_id,id',
                [{'client_id': CLIENT, 'id': positions[0]['id'], 'payload': positions[0]}],
                prefer='resolution=merge-duplicates,return=minimal',
            )
        log = {'at': analyze.time.strftime('%Y-%m-%dT%H:%M:%SZ', analyze.time.gmtime()), 'symbol': symbol, 'entered': bool(positions) and entered, 'sentence': text}
        decisions = [log] + list(payload.get('decisions') or [])[:39]
        payload.update({
            'lastCandleOpen': candle,
            'activity': text,
            'lastNote': text,
            'decisions': decisions,
            'positions': positions,
            'server': True,
            'status': 'running',
            'maxLeverage': min(20, int(payload.get('maxLeverage') or 10)),
        })
        _supabase(
            'POST',
            '/rest/v1/agents?on_conflict=client_id,bot_id',
            [{'client_id': CLIENT, 'bot_id': row['bot_id'], 'payload': payload, 'learned': row.get('learned') or {}}],
            prefer='resolution=merge-duplicates,return=minimal',
        )
        _supabase(
            'POST',
            '/rest/v1/server_decisions?on_conflict=bot_id,candle_open',
            [{'bot_id': row['bot_id'], 'candle_open': candle, 'symbol': symbol, 'decision': result.get('decision') or 'WAIT', 'sentence': text}],
            prefer='resolution=ignore-duplicates,return=minimal',
        )
        checked += 1
    return {'ok': True, 'checked': checked, 'skipped': skipped}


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
