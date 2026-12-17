"""Paper-trading learning sync.

Reads and writes agent state in Supabase when SUPABASE_URL and
SUPABASE_SERVICE_ROLE_KEY are set. When they are absent, every call
returns persisted=false and the browser keeps localStorage / IndexedDB.

Nothing in this module sends an order to an exchange.
"""

from http.server import BaseHTTPRequestHandler
import json
import os
import re
import urllib.error
import urllib.request

CLIENT_RE = re.compile(r'^[A-Za-z0-9_-]{8,80}$')
ID_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,120}$')
BOT_RE = re.compile(r'^[A-Za-z0-9_.:-]{1,80}$')

MAX_TRADES = 500
MAX_AGENTS = 40
MAX_POSITIONS = 30
MAX_SNAPSHOTS = 20
MAX_BODY = 2_500_000


class SupabaseError(Exception):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status
        self.detail = detail[:400]


def _credentials():
    url = (os.environ.get('SUPABASE_URL') or '').strip().rstrip('/')
    key = (os.environ.get('SUPABASE_SERVICE_ROLE_KEY') or '').strip()
    if not url or not key:
        return None, None
    return url, key


def _configured():
    url, key = _credentials()
    return bool(url and key)


def _num(value, default=0.0):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    if number != number or number in (float('inf'), float('-inf')):
        return default
    return number


def _ts(value):
    if not isinstance(value, str):
        return None
    if len(value) < 10 or len(value) > 40 or 'T' not in value:
        return None
    return value


def _is_legacy_jwt(key):
    """Old service_role keys are JWTs. sb_secret_ keys are opaque and must not be sent as Bearer."""
    return key.startswith('eyJ') and key.count('.') == 2


def _supabase(method, path, body=None, prefer='return=minimal'):
    base, key = _credentials()
    if not base:
        raise SupabaseError(0, 'supabase_not_configured')
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header('apikey', key)
    req.add_header('Content-Type', 'application/json')
    if _is_legacy_jwt(key):
        req.add_header('Authorization', 'Bearer ' + key)
    if prefer:
        req.add_header('Prefer', prefer)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode()[:400]
        raise SupabaseError(exc.code, detail) from exc


def _schema_missing(exc):
    text = exc.detail.lower()
    return 'pgrst205' in text or '42p01' in text or 'does not exist' in text or 'schema cache' in text


def _in_filter(ids):
    safe = [i for i in ids if isinstance(i, str) and ID_RE.match(i)]
    if not safe:
        return None
    return '(' + ','.join(safe) + ')'


def _upsert_profile(client_id, profile):
    profile = profile if isinstance(profile, dict) else {}
    balance = max(0.0, _num(profile.get('balance'), 10000))
    initial = max(0.0, _num(profile.get('initial_balance'), balance or 10000))
    max_pos = int(_num(profile.get('max_positions'), 3))
    max_pos = min(20, max(1, max_pos))
    symbol = str(profile.get('symbol') or 'BTC')[:20]
    mode = str(profile.get('mode') or 'intraday')[:20]
    timeframe = str(profile.get('timeframe') or '15m')[:8]
    rows = _supabase(
        'POST',
        '/rest/v1/paper_profiles?on_conflict=client_id',
        [{
            'client_id': client_id,
            'balance': balance,
            'initial_balance': initial,
            'max_positions': max_pos,
            'symbol': symbol,
            'mode': mode,
            'timeframe': timeframe,
        }],
        prefer='resolution=merge-duplicates,return=representation',
    )
    if isinstance(rows, list) and rows:
        return rows[0]
    return {'client_id': client_id, 'balance': balance}


def _sync_positions(client_id, positions):
    rows = []
    ids = []
    if isinstance(positions, list):
        for pos in positions[:MAX_POSITIONS]:
            if not isinstance(pos, dict):
                continue
            pid = pos.get('id')
            if not isinstance(pid, str) or not ID_RE.match(pid):
                continue
            ids.append(pid)
            rows.append({'client_id': client_id, 'id': pid, 'payload': pos})
    if rows:
        _supabase(
            'POST',
            '/rest/v1/paper_positions?on_conflict=client_id,id',
            rows,
            prefer='resolution=merge-duplicates,return=minimal',
        )
    filt = _in_filter(ids)
    if filt:
        _supabase('DELETE', f'/rest/v1/paper_positions?client_id=eq.{client_id}&id=not.in.{filt}')
    else:
        _supabase('DELETE', f'/rest/v1/paper_positions?client_id=eq.{client_id}')
    return len(rows)


