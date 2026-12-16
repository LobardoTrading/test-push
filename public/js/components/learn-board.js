/* Plain Spanish view of the paper bots and what they learned. */

const LearnBoard = {
    _open: false,
    _selected: null,
    _server: [],
    _training: null,

    render() {
        const container = document.getElementById('dashboardContent');
        const overlay = document.getElementById('dashboardOverlay');
        this._open = !!(overlay && overlay.classList.contains('active'));
        if (!container || !this._open) return;
        const local = typeof Lab !== 'undefined' ? Lab._getBots().filter(b => b.status !== 'archived') : [];
        const bots = local.concat(this._server || []);
        if (!this._selected && bots[0]) this._selected = bots[0].id;
        const selected = bots.find(b => b.id === this._selected) || bots[0];
        container.innerHTML = `
            <section class="plain-board">
                <h3>Bots</h3>
                <p class="plain-note">El servidor revisa los bots marcados cada vela de 15 minutos, aunque cierres esta pestaña. El horario automático de Vercel se enciende recién cuando esto está en producción.</p>
                ${bots.length ? bots.map(bot => this._row(bot)).join('') : '<p class="plain-empty">Todavía no hay bots. Creá uno en Lab.</p>'}
                ${selected ? this._log(selected) : ''}
                ${this._learn(selected)}
            </section>
        `;
        if (!this._serverLoaded) this._loadServer();
        if (!this._trainingLoaded) this._loadTraining();
    },

    _row(bot) {
        const state = bot.server ? (bot.activity ? 'En el servidor' : 'En el servidor') : (typeof Lab !== 'undefined' ? Lab.describeState(bot) : bot.status);
        const trades = bot.stats?.trades || (bot.trades || []).length || 0;
        const wins = bot.stats?.wins || 0;
        const hit = trades ? Math.round(wins / trades * 100) : null;
        const pnl = bot.stats?.totalPnl || 0;
        const start = bot.initialWallet || bot.initialBalance || 100;
        const pct = start ? ((bot.currentBalance || start) - start) / start * 100 : 0;
        const mode = (CONFIG.MODES[bot.mode] && CONFIG.MODES[bot.mode].name) || bot.mode || 'Intradía';
        return `
            <article class="plain-bot ${bot.id === this._selected ? 'on' : ''}" onclick="LearnBoard.select('${bot.id}')">
                <header>
                    <strong>${bot.name}</strong>
                    <span>${state}${bot.server ? ' · servidor' : ''}</span>
                </header>
                <p>${bot.activity || bot.lastNote || 'Todavía no revisó.'}</p>
                <dl>
                    <div><dt>Operaciones</dt><dd>${trades}</dd></div>
                    <div><dt>Aciertos</dt><dd>${hit == null ? '—' : hit + '%'}</dd></div>
                    <div><dt>Resultado</dt><dd>${pnl >= 0 ? '+' : ''}${pnl.toFixed(2)} USDT</dd></div>
                    <div><dt>Capital</dt><dd>${pct >= 0 ? '+' : ''}${pct.toFixed(1)}%</dd></div>
                </dl>
                <p class="plain-set">Par ${bot.symbol} · ${mode} · tope ${bot.maxLeverage || 10}x · confianza mínima ${this._minConf(bot)}%</p>
                ${bot.server ? '' : `<div class="plain-actions">
                    ${bot.status === 'running'
                        ? `<button type="button" onclick="event.stopPropagation(); Lab.stopBot('${bot.id}')">Pausa</button>`
                        : `<button type="button" onclick="event.stopPropagation(); Lab.startBot('${bot.id}')">Iniciar</button>`}
                    <button type="button" onclick="event.stopPropagation(); Lab.resetBot('${bot.id}')">Reiniciar</button>
                    <label>Tope <select onclick="event.stopPropagation()" onchange="Lab.setMaxLeverage('${bot.id}', this.value)">
                        ${[5, 10, 15, 20].map(v => `<option value="${v}" ${(bot.maxLeverage || 10) == v ? 'selected' : ''}>${v}x</option>`).join('')}
                    </select></label>
                </div>`}
            </article>
        `;
    },

    _minConf(bot) {
        if (bot.learned && bot.learned.optimalConfidence) return bot.learned.optimalConfidence;
        const temp = (typeof Lab !== 'undefined' && Lab.TEMPERATURES[bot.temperature]) || { minConfidence: 65 };
        return temp.minConfidence;
    },

    _log(bot) {
        const rows = bot.decisions || [];
        const body = rows.length
            ? rows.slice(0, 12).map(row => `<li><time>${this._time(row.at)}</time> ${row.sentence}</li>`).join('')
            : '<li>Todavía no hay una revisión con explicación.</li>';
        return `<section class="plain-log"><h3>Bitácora de ${bot.name}</h3><ul>${body}</ul></section>`;
    },

    _learn(bot) {
        const n = (bot && (bot.stats?.trades || (bot.trades || []).length)) || 0;
        const local = bot && n < 20
            ? `<p>Este bot todavía no aprende. Hacen falta 20 operaciones cerradas y tiene ${n}.</p>`
            : '';
        const lessons = (bot && bot.lessons) || [];
        const lessonHtml = lessons.slice(0, 4).map(item => `<li>${item.text} <time>${this._time(item.at)}</time></li>`).join('');
        const agents = (this._training && this._training.agents) || [];
        const table = agents.length ? `
            <table class="agent-table">
                <thead><tr><th>Agente</th><th>Acierto al decir corto</th><th>Casos</th><th>Peso</th><th>Prueba</th></tr></thead>
                <tbody>
                    ${agents.map(a => `<tr>
                        <td>${a.name}</td>
                        <td>${a.trainHit == null ? '—' : Math.round(a.trainHit * 100) + '%'}</td>
                        <td>${a.cases || 0}</td>
                        <td>${a.oldWeight == null ? '—' : a.oldWeight} → ${a.newWeight == null ? 'sin peso' : a.newWeight}</td>
                        <td>${a.testHit == null ? '—' : Math.round(a.testHit * 100) + '%'} · ${a.testCases || 0}</td>
                    </tr>`).join('')}
                </tbody>
            </table>
            <ul class="agent-notes">${agents.map(a => `<li>${a.sentence}</li>`).join('')}</ul>
        ` : '<p>El entrenamiento histórico todavía no está en esta pantalla.</p>';
        const total = (this._training && this._training.total) || {};
        const line = (name, block) => block && block.trades
            ? `<li>${name}: ${block.trades} operaciones, aciertos ${Math.round(block.winRate * 100)}%, expectativa ${(block.expectancy * 100).toFixed(3)}% por operación.</li>`
            : '';
        const totals = total.learned ? `<ul>
            ${line('Sin aprendizaje', total.plain)}
            ${line('Con aprendizaje', total.learned)}
            ${line('Base RSI', total.rsi)}
            ${line('Base de media bajista', total.ema)}
        </ul><p class="plain-note">En el tramo nuevo la expectativa sigue negativa. No hay un edge para operar de verdad.</p>` : '';
        const losers = (this._training && this._training.losers) || [];
        const loserHtml = losers.length
            ? `<p>Pares que perdieron en la prueba: ${losers.map(l => `${l.symbol} ${l.interval} (${(l.expectancy * 100).toFixed(2)}% en ${l.trades})`).join(', ')}.</p>`
            : '';
        return `<section class="plain-learn"><h3>Qué aprendió</h3>${local}<ul>${lessonHtml}</ul>${totals}${table}${loserHtml}<p class="plain-note">${(this._training && this._training.rule) || ''}</p><p class="plain-note">${(this._training && this._training.coverageNote) || ''}</p></section>`;
    },

    _time(iso) {
        if (!iso) return '';
        const d = new Date(iso);
        if (Number.isNaN(d.getTime())) return '';
        return d.toLocaleString('es-AR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'America/Argentina/Buenos_Aires' });
    },

    select(id) {
        this._selected = id;
        this.render();
    },

    async _loadServer() {
        this._serverLoaded = true;
        try {
            const res = await fetch('/api/learning?client_id=server-paper');
            const body = await res.json();
            this._server = (body.agents || []).map(bot => ({ ...bot, server: true }));
            if (this._open) this.render();
        } catch (e) {
            this._server = [];
        }
    },

    async _loadTraining() {
        this._trainingLoaded = true;
        try {
            const res = await fetch('/data/agent-training.json');
            if (!res.ok) return;
            this._training = await res.json();
            if (this._open) this.render();
        } catch (e) {
            this._training = null;
        }
    },
};
