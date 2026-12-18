/* Paper backtest of the short signal. No live orders. */

const BacktestPanel = {

    _last: null,

    init() {
        const btn = document.getElementById('btnBacktest');
        if (btn) btn.addEventListener('click', () => this.run());
        this._renderIdle();
    },

    _renderIdle() {
        const el = document.getElementById('backtestResult');
        if (!el || this._last) return;
        el.innerHTML = '<p class="bt-empty">Todavía no corrimos el backtest de este par. Usa velas cerradas, costos y el mismo motor de la señal.</p>';
    },

    async run() {
        const el = document.getElementById('backtestResult');
        const btn = document.getElementById('btnBacktest');
        if (btn) btn.disabled = true;
        if (el) el.innerHTML = '<p class="bt-empty">Leyendo velas cerradas y armando el recorrido. Puede tardar un poco.</p>';
        try {
            const symbol = State.symbol || 'BTC';
            const interval = State.timeframe || '15m';
            const resp = await fetch(`/api/backtest?symbol=${encodeURIComponent(symbol)}&interval=${encodeURIComponent(interval)}&limit=360`);
            const data = await resp.json();
            if (!resp.ok || data.error) throw new Error(data.error || 'backtest');
            const report = this._report(data);
            this._last = report;
            this._paint(report);
        } catch (e) {
            if (el) el.innerHTML = `<p class="bt-empty">No pude correr el backtest: ${e.message}</p>`;
        } finally {
            if (btn) btn.disabled = false;
        }
    },

    _report(data) {
        const bars = data.bars || [];
        const cutoff = Math.floor(bars.length * 0.4);
        const plain = this._simulate(bars, cutoff, 'signal', false);
        const learned = this._simulate(bars, cutoff, 'signal', true);
        const rsi = this._simulate(bars, cutoff, 'rsi', false);
        const ema = this._simulate(bars, cutoff, 'ema', false);
        const edge = this._edge(plain, rsi, ema);
        return { symbol: data.symbol, interval: data.interval, assumptions: data.assumptions, plain, learned, rsi, ema, edge, bars: bars.length };
    },

    _simulate(bars, cutoff, mode, useLearning) {
        const seen = [];
        const knowledge = [];
        const scored = [];
        let i = 0;
        while (i < bars.length - 1) {
            const bar = bars[i];
            let take = false;
            if (mode === 'signal') take = bar.decision === 'ENTER';
            if (mode === 'rsi') take = (bar.rsi || 0) >= 70;
            if (mode === 'ema') take = !!bar.ema_down;
            if (take && useLearning && typeof LearningEngine !== 'undefined') {
                const verdict = LearningEngine.evaluate(
                    { id: 'backtest', name: 'backtest', symbol: 'BTC', trades: seen, knowledge },
                    { direction: 'SHORT', confidence: bar.confidence || 0 }
                );
                if (verdict && verdict.allowed === false) {
                    i += 1;
                    continue;
                }
            }
            if (!take) {
                i += 1;
                continue;
            }
            const trade = this._fillShort(bars, i);
            if (!trade) break;
            seen.push(trade);
            knowledge.push({
                type: trade.pnl > 0 ? 'success' : 'failure',
                confidence: trade.confidence,
                direction: 'SHORT',
                pnl: trade.pnl,
                timestamp: trade.closedAt,
                closedAt: trade.closedAt,
            });
            if (i >= cutoff) scored.push(trade);
            i = trade.exitIndex + 1;
        }
        const metrics = this._metrics(scored);
        metrics.sample = seen.length;
        return metrics;
    },

    _fillShort(bars, signalIndex) {
        const signal = bars[signalIndex];
        const entryBar = bars[signalIndex + 1];
        if (!entryBar || !signal.tp || !signal.sl) return null;
        const slip = 0.0002;
        const fee = 0.0005;
        const entry = entryBar.o * (1 - slip);
        const maxHold = 16;
        let exitPrice = null;
        let exitIndex = Math.min(bars.length - 1, signalIndex + maxHold);
        for (let j = signalIndex + 1; j <= exitIndex; j++) {
            const bar = bars[j];
            const hitSl = bar.h >= signal.sl;
            const hitTp = bar.l <= signal.tp;
            if (hitSl) {
                exitPrice = signal.sl * (1 + slip);
                exitIndex = j;
                break;
            }
            if (hitTp) {
                exitPrice = signal.tp * (1 - slip);
                exitIndex = j;
                break;
            }
            if (j === exitIndex) exitPrice = bar.c * (1 + slip);
        }
        if (!exitPrice) return null;
        const pnl = (entry - exitPrice) / entry - fee * 2;
        return {
            pnl,
            confidence: signal.confidence || 0,
            closedAt: new Date(bars[exitIndex].t).toISOString(),
            exitIndex,
        };
    },

    _metrics(trades) {
        if (!trades.length) {
            return { trades: 0, winRate: 0, expectancy: 0, profitFactor: 0, maxDrawdown: 0 };
        }
        let grossProfit = 0;
        let grossLoss = 0;
        let wins = 0;
        let equity = 0;
        let peak = 0;
        let maxDd = 0;
        for (const trade of trades) {
            if (trade.pnl > 0) {
                wins += 1;
                grossProfit += trade.pnl;
            } else {
                grossLoss += Math.abs(trade.pnl);
            }
            equity += trade.pnl;
            peak = Math.max(peak, equity);
            maxDd = Math.max(maxDd, peak - equity);
        }
        return {
            trades: trades.length,
            winRate: wins / trades.length,
            expectancy: equity / trades.length,
            profitFactor: grossLoss > 0 ? grossProfit / grossLoss : (grossProfit > 0 ? 99 : 0),
            maxDrawdown: maxDd,
        };
    },

    _edge(signal, rsi, ema) {
        const beats = signal.expectancy > rsi.expectancy && signal.expectancy > ema.expectancy;
        const ddCap = Math.max(rsi.maxDrawdown, ema.maxDrawdown, 0.0001) * 1.5;
        if (signal.trades >= 30 && signal.profitFactor > 1.15 && signal.expectancy > 0 && beats && signal.maxDrawdown <= ddCap) {
            return 'present';
        }
        if (signal.expectancy > 0 && signal.profitFactor > 1) return 'weak';
        return 'none';
    },

    _fmt(m) {
        if (!m || !m.trades) return 'sin operaciones';
        const pct = (n) => `${(n * 100).toFixed(2)}%`;
        const n = `${m.trades} ${m.trades === 1 ? 'operación' : 'operaciones'}`;
        const low = m.trades < 5 ? ' · muestra chica' : '';
        return `${n} · aciertos ${(m.winRate * 100).toFixed(0)}% · expectativa ${pct(m.expectancy)} · factor ${m.profitFactor.toFixed(2)} · caída ${pct(m.maxDrawdown)}${low}`;
    },

    _paint(report) {
        const el = document.getElementById('backtestResult');
        if (!el) return;
        const copy = {
            none: 'Con estas reglas fijas, el short no muestra un edge claro contra las dos bases. No lo usaría como si ya estuviera probado.',
            weak: 'La expectativa del short es positiva, pero no le gana con claridad a las dos bases o la muestra es chica.',
            present: 'En este tramo el short le gana a las dos bases, con costos. Sigue siendo una muestra corta, no una garantía.',
        }[report.edge];
        const learningNote = (report.learned.sample || 0) < 20
            ? `<p class="bt-note">El aprendizaje no actuó: hacen falta 20 operaciones y hubo ${report.learned.sample || 0}.</p>`
            : '';
        el.innerHTML = `
            <p class="bt-verdict bt-${report.edge}">${copy}</p>
            <ul class="bt-list">
                <li><b>Corto del motor</b> ${this._fmt(report.plain)}</li>
                <li><b>Con aprendizaje</b> ${this._fmt(report.learned)}</li>
                <li><b>Base RSI mayor a 70</b> ${this._fmt(report.rsi)}</li>
                <li><b>Base de media bajista</b> ${this._fmt(report.ema)}</li>
            </ul>
            ${learningNote}
            <p class="bt-note">${report.bars} velas ${report.interval} de ${report.symbol}. Comisión 0,05% por lado, deslizamiento 0,02% por lado. El 40% inicial solo entrena. Si el objetivo y el tope caen en la misma vela, cuenta el tope.</p>
        `;
    },
};