def _trade_row(client_id, trade):
    tid = trade.get('id')
    if not isinstance(tid, str) or not ID_RE.match(tid):
        return None
    bot_id = str(trade.get('botId') or 'manual')[:80]
    if not BOT_RE.match(bot_id):
        bot_id = 'manual'
    pnl = trade.get('pnl')
    origin = str(trade.get('origin') or 'paper')
    if origin not in ('paper', 'backtest', 'server', 'scalper'):
        origin = 'paper'
    return {
        'client_id': client_id,
        'id': tid,
        'bot_id': bot_id,
        'symbol': str(trade.get('symbol') or '')[:30] or None,
        'pnl': None if pnl is None else _num(pnl, 0.0),
        'closed_at': _ts(trade.get('closedAt') or trade.get('closed_at')),
        'origin': origin,
        'payload': trade,
    }


def _sync_trades(client_id, trades, purge):
    if purge:
        _supabase('DELETE', f'/rest/v1/paper_trades?client_id=eq.{client_id}')
    rows = []
    seen = set()
    if isinstance(trades, list):
        for trade in trades[-MAX_TRADES:]:
            if not isinstance(trade, dict):
                continue
            row = _trade_row(client_id, trade)
            if not row or row['id'] in seen:
                continue
            seen.add(row['id'])
            rows.append(row)
    if rows:
        # Chunk so a long history still fits a single PostgREST call budget.
        for i in range(0, len(rows), 100):
            _supabase(
                'POST',
                '/rest/v1/paper_trades?on_conflict=client_id,id',
                rows[i:i + 100],
                prefer='resolution=merge-duplicates,return=minimal',
            )
    return len(rows)


def _sync_agents(client_id, agents):
    rows = []
    ids = []
    if isinstance(agents, list):
        for agent in agents[:MAX_AGENTS]:
            if not isinstance(agent, dict):
                continue
            bot_id = agent.get('id') or agent.get('bot_id')
            if not isinstance(bot_id, str) or not BOT_RE.match(bot_id):
                continue
            ids.append(bot_id)
            learned = agent.get('learned') if isinstance(agent.get('learned'), dict) else {}
            rows.append({
                'client_id': client_id,
                'bot_id': bot_id,
                'payload': agent,
                'learned': learned,
            })
    if rows:
        _supabase(
            'POST',
            '/rest/v1/agents?on_conflict=client_id,bot_id',
            rows,
            prefer='resolution=merge-duplicates,return=minimal',
        )
    filt = _in_filter(ids)
    if filt:
        _supabase('DELETE', f'/rest/v1/agents?client_id=eq.{client_id}&bot_id=not.in.{filt}')
    else:
        _supabase('DELETE', f'/rest/v1/agents?client_id=eq.{client_id}')
    return len(rows)


def _sync_runtime(client_id, runtime):
    runtime = runtime if isinstance(runtime, dict) else {}

    def blob(key):
        value = runtime.get(key)
        return value if isinstance(value, dict) else {}

    _supabase(
        'POST',
        '/rest/v1/agent_runtime?on_conflict=client_id',
        [{
            'client_id': client_id,
            'autonomy': blob('autonomy'),
            'risk_config': blob('risk_config'),
            'learning_stats': blob('learning_stats'),
            'smart_history': blob('smart_history'),
        }],
        prefer='resolution=merge-duplicates,return=minimal',
    )


def _insert_snapshots(client_id, snapshots):
    rows = []
    if isinstance(snapshots, list):
        for snap in snapshots[:MAX_SNAPSHOTS]:
            if not isinstance(snap, dict):
                continue
            bot_id = snap.get('bot_id') or snap.get('botId')
            learned = snap.get('learned')
            if not isinstance(bot_id, str) or not BOT_RE.match(bot_id):
                continue
            if not isinstance(learned, dict):
                continue
            rows.append({'client_id': client_id, 'bot_id': bot_id, 'learned': learned})
    if rows:
        _supabase('POST', '/rest/v1/learning_snapshots', rows, prefer='return=minimal')
    return len(rows)


