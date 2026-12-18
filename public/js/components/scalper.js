/* Live paper scalper. Limit shorts only. No real orders.
   A fill exists only when a real trade prints at or through the limit. */

const ScalpEngine = {
    MAKER: 0.0002,
    TAKER: 0.0005,
    SLIP: 0.0002,
    MAX_OPEN: 4,

    liqDistance(lev) {
        const n = Number(lev) || 1;
        return Math.max(0, 1 / n - 0.004);
    },

    clampStop(stop, lev) {
        const room = this.liqDistance(lev) * 0.75;
        if (room <= 0) return 0;
        return Math.min(Number(stop) || 0, room);
    },

    bookView(bids, asks) {
        if (!bids || !asks || !bids.length || !asks.length) return null;
        const bid = Number(bids[0][0]);
        const ask = Number(asks[0][0]);
        if (!(bid > 0) || !(ask > 0) || ask < bid) return null;
        let bidN = 0;
        let askN = 0;
        bids.forEach(row => { bidN += Number(row[0]) * Number(row[1]); });
        asks.forEach(row => { askN += Number(row[0]) * Number(row[1]); });
        const total = bidN + askN;
        const mid = (bid + ask) / 2;
        return {
            bid, ask, mid,
            imbalance: total ? (bidN - askN) / total : 0,
            spreadBps: mid ? ((ask - bid) / mid) * 10000 : 0,
        };
    },

    flowDelta(trades, now, windowMs) {
        let buy = 0;
        let sell = 0;
        (trades || []).forEach(trade => {
            if (now - trade.t > windowMs) return;
            const notion = trade.price * trade.qty;
            if (trade.sellAggr) sell += notion;
            else buy += notion;
        });
        return buy - sell;
    },

    impulse(samples, now, windowMs) {
        let last = null;
        let old = null;
        (samples || []).forEach(sample => {
            const age = now - sample.t;
            if (age < 0 || age > windowMs) return;
            if (!last || sample.t >= last.t) last = sample;
            if (!old || sample.t <= old.t) old = sample;
        });
        if (!last || !old || !(old.price > 0) || last.t === old.t) return last && old && last.t === old.t ? 0 : null;
        return last.price / old.price - 1;
    },

    explain(book, impulse15, delta5, delta15, cfg) {
        if (!book) return { action: 'skip', reason: 'Sin libro' };
        if (book.spreadBps > cfg.maxSpreadBps) return { action: 'skip', reason: 'Spread muy ancho' };
        if (impulse15 == null || impulse15 < cfg.minImpulse) return { action: 'skip', reason: 'Sin suba corta' };
        if (book.imbalance > cfg.maxImbalance) return { action: 'skip', reason: 'Sin presión vendedora' };
        if (delta15 == null || delta15 >= 0 || delta5 == null || delta5 >= 0) {
            return { action: 'skip', reason: 'Las compras todavía pegan más' };
        }
        return { action: 'short', reason: 'Suba corta, el libro se puso vendedor y las ventas pegan el bid.' };
    },

    shortPnl(entry, exitPrice, margin, leverage, feeIn, feeOut, slip) {
        if (!(entry > 0) || !(margin > 0)) return 0;
        const exitFill = exitPrice * (1 + slip);
        const frac = (entry - exitFill) / entry - feeIn - feeOut;
        return margin * leverage * frac;
    },

    onPrint(state, price, now, cfg) {
        if (!state) return { state: null, event: null };
        if (state.status === 'pending') {
            if (now >= state.placedAt + cfg.expireMs) {
                return { state: null, event: { type: 'expired', symbol: state.symbol } };
            }
            if (price >= state.limit) {
                const opened = Object.assign({}, state, {
                    status: 'open',
                    entry: state.limit,
                    openedAt: now,
                    stop: state.limit * (1 + state.stopPct),
                    tp: state.limit * (1 - state.tpPct),
                    liq: state.limit * (1 + this.liqDistance(state.leverage)),
                });
                return { state: opened, event: { type: 'filled', symbol: state.symbol, price: opened.entry } };
            }
            return { state, event: null };
        }
        if (state.status !== 'open') return { state, event: null };
        if (price >= state.liq) return { state: null, event: this._close(state, state.liq, now, 'liquidacion', this.TAKER, 0, true) };
        if (price >= state.stop) return { state: null, event: this._close(state, state.stop, now, 'tope', this.TAKER, this.SLIP, false) };
        if (now >= state.openedAt + cfg.timeStopMs) return { state: null, event: this._close(state, price, now, 'tiempo', this.TAKER, this.SLIP, false) };
        if (price <= state.tp) return { state: null, event: this._close(state, state.tp, now, 'objetivo', this.MAKER, 0, false) };
        return { state, event: null };
    },

    onMark(state, mark, now, cfg) {
        if (!state || state.status !== 'open') return { state, event: null };
        if (mark >= state.liq) return { state: null, event: this._close(state, state.liq, now, 'liquidacion', this.TAKER, 0, true) };
        if (now >= state.openedAt + cfg.timeStopMs) return { state: null, event: this._close(state, mark, now, 'tiempo', this.TAKER, this.SLIP, false) };
        return { state, event: null };
    },

    _close(state, exitPrice, now, reason, feeOut, slip, liquidated) {
        const pnl = liquidated ? -state.margin : this.shortPnl(state.entry, exitPrice, state.margin, state.leverage, this.MAKER, feeOut, slip);
        return {
            type: reason,
            symbol: state.symbol,
            entry: state.entry,
            exit: exitPrice,
            pnl,
            reason,
            openedAt: state.openedAt,
            closedAt: now,
            durationSec: Math.max(0, Math.round((now - state.openedAt) / 1000)),
            leverage: state.leverage,
            margin: state.margin,
            liquidated,
            fees: reason === 'objetivo' ? 'maker' : 'taker',
        };
    },

    canEnter(symbol, now, pending, positions, cooldowns) {
        if (cooldowns[symbol] && now < cooldowns[symbol]) return { ok: false, reason: 'En enfriamiento' };
        if (pending.some(item => item.symbol === symbol) || positions.some(item => item.symbol === symbol)) {
            return { ok: false, reason: 'Ya hay una orden en esta moneda' };
        }
        if (pending.length + positions.length >= this.MAX_OPEN) return { ok: false, reason: 'Ya hay 4 operaciones abiertas' };
        return { ok: true, reason: '' };
    },

    placeShort(symbol, ask, now, equity, cfg) {
        const margin = Math.min(cfg.marginFrac * equity, 25);
        if (!(margin > 0) || margin > equity) return null;
        return {
            status: 'pending',
            symbol,
            limit: ask,
            placedAt: now,
            stopPct: this.clampStop(cfg.stopPct, cfg.leverage),
            tpPct: cfg.tpPct,
            leverage: cfg.leverage,
            margin,
        };
    },
};

