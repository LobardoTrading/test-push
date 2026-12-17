/* ========================================
   CLOUD SYNC — Supabase learning persistence
   Paper trading only. No live orders.

   Pushes trades, open positions, lab agents (knowledge +
   learned weights) and runtime stats to /api/learning.
   When Supabase env vars are missing the API returns
   persisted=false and this module stays on local storage.
   ======================================== */

const CloudSync = {

    clientId: null,
    mode: 'unknown', // unknown | cloud | local
    reason: '',
    _timer: null,
    _pushing: false,
    _pushQueued: false,
    _applying: false,
    _DELAY: 2000,

    initClientId() {
        try {
            let id = localStorage.getItem('tp_client_id');
            if (!id || !/^[A-Za-z0-9_-]{8,80}$/.test(id)) {
                id = (crypto.randomUUID && crypto.randomUUID()) || (`c_${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`);
                id = id.replace(/[^A-Za-z0-9_-]/g, '').slice(0, 80);
                localStorage.setItem('tp_client_id', id);
            }
            this.clientId = id;
        } catch (e) {
            this.clientId = 'localclient';
        }
        return this.clientId;
    },

    async hydrate() {
        this.initClientId();
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 6000);
        try {
            const resp = await fetch(`/api/learning?client_id=${encodeURIComponent(this.clientId)}`, {
                signal: ctrl.signal,
                cache: 'no-store',
            });
            const data = await resp.json();
            if (!resp.ok || !data || data.persisted === false) {
                this.mode = 'local';
                this.reason = (data && data.reason) || `http_${resp.status}`;
                return;
            }
            this.mode = 'cloud';
            this.reason = '';
            const localRev = this._rev('tp_local_rev');
            const syncedRev = this._rev('tp_synced_rev');
            const dirty = localRev > syncedRev;
            const serverAt = (data.profile && data.profile.updated_at) || '';
            const seen = localStorage.getItem('tp_server_updated_at') || '';
            if (!dirty && serverAt && serverAt !== seen && this._hasRemoteState(data)) {
                this._apply(data);
                localStorage.setItem('tp_server_updated_at', serverAt);
                localStorage.setItem('tp_synced_rev', String(this._rev('tp_local_rev')));
            } else if (dirty || this._hasLocalState()) {
                this.schedulePush();
            }
        } catch (e) {
            this.mode = 'local';
            this.reason = e.name === 'AbortError' ? 'timeout' : 'unreachable';
            console.warn('CloudSync: staying on local storage', this.reason);
        } finally {
            clearTimeout(timer);
            this.updateBadge();
        }
    },

    markDirty(reason) {
        if (this._applying) return;
        try {
            const next = this._rev('tp_local_rev') + 1;
            localStorage.setItem('tp_local_rev', String(next));
        } catch (e) { /* private mode */ }
        if (this.mode === 'local') return;
        this.schedulePush();
        if (reason) this._lastReason = reason;
    },

    schedulePush() {
        if (this.mode === 'local') return;
        if (this._timer) clearTimeout(this._timer);
        this._timer = setTimeout(() => this.push(), this._DELAY);
    },

    purgeTrades() {
        try { localStorage.setItem('tp_purge_trades', '1'); } catch (e) {}
        this.markDirty('purge');
    },

    queueSnapshot(botId, learned) {
        if (!botId || !learned) return;
        try {
            const key = 'tp_learning_pending_snapshots';
            const list = JSON.parse(localStorage.getItem(key) || '[]');
            list.push({ bot_id: botId, learned, at: new Date().toISOString() });
            localStorage.setItem(key, JSON.stringify(list.slice(-30)));
        } catch (e) {}
        this.markDirty('retrain');
    },

    async push() {
        if (this.mode !== 'cloud') return;
        if (this._pushing) {
            this._pushQueued = true;
            return;
        }
        this._pushing = true;
        this.updateBadge('SYNC…');
        const rev = this._rev('tp_local_rev');
        try {
            const resp = await fetch('/api/learning', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(this._collect()),
            });
            const data = await resp.json().catch(() => ({}));
            if (data && data.persisted === false && data.reason !== 'supabase_error') {
                this.mode = 'local';
                this.reason = data.reason || 'unavailable';
                return;
            }
            if (!resp.ok || !data || data.persisted !== true) {
                console.warn('CloudSync push failed', resp.status, data && data.reason);
                return;
            }
            if (data.profile && data.profile.updated_at) {
                localStorage.setItem('tp_server_updated_at', data.profile.updated_at);
            }
            if (this._rev('tp_local_rev') === rev) {
                localStorage.setItem('tp_synced_rev', String(rev));
            }
            localStorage.removeItem('tp_purge_trades');
            localStorage.setItem('tp_learning_pending_snapshots', '[]');
        } catch (e) {
            console.warn('CloudSync push error', e.message);
        } finally {
            this._pushing = false;
            this.updateBadge();
            if (this._pushQueued) {
                this._pushQueued = false;
                this.schedulePush();
            }
        }
    },

    flush() {
        if (this.mode !== 'cloud' || !navigator.sendBeacon) return;
        try {
            const blob = new Blob([JSON.stringify(this._collect())], { type: 'application/json' });
            navigator.sendBeacon('/api/learning', blob);
        } catch (e) {}
    },

    updateBadge(label) {
        const el = document.getElementById('cloudSyncBadge');
        if (!el) return;
        if (!label) {
            if (this.mode === 'cloud') label = 'SUPABASE';
            else if (this.reason === 'schema_missing') label = 'SIN TABLAS';
            else label = 'LOCAL';
        }
        el.textContent = label;
        const hint = this.mode === 'cloud'
            ? 'El aprendizaje de paper está en Supabase'
            : `El aprendizaje vive solo en este navegador (${this.reason || 'sin base'})`;
        el.title = hint;
    },

    _rev(key) {
        const n = Number(localStorage.getItem(key) || 0);
        return Number.isFinite(n) ? n : 0;
    },

    _read(key, fallback) {
        try {
            const raw = localStorage.getItem(key);
            if (!raw) return fallback;
            return JSON.parse(raw);
        } catch (e) {
            return fallback;
        }
    },

    _hasRemoteState(data) {
        return !!data.profile ||
            (data.trades && data.trades.length) ||
            (data.agents && data.agents.length) ||
            (data.positions && data.positions.length);
    },

    _hasLocalState() {
        const bots = this._read('tp_lab_bots', []);
        const history = this._read('tp_history', []);
        const positions = this._read('tp_positions', []);
        return (bots && bots.length) || (history && history.length) || (positions && positions.length);
    },

    _normalizeTrade(trade, bot) {
        if (!trade || typeof trade !== 'object') return null;
        const id = trade.id || (bot ? `bot_${bot.id}_${trade.closedAt || trade.timestamp || ''}` : '');
        if (!id) return null;
        return {
            ...trade,
            id,
            exit: trade.exit != null ? trade.exit : trade.exitPrice,
            openedAt: trade.openedAt || trade.timestamp || null,
            closedAt: trade.closedAt || null,
            botId: trade.botId || (bot && bot.id) || 'manual',
            botName: trade.botName || (bot && bot.name) || 'Manual',
        };
    },

    _collectTrades() {
        const map = new Map();
        const history = this._read(CONFIG.STORAGE.HISTORY || 'tp_history', []);
        if (Array.isArray(history)) {
            history.forEach(t => {
                const n = this._normalizeTrade(t, null);
                if (n) map.set(n.id, n);
            });
        }
        const scalps = this._read('tp_scalp_trades', []);
        if (Array.isArray(scalps)) {
            scalps.forEach(t => {
                const n = this._normalizeTrade(t, null);
                if (n) map.set(n.id, n);
            });
        }
        const bots = this._read('tp_lab_bots', []);
        if (Array.isArray(bots)) {
            bots.forEach(bot => {
                (bot.trades || []).forEach(t => {
                    const n = this._normalizeTrade(t, bot);
                    if (n) map.set(n.id, n);
                });
            });
        }
        return Array.from(map.values()).slice(-500);
    },

    _slimAgent(bot) {
        const copy = { ...bot };
        // Trades are stored in paper_trades and stitched back on load.
        delete copy.trades;
        if (Array.isArray(copy.knowledge) && copy.knowledge.length > 120) {
            copy.knowledge = copy.knowledge.slice(-120);
        }
        return copy;
    },

    _collect() {
        const bots = this._read('tp_lab_bots', []);
        return {
            client_id: this.clientId,
            purge_trades: localStorage.getItem('tp_purge_trades') === '1',
            profile: {
                balance: State.balance,
                initial_balance: Number(localStorage.getItem('tp_initial_balance') || State.balance || CONFIG.TRADING.DEFAULT_BALANCE),
                max_positions: State.maxPositions,
                symbol: State.symbol,
                mode: State.mode,
                timeframe: State.timeframe,
            },
            positions: Array.isArray(State.positions) ? State.positions : [],
            trades: this._collectTrades(),
            agents: Array.isArray(bots) ? bots.slice(0, 40).map(b => this._slimAgent(b)) : [],
            runtime: {
                autonomy: this._read('tp_autonomy', {}),
                risk_config: this._read('tp_risk_config', {}),
                learning_stats: this._read('tp_learning_runtime', {}),
                smart_history: this._read('tp_smart_history', {}),
            },
            snapshots: this._read('tp_learning_pending_snapshots', []),
        };
    },

    _apply(data) {
        this._applying = true;
        try {
            const profile = data.profile || {};
            if (typeof profile.balance === 'number') {
                State.balance = profile.balance;
                State._store(CONFIG.STORAGE.BALANCE, String(profile.balance));
            }
            if (profile.initial_balance != null) {
                localStorage.setItem('tp_initial_balance', String(profile.initial_balance));
            }
            if (profile.max_positions) {
                State.maxPositions = profile.max_positions;
                State._store('tp_maxPositions', String(profile.max_positions));
            }
            if (profile.symbol) {
                State.symbol = profile.symbol;
                State._store('tp_symbol', profile.symbol);
            }
            if (profile.mode) {
                State.mode = profile.mode;
                State._store('tp_mode', profile.mode);
            }
            if (profile.timeframe) {
                State.timeframe = profile.timeframe;
                State._store('tp_timeframe', profile.timeframe);
            }

            const positions = Array.isArray(data.positions) ? data.positions.filter(p => State._validatePosition(p)) : [];
            State.positions = positions;
            State._store(CONFIG.STORAGE.POSITIONS, JSON.stringify(positions));

            const trades = Array.isArray(data.trades) ? data.trades : [];
            const byBot = {};
            trades.forEach(t => {
                const n = this._normalizeTrade(t, null);
                if (!n) return;
                const key = n.botId || 'manual';
                if (!byBot[key]) byBot[key] = [];
                byBot[key].push(n);
            });

            const history = trades.map(t => this._normalizeTrade(t, null)).filter(Boolean).slice(-500);
            localStorage.setItem(CONFIG.STORAGE.HISTORY || 'tp_history', JSON.stringify(history));

            const agents = Array.isArray(data.agents) ? data.agents : [];
            if (agents.length) {
                agents.forEach(bot => {
                    const rows = byBot[bot.id];
                    if (rows && rows.length) bot.trades = rows.slice(-200);
                    else if (!Array.isArray(bot.trades)) bot.trades = [];
                    if (!Array.isArray(bot.knowledge)) bot.knowledge = [];
                });
                localStorage.setItem('tp_lab_bots', JSON.stringify(agents));
            }

            const runtime = data.runtime || {};
            if (runtime.autonomy && Object.keys(runtime.autonomy).length) {
                localStorage.setItem('tp_autonomy', JSON.stringify(runtime.autonomy));
            }
            if (runtime.risk_config && Object.keys(runtime.risk_config).length) {
                localStorage.setItem('tp_risk_config', JSON.stringify(runtime.risk_config));
            }
            if (runtime.learning_stats && Object.keys(runtime.learning_stats).length) {
                localStorage.setItem('tp_learning_runtime', JSON.stringify(runtime.learning_stats));
            }
            if (runtime.smart_history && Object.keys(runtime.smart_history).length) {
                localStorage.setItem('tp_smart_history', JSON.stringify(runtime.smart_history));
            }

            if (typeof TradeDB !== 'undefined' && history.length) {
                TradeDB.importData({ trades: history }).catch(e => console.warn('TradeDB import', e));
            }
            console.log(`CloudSync: restored ${history.length} trades, ${agents.length} agents`);
        } finally {
            this._applying = false;
        }
    },
};