def _load(client_id):
    profiles = _supabase(
        'GET',
        f'/rest/v1/paper_profiles?client_id=eq.{client_id}&select=*',
        prefer='return=representation',
    ) or []
    positions = _supabase(
        'GET',
        f'/rest/v1/paper_positions?client_id=eq.{client_id}&select=payload',
        prefer='return=representation',
    ) or []
    trades = _supabase(
        'GET',
        f'/rest/v1/paper_trades?client_id=eq.{client_id}&select=payload&order=closed_at.desc.nullslast&limit={MAX_TRADES}',
        prefer='return=representation',
    ) or []
    agents = _supabase(
        'GET',
        f'/rest/v1/agents?client_id=eq.{client_id}&select=bot_id,payload,learned',
        prefer='return=representation',
    ) or []
    runtime_rows = _supabase(
        'GET',
        f'/rest/v1/agent_runtime?client_id=eq.{client_id}&select=autonomy,risk_config,learning_stats,smart_history,updated_at',
        prefer='return=representation',
    ) or []
    snapshots = _supabase(
        'GET',
        f'/rest/v1/learning_snapshots?client_id=eq.{client_id}&select=bot_id,learned,created_at&order=created_at.desc&limit=50',
        prefer='return=representation',
    ) or []

    agent_payloads = []
    for row in agents:
        payload = row.get('payload') if isinstance(row.get('payload'), dict) else {}
        learned = row.get('learned') if isinstance(row.get('learned'), dict) else {}
        if learned and not payload.get('learned'):
            payload['learned'] = learned
        if not payload.get('id'):
            payload['id'] = row.get('bot_id')
        agent_payloads.append(payload)

    runtime = runtime_rows[0] if runtime_rows else {}
    profile = None
    if profiles:
        profile = profiles[0]
        profile['balance'] = _num(profile.get('balance'), 10000)
        profile['initial_balance'] = _num(profile.get('initial_balance'), profile['balance'])
        profile['max_positions'] = int(_num(profile.get('max_positions'), 3))
    return {
        'persisted': True,
        'profile': profile,
        'positions': [r.get('payload') for r in positions if isinstance(r.get('payload'), dict)],
        'trades': [r.get('payload') for r in trades if isinstance(r.get('payload'), dict)],
        'agents': agent_payloads,
        'runtime': runtime,
        'snapshots': snapshots,
    }


def _read_json(handler):
    length = int(handler.headers.get('Content-Length', 0) or 0)
    if length < 0 or length > MAX_BODY:
        raise ValueError('body too large')
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    return json.loads(raw.decode() or '{}')


class handler(BaseHTTPRequestHandler):
    def do_OPTIONS(self):
        self._send(200, {'ok': True})

    def do_GET(self):
        if not _configured():
            self._send(200, {'persisted': False, 'reason': 'supabase_not_configured'})
            return
        from urllib.parse import parse_qs, urlparse
        client_id = (parse_qs(urlparse(self.path).query).get('client_id') or [''])[0]
        if not client_id:
            self._send(200, {'persisted': True})
            return
        if not CLIENT_RE.match(client_id):
            self._send(400, {'persisted': False, 'reason': 'invalid_client_id'})
            return
        try:
            self._send(200, _load(client_id))
        except SupabaseError as exc:
            self._send_supabase_error(exc)

    def do_POST(self):
        if not _configured():
            self._send(200, {'persisted': False, 'reason': 'supabase_not_configured'})
            return
        try:
            body = _read_json(self)
        except (ValueError, json.JSONDecodeError):
            self._send(400, {'persisted': False, 'reason': 'invalid_json'})
            return
        client_id = body.get('client_id') if isinstance(body, dict) else None
        if not isinstance(client_id, str) or not CLIENT_RE.match(client_id):
            self._send(400, {'persisted': False, 'reason': 'invalid_client_id'})
            return
        try:
            profile = _upsert_profile(client_id, body.get('profile'))
            positions = _sync_positions(client_id, body.get('positions'))
            trades = _sync_trades(client_id, body.get('trades'), bool(body.get('purge_trades')))
            agents = _sync_agents(client_id, body.get('agents'))
            _sync_runtime(client_id, body.get('runtime'))
            snapshots = _insert_snapshots(client_id, body.get('snapshots'))
        except SupabaseError as exc:
            self._send_supabase_error(exc)
            return
        self._send(200, {
            'persisted': True,
            'profile': profile,
            'counts': {
                'positions': positions,
                'trades': trades,
                'agents': agents,
                'snapshots': snapshots,
            },
        })

    def _send_supabase_error(self, exc):
        if _schema_missing(exc):
            self._send(200, {
                'persisted': False,
                'reason': 'schema_missing',
                'detail': 'Run supabase/migrations/20251215120000_learning_state.sql',
            })
            return
        self._send(502, {'persisted': False, 'reason': 'supabase_error'})

    def _send(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)