const Scalper = {
    _symbols: ['BTCUSDT', 'ETHUSDT', 'SOLUSDT', 'DOGEUSDT', 'XRPUSDT', 'SUIUSDT'],
    _selected: 'BTCUSDT',
    _books: {},
    _tape: {},
    _marks: {},
    _pending: [],
    _positions: [],
    _closed: [],
    _cooldowns: {},
    _notes: {},
    _equity: 100,
    _initial: 100,
    _status: 'apagado',
    _example: false,
    _sockets: { public: null, market: null },
    _sockState: { public: 'off', market: 'off' },
    _retries: { public: null, market: null },
    _delays: { public: 1000, market: 1000 },
    _timer: null,
    _cfg: {
        marginFrac: 0.10,
        leverage: 20,
        tpPct: 0.005,
        stopPct: 0.004,
        expireMs: 20000,
        timeStopMs: 120000,
        cooldownMs: 120000,
        maxSpreadBps: 4,
        minImpulse: 0.0012,
        maxImbalance: -0.12,
        watchOnly: false,
    },

    open() {
        this._ensure();
        document.getElementById('scalpOverlay').classList.add('active');
        this._render();
        this._boot();
    },

    close() {
        const el = document.getElementById('scalpOverlay');
        if (el) el.classList.remove('active');
    },

    _ensure() {
        if (document.getElementById('scalpOverlay')) return;
        const el = document.createElement('div');
        el.id = 'scalpOverlay';
        el.className = 'scalp-overlay';
        el.innerHTML = '<div class="scalp-shell" id="scalpShell"></div>';
        document.body.appendChild(el);
    },

    _boot() {
        if (this._booted) return;
        this._booted = true;
        this._load();
        this._connect();
        this._timer = setInterval(() => this._tick(Date.now()), 1000);
    },

    _load() {
        try {
            const raw = JSON.parse(localStorage.getItem('tp_scalp_state') || 'null');
            if (!raw) return;
            if (Array.isArray(raw.symbols) && raw.symbols.length) this._symbols = raw.symbols.slice(0, 12);
            if (raw.cfg) this._cfg = Object.assign(this._cfg, raw.cfg);
            if (typeof raw.equity === 'number') this._equity = raw.equity;
            if (typeof raw.initial === 'number') this._initial = raw.initial;
            this._pending = raw.pending || [];
            this._positions = raw.positions || [];
            this._closed = raw.closed || [];
            this._cooldowns = raw.cooldowns || {};
            this._selected = this._symbols.includes(raw.selected) ? raw.selected : this._symbols[0];
        } catch (e) { /* keep defaults */ }
        if (!this._closed.length) {
            try {
                const trades = JSON.parse(localStorage.getItem('tp_scalp_trades') || '[]');
                if (Array.isArray(trades)) this._closed = trades.slice(-80);
            } catch (e) { /* ignore */ }
        }
    },

    _save() {
        const state = {
            symbols: this._symbols,
            selected: this._selected,
            cfg: this._cfg,
            equity: this._equity,
            initial: this._initial,
            pending: this._pending,
            positions: this._positions,
            closed: this._closed.slice(-80),
            cooldowns: this._cooldowns,
        };
        try {
            localStorage.setItem('tp_scalp_state', JSON.stringify(state));
            localStorage.setItem('tp_scalp_trades', JSON.stringify(this._closed.slice(-200)));
        } catch (e) { /* private mode */ }
        if (typeof CloudSync !== 'undefined') CloudSync.markDirty('scalp');
    },

    _streamUrls() {
        const depth = this._symbols.map(sym => `${sym.toLowerCase()}@depth20@100ms`);
        const market = this._symbols.flatMap(sym => {
            const low = sym.toLowerCase();
            return [`${low}@aggTrade`, `${low}@markPrice@1s`];
        });
        return {
            public: `wss://fstream.binance.com/public/stream?streams=${depth.join('/')}`,
            market: `wss://fstream.binance.com/market/stream?streams=${market.join('/')}`,
        };
    },

    _connect() {
        if (this._example) return;
        this._stopSocket();
        const urls = this._streamUrls();
        this._openSocket('public', urls.public);
        this._openSocket('market', urls.market);
    },

    _openSocket(kind, url) {
        let socket;
        try {
            socket = new WebSocket(url);
        } catch (e) {
            this._sockState[kind] = 'off';
            this._refreshStatus();
            return;
        }
        this._sockets[kind] = socket;
        this._sockState[kind] = 'conectando';
        this._refreshStatus();
        socket.onopen = () => {
            if (this._sockets[kind] !== socket) return;
            this._sockState[kind] = 'conectado';
            this._delays[kind] = 1000;
            this._refreshStatus();
        };
        socket.onmessage = (ev) => {
            try { this._onMessage(JSON.parse(ev.data)); }
            catch (e) { /* ignore a bad frame */ }
        };
        socket.onerror = () => {
            if (this._sockets[kind] === socket) this._sockState[kind] = 'off';
        };
        socket.onclose = () => {
            if (this._sockets[kind] !== socket || this._example) return;
            this._sockState[kind] = 'reconectando';
            this._refreshStatus();
            this._retries[kind] = setTimeout(() => this._openSocket(kind, url), this._delays[kind]);
            this._delays[kind] = Math.min(this._delays[kind] * 2, 15000);
        };
    },

    _refreshStatus() {
        if (this._example) {
            this._status = 'ejemplo';
        } else {
            const book = this._sockState.public;
            const flow = this._sockState.market;
            if (book === 'conectado' && flow === 'conectado') this._status = 'conectado';
            else if (book === 'conectado') this._status = 'solo-libro';
            else if (flow === 'conectado') this._status = 'solo-operaciones';
            else if (book === 'reconectando' || flow === 'reconectando') this._status = 'reconectando';
            else if (book === 'off' && flow === 'off') this._status = 'sin-conexion';
            else this._status = 'conectando';
        }
        this._paint();
    },

    _stopSocket() {
        ['public', 'market'].forEach(kind => {
            if (this._retries[kind]) clearTimeout(this._retries[kind]);
            this._retries[kind] = null;
            const socket = this._sockets[kind];
            this._sockets[kind] = null;
            this._sockState[kind] = 'off';
            if (socket) {
                socket.onclose = null;
                try { socket.close(); } catch (e) { /* already closed */ }
            }
        });
    },

    _onMessage(msg) {
        const data = msg.data || msg;
        const event = data.e;
        const now = Date.now();
        let symbol = data.s;
        if (!symbol && msg.stream) symbol = msg.stream.split('@')[0].toUpperCase();
        if (!symbol) return;
        if (event === 'aggTrade') {
            const price = Number(data.p);
            const qty = Number(data.q);
            if (!(price > 0) || !(qty > 0)) return;
            const tape = this._tape[symbol] || (this._tape[symbol] = []);
            tape.push({ t: Number(data.T) || now, price, qty, sellAggr: !!data.m });
            const cutoff = now - 70000;
            while (tape.length && tape[0].t < cutoff) tape.shift();
            this._match(symbol, price, now);
        } else if (data.b || data.bids || data.a || data.asks) {
            const bids = data.b || data.bids || [];
            const asks = data.a || data.asks || [];
            const book = ScalpEngine.bookView(bids, asks);
            if (book) this._books[symbol] = book;
        } else if (event === 'markPriceUpdate') {
            const mark = Number(data.p);
            if (mark > 0) {
                this._marks[symbol] = { price: mark, funding: Number(data.r) };
                this._onMark(symbol, mark, now);
            }
        }
        this._paint();
    },

    _tick(now) {
        if (!document.getElementById('scalpOverlay')?.classList.contains('active') && !this._example) {
            this._expire(now);
            return;
        }
        this._expire(now);
        if (!this._cfg.watchOnly && !this._example) {
            this._symbols.forEach(symbol => this._maybeEnter(symbol, now));
        }
        this._paint();
    },

    _maybeEnter(symbol, now) {
        const book = this._books[symbol];
        const tape = this._tape[symbol] || [];
        const impulse = ScalpEngine.impulse(tape, now, 15000);
        const delta5 = ScalpEngine.flowDelta(tape, now, 5000);
        const delta15 = ScalpEngine.flowDelta(tape, now, 15000);
        const view = ScalpEngine.explain(book, impulse, delta5, delta15, this._cfg);
        const gate = view.action === 'short'
            ? ScalpEngine.canEnter(symbol, now, this._pending, this._positions, this._cooldowns)
            : { ok: false, reason: view.reason };
        this._notes[symbol] = gate.ok ? view.reason : (gate.reason || view.reason);
        if (!gate.ok) return;
        const order = ScalpEngine.placeShort(symbol, book.ask, now, this._equity, this._cfg);
        if (!order) {
            this._notes[symbol] = 'Margen insuficiente';
            return;
        }
        this._pending.push(order);
        this._notes[symbol] = 'Orden límite puesta en la punta vendedora';
        this._save();
    },

    _match(symbol, price, now) {
        const pending = [];
        this._pending.forEach(order => {
            if (order.symbol !== symbol) { pending.push(order); return; }
            const step = ScalpEngine.onPrint(order, price, now, this._cfg);
            if (step.event && step.event.type === 'filled') this._positions.push(step.state);
            else if (step.event && step.event.type === 'expired') this._cool(symbol, now);
            else if (step.state) pending.push(step.state);
        });
        this._pending = pending;
        const positions = [];
        this._positions.forEach(pos => {
            if (pos.symbol !== symbol) { positions.push(pos); return; }
            const step = ScalpEngine.onPrint(pos, price, now, this._cfg);
            if (step.event && step.event.type !== 'filled' && step.event.type !== 'expired') this._applyClose(step.event, now);
            else if (step.state) positions.push(step.state);
        });
        this._positions = positions;
    },

    _onMark(symbol, mark, now) {
        const positions = [];
        this._positions.forEach(pos => {
            if (pos.symbol !== symbol) { positions.push(pos); return; }
            const step = ScalpEngine.onMark(pos, mark, now, this._cfg);
            if (step.event) this._applyClose(step.event, now);
            else if (step.state) positions.push(step.state);
        });
        this._positions = positions;
    },

    _expire(now) {
        const pending = [];
        this._pending.forEach(order => {
            const step = ScalpEngine.onPrint(order, 0, now, this._cfg);
            if (step.event && step.event.type === 'expired') this._cool(order.symbol, now);
            else if (step.state) pending.push(step.state);
        });
        this._pending = pending;
    },

    _cool(symbol, now) {
        this._cooldowns[symbol] = now + this._cfg.cooldownMs;
        this._notes[symbol] = 'En enfriamiento';
    },

    _applyClose(event, now) {
        this._equity += event.pnl;
        this._cool(event.symbol, now);
        const row = Object.assign({
            id: `scalp-${event.symbol}-${event.closedAt}`,
            botId: 'scalp-vivo',
            botName: 'Scalping en vivo',
            origin: 'scalper',
            strategy: 'scalping_vivo',
            paperOnly: true,
        }, event);
        this._closed.unshift(row);
        this._closed = this._closed.slice(0, 80);
        this._save();
    },

    _readCfg() {
        const num = (id, fallback) => {
            const el = document.getElementById(id);
            const value = el ? Number(el.value) : fallback;
            return Number.isFinite(value) ? value : fallback;
        };
        const capital = num('scalpCapital', this._initial);
        if (capital === 50 || capital === 100) {
            if (capital !== this._initial && this._pending.length + this._positions.length === 0) {
                this._initial = capital;
                this._equity = capital;
            }
        }
        this._cfg.marginFrac = num('scalpMargin', 10) / 100;
        this._cfg.leverage = num('scalpLev', 20);
        this._cfg.tpPct = num('scalpTp', 0.5) / 100;
        this._cfg.stopPct = ScalpEngine.clampStop(num('scalpStop', 0.4) / 100, this._cfg.leverage);
        this._cfg.timeStopMs = num('scalpTime', 2) * 60 * 1000;
        this._cfg.cooldownMs = num('scalpCool', 120) * 1000;
        this._cfg.expireMs = num('scalpExpire', 20) * 1000;
        this._cfg.watchOnly = !!document.getElementById('scalpWatch')?.checked;
        this._save();
        this._paint();
    },

    _addSymbol() {
        const el = document.getElementById('scalpAdd');
        let raw = (el && el.value || '').toUpperCase().replace(/[^A-Z0-9]/g, '');
        if (!raw) return;
        if (!raw.endsWith('USDT')) raw += 'USDT';
        if (this._symbols.includes(raw) || this._symbols.length >= 12) return;
        this._symbols.push(raw);
        this._selected = raw;
        if (el) el.value = '';
        this._save();
        if (!this._example) this._connect();
        this._render();
    },

    _select(symbol) {
        this._selected = symbol;
        this._paint();
    },

    showExample() {
        this._example = true;
        this._stopSocket();
        this._status = 'ejemplo';
        const now = Date.now();
        const symbol = 'BTCUSDT';
        this._books[symbol] = ScalpEngine.bookView([[100, 1]], [[100.02, 5]]);
        this._tape[symbol] = [
            { t: now - 14000, price: 100, qty: 0.2, sellAggr: true },
            { t: now - 8000, price: 100.1, qty: 0.2, sellAggr: true },
            { t: now - 2000, price: 100.25, qty: 0.2, sellAggr: true },
        ];
        this._notes[symbol] = '';
        this._maybeEnter(symbol, now);
        const order = this._pending.find(item => item.symbol === symbol);
        if (order) this._match(symbol, order.limit, now + 500);
        const pos = this._positions.find(item => item.symbol === symbol);
        if (pos) this._match(symbol, pos.tp, now + 1500);
        this._render();
    },

    backToLive() {
        this._example = false;
        this._status = 'conectando';
        this._connect();
        this._render();
    },

    _flow(n) {
        if (!Number.isFinite(n)) return '—';
        const word = n < 0 ? 'ventas' : n > 0 ? 'compras' : 'parejo';
        return `${word} ${Math.abs(n).toFixed(0)}`;
    },

    _fmtPx(n) {
        if (n == null || !Number.isFinite(Number(n))) return '—';
        return Number(n).toLocaleString('es-AR', { maximumFractionDigits: n >= 100 ? 2 : 4 });
    },

    _fmtPct(n) {
        if (!Number.isFinite(n)) return '—';
        return `${(n * 100).toFixed(2).replace('.', ',')}%`;
    },

    _money(n) {
        const v = Number(n) || 0;
        return `${v >= 0 ? '+' : ''}${v.toFixed(2).replace('.', ',')} USDT`;
    },

    _stats() {
        const rows = this._closed;
        const wins = rows.filter(row => row.pnl > 0);
        const losses = rows.filter(row => row.pnl < 0);
        const grossP = wins.reduce((s, row) => s + row.pnl, 0);
        const grossL = Math.abs(losses.reduce((s, row) => s + row.pnl, 0));
        return {
            n: rows.length,
            win: rows.length ? Math.round(wins.length / rows.length * 100) : null,
            pf: grossL ? (grossP / grossL) : (grossP ? 99 : 0),
            net: rows.reduce((s, row) => s + row.pnl, 0),
        };
    },

    _reasonLabel(reason) {
        return ({
            tope: 'Tope',
            objetivo: 'Objetivo',
            tiempo: 'Tiempo',
            liquidacion: 'Liquidación',
            expired: 'No se llenó',
        })[reason] || reason;
    },

    _render() {
        const shell = document.getElementById('scalpShell');
        if (!shell) return;
        const cfg = this._cfg;
        const stopShown = (ScalpEngine.clampStop(cfg.stopPct, cfg.leverage) * 100).toFixed(2);
        const liq = (ScalpEngine.liqDistance(cfg.leverage) * 100).toFixed(1).replace('.', ',');
        shell.innerHTML = `
            <header class="scalp-top">
                <div>
                    <h2>Scalping en vivo</h2>
                    <p class="scalp-banner">Simulado en vivo (sin dinero real)</p>
                </div>
                <div class="scalp-top-actions">
                    <span id="scalpStatus" class="scalp-status"></span>
                    <button type="button" class="lab-btn" onclick="Scalper.showExample()">Ver un ejemplo</button>
                    <button type="button" class="lab-btn" onclick="Scalper.backToLive()">Volver al vivo</button>
                    <button type="button" class="dash-close" onclick="Scalper.close()">✕</button>
                </div>
            </header>
            <div class="scalp-grid">
                <section>
                    <h3>Monedas</h3>
                    <div id="scalpWatch"></div>
                    <div class="scalp-add">
                        <input id="scalpAdd" class="setting-input" placeholder="Agregar, ej. AVAX" maxlength="15">
                        <button type="button" class="lab-btn" onclick="Scalper._addSymbol()">Sumar</button>
                    </div>
                </section>
                <section>
                    <h3 id="scalpTitle">Detalle</h3>
                    <div id="scalpDetail"></div>
                    <h3>Órdenes esperando</h3>
                    <div id="scalpPending"></div>
                    <h3>Posiciones</h3>
                    <div id="scalpPositions"></div>
                </section>
                <section>
                    <h3>Cuenta chica</h3>
                    <label>Capital
                        <select id="scalpCapital" class="setting-input" onchange="Scalper._readCfg()">
                            <option value="50" ${this._initial === 50 ? 'selected' : ''}>50 USDT</option>
                            <option value="100" ${this._initial === 100 ? 'selected' : ''}>100 USDT</option>
                        </select>
                    </label>
                    <label>Margen por operación
                        <select id="scalpMargin" class="setting-input" onchange="Scalper._readCfg()">
                            ${[5, 10, 20].map(v => `<option value="${v}" ${Math.round(cfg.marginFrac * 100) === v ? 'selected' : ''}>${v}%</option>`).join('')}
                        </select>
                    </label>
                    <label>Apalancamiento
                        <select id="scalpLev" class="setting-input" onchange="Scalper._readCfg()">
                            ${[20, 30, 50].map(v => `<option value="${v}" ${cfg.leverage === v ? 'selected' : ''}>${v}x</option>`).join('')}
                        </select>
                    </label>
                    <p class="lab-lev-note" id="scalpLiq">A ${cfg.leverage}x, un movimiento en contra de cerca de ${liq}% liquida solo el margen de esa operación. El tope queda en ${stopShown.replace('.', ',')}%, adentro de esa distancia.</p>
                    <label>Objetivo %
                        <input id="scalpTp" class="setting-input" type="number" min="0.3" max="1" step="0.1" value="${(cfg.tpPct * 100).toFixed(1)}" onchange="Scalper._readCfg()">
                    </label>
                    <label>Tope %
                        <input id="scalpStop" class="setting-input" type="number" min="0.25" max="0.8" step="0.05" value="${(cfg.stopPct * 100).toFixed(2)}" onchange="Scalper._readCfg()">
                    </label>
                    <label>Minutos máximo
                        <input id="scalpTime" class="setting-input" type="number" min="1" max="5" step="1" value="${Math.round(cfg.timeStopMs / 60000)}" onchange="Scalper._readCfg()">
                    </label>
                    <label>Espera entre operaciones (seg)
                        <input id="scalpCool" class="setting-input" type="number" min="60" max="300" step="30" value="${Math.round(cfg.cooldownMs / 1000)}" onchange="Scalper._readCfg()">
                    </label>
                    <label>La orden caduca (seg)
                        <input id="scalpExpire" class="setting-input" type="number" min="15" max="30" step="5" value="${Math.round(cfg.expireMs / 1000)}" onchange="Scalper._readCfg()">
                    </label>
                    <label class="scalp-check"><input id="scalpWatch" type="checkbox" ${cfg.watchOnly ? 'checked' : ''} onchange="Scalper._readCfg()"> Solo mirar, sin entrar</label>
                    <h3>Cierres</h3>
                    <p id="scalpStats"></p>
                    <div id="scalpLog"></div>
                </section>
            </div>
            <p class="plain-note">La orden límite solo se llena si una operación real imprime ese precio. Si no pasa en el tiempo, se cancela. Esto no viene de una prueba histórica ganadora.</p>
        `;
        this._paint();
    },

    _paint() {
        const status = document.getElementById('scalpStatus');
        if (!status) return;
        const labels = {
            conectado: 'Conectado a Binance',
            'solo-libro': 'Libro conectado, faltan las operaciones',
            'solo-operaciones': 'Operaciones conectadas, falta el libro',
            conectando: 'Conectando',
            reconectando: 'Reconectando',
            'sin-conexion': 'Sin conexión a Binance',
            ejemplo: 'Ejemplo grabado. No es el mercado',
            apagado: 'Apagado',
        };
        status.textContent = labels[this._status] || this._status;
        const watch = document.getElementById('scalpWatch');
        if (watch) {
            watch.innerHTML = this._symbols.map(symbol => {
                const book = this._books[symbol];
                const tape = this._tape[symbol] || [];
                const now = Date.now();
                const delta = ScalpEngine.flowDelta(tape, now, 15000);
                const pressure = !book ? 'sin libro' : (book.imbalance < -0.05 ? 'vendedora' : book.imbalance > 0.05 ? 'compradora' : 'pareja');
                const note = this._notes[symbol] || (book ? 'Mirando' : 'Esperando datos');
                return `<button type="button" class="scalp-row ${symbol === this._selected ? 'on' : ''}" onclick="Scalper._select('${symbol}')">
                    <strong>${symbol.replace('USDT', '')}</strong>
                    <span>Libro ${pressure}${book ? ` ${Math.round(book.imbalance * 100)}%` : ''}</span>
                    <span>Flujo 15s ${delta < 0 ? 'ventas' : delta > 0 ? 'compras' : 'parejo'}</span>
                    <span>Spread ${book ? book.spreadBps.toFixed(1).replace('.', ',') : '—'} pb</span>
                    <em>${note}</em>
                </button>`;
            }).join('');
        }
        const title = document.getElementById('scalpTitle');
        if (title) title.textContent = this._selected.replace('USDT', '');
        const detail = document.getElementById('scalpDetail');
        const book = this._books[this._selected];
        const mark = this._marks[this._selected];
        if (detail) {
            const tape = this._tape[this._selected] || [];
            const now = Date.now();
            detail.innerHTML = `
                <p>Precio de marca: ${mark ? this._fmtPx(mark.price) : '—'}</p>
                <p>Funding: ${mark && Number.isFinite(mark.funding) ? (mark.funding * 100).toFixed(4).replace('.', ',') + '%' : '—'}</p>
                <p>Punta compradora ${book ? this._fmtPx(book.bid) : '—'} · punta vendedora ${book ? this._fmtPx(book.ask) : '—'}</p>
                <p>Presión del libro: ${book ? (book.imbalance < 0 ? 'más venta' : 'más compra') + ' ' + Math.round(book.imbalance * 100) + '%' : 'sin dato'}</p>
                <p>Flujo 5s ${this._flow(ScalpEngine.flowDelta(tape, now, 5000))} · 15s ${this._flow(ScalpEngine.flowDelta(tape, now, 15000))} · 60s ${this._flow(ScalpEngine.flowDelta(tape, now, 60000))}</p>
                <p>${this._notes[this._selected] || 'Sin una razón todavía.'}</p>
            `;
        }
        const pending = document.getElementById('scalpPending');
        if (pending) {
            pending.innerHTML = this._pending.length
                ? this._pending.map(order => `<p>${order.symbol.replace('USDT', '')} límite ${this._fmtPx(order.limit)} · margen ${order.margin.toFixed(2)} · ${order.leverage}x</p>`).join('')
                : '<p>Ninguna orden esperando.</p>';
        }
        const positions = document.getElementById('scalpPositions');
        if (positions) {
            positions.innerHTML = this._positions.length
                ? this._positions.map(pos => {
                    const live = (this._tape[pos.symbol] || []).slice(-1)[0];
                    const px = live ? live.price : pos.entry;
                    const pnl = ScalpEngine.shortPnl(pos.entry, px, pos.margin, pos.leverage, 0, 0, 0);
                    const dist = pos.liq ? (pos.liq - px) / px * 100 : null;
                    return `<p>${pos.symbol.replace('USDT', '')} corto ${this._fmtPx(pos.entry)} · ahora ${this._money(pnl)} · a la liquidación ${dist == null ? '—' : dist.toFixed(2).replace('.', ',') + '%'}</p>`;
                }).join('')
                : '<p>Ninguna posición.</p>';
        }
        const stats = this._stats();
        const statsEl = document.getElementById('scalpStats');
        if (statsEl) {
            statsEl.textContent = `Capital ${this._equity.toFixed(2).replace('.', ',')} USDT · ${stats.n} cierres · aciertos ${stats.win == null ? '—' : stats.win + '%'} · factor ${stats.pf.toFixed(2)} · neto ${this._money(stats.net)}`;
        }
        const log = document.getElementById('scalpLog');
        if (log) {
            log.innerHTML = this._closed.slice(0, 12).map(row =>
                `<p>${row.symbol.replace('USDT', '')} ${this._reasonLabel(row.reason)} · ${row.durationSec}s · ${this._fmtPx(row.entry)} → ${this._fmtPx(row.exit)} · ${this._money(row.pnl)}</p>`
            ).join('') || '<p>Todavía no cerró ninguna.</p>';
        }
        const liq = document.getElementById('scalpLiq');
        if (liq) {
            const pct = (ScalpEngine.liqDistance(this._cfg.leverage) * 100).toFixed(1).replace('.', ',');
            const stop = (ScalpEngine.clampStop(this._cfg.stopPct, this._cfg.leverage) * 100).toFixed(2).replace('.', ',');
            liq.textContent = `A ${this._cfg.leverage}x, un movimiento en contra de cerca de ${pct}% liquida solo el margen de esa operación. El tope queda en ${stop}%, adentro de esa distancia.`;
        }
    },
};
