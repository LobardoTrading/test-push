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
                ${this._fast()}
                ${this._sniper()}
                ${this._regime()}
                ${this._smallAccount()}
            </section>
        `;
        if (!this._serverLoaded) this._loadServer();
        if (!this._trainingLoaded) this._loadTraining();
        if (!this._fastLoaded) this._loadFast();
        if (!this._sniperLoaded) this._loadSniper();
        if (!this._regimeLoaded) this._loadRegime();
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
                        ${[10, 20, 30, 50].map(v => `<option value="${v}" ${(bot.maxLeverage || 10) == v ? 'selected' : ''}>${v}x</option>`).join('')}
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

    _fmtPct(n) {
        if (n == null || Number.isNaN(n)) return '—';
        return `${(n * 100).toFixed(2).replace('.', ',')}%`;
    },

    _cell(block) {
        if (!block || block.skipped) return block && block.skipped ? block.skipped : '—';
        if (!block.trades) return 'sin operaciones';
        const a100 = block.account100 || {};
        return `${block.trades} op · margen ${this._fmtPct(block.expectancyMargin)} · factor ${Number(block.profitFactor).toFixed(2)} · aciertos ${Math.round(block.winRate * 100)}% · liquidaciones ${block.liquidations} · cuenta de 100: ${this._fmtPct(a100.netReturn)}`;
    },

    _mini(block) {
        if (!block || block.skipped) return block && block.skipped ? 'tope después de la liquidación' : '—';
        if (!block.trades) return 'sin operaciones';
        const ruin = block.account100 && block.account100.ruined ? ' · cuenta fundida' : '';
        return `${block.trades} op · ${this._fmtPct(block.expectancyMargin)} · factor ${Number(block.profitFactor).toFixed(2)}${ruin}`;
    },

    _fast() {
        const run = this._fastRun;
        if (!run) {
            return '<section class="plain-learn" id="fastShort"><h3>Cortos rápidos, cuenta chica</h3><p>Todavía no está el resultado de esa prueba.</p></section>';
        }
        const rows = (run.families || []).map(fam => {
            if (fam.skipped) {
                return `<tr><td>${fam.name}</td><td>${fam.interval || ''}</td><td colspan="5">${fam.skipped}</td></tr>`;
            }
            const line = (fee) => {
                const side = fam.test && fam.test[fee];
                if (!side) return '';
                return `<tr>
                    <td>${fam.name}</td>
                    <td>${fam.interval} · ${fee === 'taker' ? 'tomador' : 'límite'}</td>
                    <td>${this._mini(side['10'])}</td>
                    <td>${this._mini(side['20'])}</td>
                    <td>${this._mini(side['30'])}</td>
                    <td>${this._mini(side['50'])}</td>
                </tr>`;
            };
            return line('taker') + line('maker');
        }).join('');
        const five = (run.coverage || []).filter(row => row.interval === '5m');
        const one = (run.coverage || []).filter(row => row.interval === '1m');
        const span = (rows) => {
            if (!rows.length) return 'sin datos';
            const from = rows.map(r => r.from).filter(Boolean).sort()[0];
            const to = rows.map(r => r.to).filter(Boolean).sort().slice(-1)[0];
            const miss = rows.reduce((s, r) => s + (r.missingPct || 0), 0) / rows.length;
            const oi = rows.filter(r => r.oiCoveredPct != null);
            const oiAvg = oi.length ? oi.reduce((s, r) => s + r.oiCoveredPct, 0) / oi.length : null;
            return `${rows.length} pares, ${from || '—'} a ${to || '—'}, velas faltantes ${miss.toFixed(2).replace('.', ',')}%${oiAvg == null ? '' : `, interés abierto en ${oiAvg.toFixed(0)}% de las velas`}`;
        };
        const verdict = run.verdict || '';
        const closest = verdict.includes('Lo más cercano')
            ? ('Lo más cercano' + verdict.split('Lo más cercano')[1].split('Ninguna idea')[0]).trim()
            : '';
        return `<section class="plain-learn" id="fastShort">
            <h3>Cortos rápidos, cuenta chica</h3>
            <p>${run.installed ? 'Hay una idea que pasa la regla. Sigue en simulado.' : 'Ninguna idea se instaló. En la parte que no se tocó, ninguna gana en 20x, 30x y 50x después de comisiones.'}</p>
            ${closest ? `<p>${closest}</p>` : ''}
            <p class="plain-note">${run.rule || ''}</p>
            <table class="agent-table">
                <thead><tr><th>Idea</th><th>Costo</th><th>10x</th><th>20x</th><th>30x</th><th>50x</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
            <p class="plain-note">5 minutos: ${span(five)}. 1 minuto: ${span(one)}. Cada celda es la parte no tocada: operaciones, expectativa sobre el margen y factor de ganancia.</p>
            <p class="plain-note">${verdict}</p>
        </section>`;
    },

    _sniperRows(run) {
        const splits = [['train', 'Entrenamiento'], ['validation', 'Validación'], ['test', 'Prueba sin tocar']];
        return (run.families || []).map(fam => {
            if (fam.skipped) {
                return `<tr><td>${fam.name}</td><td>${fam.interval || ''}</td><td colspan="5">${fam.skipped}</td></tr>`;
            }
            const line = (split, title, fee) => {
                const side = fam[split] && fam[split][fee];
                if (!side) return '';
                const ref = side['20'] || {};
                const fill = ref.fillRate == null ? '—' : `${Math.round(ref.fillRate * 100)}%`;
                const cost = fee === 'limit' ? 'límite' : 'tomador';
                return `<tr>
                    <td>${fam.name}</td>
                    <td>${fam.interval} · ${title} · ${cost}<br><span class="plain-note">llenado ${fill}</span></td>
                    <td>${this._mini(side['10'])}</td>
                    <td>${this._mini(side['20'])}</td>
                    <td>${this._mini(side['30'])}</td>
                    <td>${this._mini(side['50'])}</td>
                </tr>`;
            };
            return splits.map(([split, title]) => line(split, title, 'limit')).join('')
                + line('test', 'Prueba sin tocar', 'taker');
        }).join('');
    },

    _sniper() {
        const run = this._sniperRun;
        if (!run) {
            return '<section class="plain-learn" id="sniperWide"><h3>Puntería en subas extremas</h3><p>Todavía no está el resultado de esa prueba.</p></section>';
        }
        const u = run.universe || {};
        const adopted = run.adopted || [];
        const headline = run.installed && adopted.length
            ? `Se puede usar en simulado: ${adopted.map(row => `${row.name} ${row.interval} a ${row.leverage}x`).join(', ')}. No se manda dinero real.`
            : 'Ninguna idea se instaló. Tiene que ganar en el entrenamiento, en la validación y en la prueba, y ninguna lo hizo.';
        const verdict = run.verdict || '';
        const closest = verdict.includes('Lo más cercano')
            ? ('Lo más cercano' + verdict.split('Lo más cercano')[1].split('Ningún')[0]).trim()
            : '';
        const miss = u.missingPct == null ? '—' : Number(u.missingPct).toFixed(2).replace('.', ',');
        return `<section class="plain-learn" id="sniperWide">
            <h3>Puntería en subas extremas</h3>
            <p>${u.pairs || 0} monedas líquidas, de ${u.from || '—'} a ${u.to || '—'}. ${(u.bars || 0).toLocaleString('es-AR')} velas de 5 minutos, faltan ${miss}%. El funding cubre ${u.fundingCoveredPct == null ? '—' : Math.round(u.fundingCoveredPct)}% de las velas. La orden límite solo cuenta si el precio la atraviesa.</p>
            <p>${headline}</p>
            ${closest ? `<p>${closest}</p>` : ''}
            <p class="plain-note">${run.rule || ''}</p>
            <table class="agent-table">
                <thead><tr><th>Idea</th><th>Tramo</th><th>10x</th><th>20x</th><th>30x</th><th>50x</th></tr></thead>
                <tbody>${this._sniperRows(run)}</tbody>
            </table>
            <p class="plain-note">Cada celda es la expectativa sobre el margen y el factor de ganancia. La cuenta de 100 se marca fundida cuando el margen aislado no alcanza para seguir. Como máximo hay 4 cortos abiertos a la vez.</p>
            <p class="plain-note">${verdict}</p>
        </section>`;
    },

    _sizeCell(block, size) {
        if (!block || block.skipped) return '—';
        if (!block.trades) return 'sin operaciones';
        const box = block.bySize && block.bySize[String(size)] && block.bySize[String(size)].account100;
        if (!box) return `${block.trades} op · ${this._fmtPct(block.expectancyMargin)}`;
        const ruin = box.ruined ? ' · fundida' : '';
        return `${block.trades} op · ${this._fmtPct(block.expectancyMargin)} · factor ${Number(block.profitFactor).toFixed(2)} · cuenta ${this._fmtPct(box.netReturn)} · baja ${Math.round(box.maxDrawdown * 100)}%${ruin}`;
    },

    _monthLine(row) {
        const names = { '06': 'jun', '07': 'jul', '08': 'ago', '09': 'sep', '10': 'oct', '11': 'nov' };
        return (row.months || []).map(item => {
            const tag = names[item.month.slice(5)] || item.month;
            if (!item.trades) return `${tag} sin operaciones`;
            return `${tag} ${this._fmtPct(item.expectancyMargin)} (${item.trades})`;
        }).join(' · ');
    },

    _regime() {
        const run = this._regimeRun;
        if (!run) {
            return '<section class="plain-learn" id="regimeSniper"><h3>Filtro de mercado en la mecha</h3><p>Todavía no está el resultado de esa prueba.</p></section>';
        }
        const diag = (run.diagnosis && run.diagnosis.sentence) || '';
        const roles = { base: 'sin filtro', btc: 'filtro de BTC', breadth: 'filtro del mercado', exhaust: 'vela más estricta', elegido: 'filtro elegido' };
        const rows = (run.variants || []).map(row => {
            const line = (split, title) => {
                const side = row.splits && row.splits[split] && row.splits[split].limit;
                if (!side) return '';
                return `<tr>
                    <td>${row.name}<br><span class="plain-note">${roles[row.role] || row.role}. ${row.filter}</span></td>
                    <td>${title}</td>
                    <td>${this._sizeCell(side['10'], 5)}</td>
                    <td>${this._sizeCell(side['10'], 10)}</td>
                    <td>${this._sizeCell(side['20'], 5)}</td>
                    <td>${this._sizeCell(side['20'], 10)}</td>
                    <td>${this._sizeCell(side['20'], 20)}</td>
                </tr>`;
            };
            return line('train', 'Entrenamiento') + line('validation', 'Validación') + line('test', 'Prueba sin tocar');
        }).join('');
        const months = (run.variants || []).filter(row => row.role === 'base' || row.role === 'elegido').map(row =>
            `<li><b>${row.name}</b>, ${roles[row.role] || row.role}: ${this._monthLine(row)}. Meses a favor: ${row.positiveMonths} de 6.</li>`
        ).join('');
        const headline = run.installed
            ? 'Hay una variante que pasa las tres partes. Sigue en simulado.'
            : 'Ninguna variante se instaló. Tiene que ganar en el entrenamiento, en la validación y en la prueba, y ninguna lo hizo.';
        return `<section class="plain-learn" id="regimeSniper">
            <h3>Filtro de mercado en la mecha</h3>
            <p>${diag}</p>
            <p>${headline}</p>
            <p class="plain-note">${run.rule || ''}</p>
            <table class="agent-table">
                <thead><tr><th>Idea</th><th>Tramo</th><th>10x · 5%</th><th>10x · 10%</th><th>20x · 5%</th><th>20x · 10%</th><th>20x · 20%</th></tr></thead>
                <tbody>${rows}</tbody>
            </table>
            <ul>${months}</ul>
            <p class="plain-note">Cada celda es la orden límite: operaciones, expectativa sobre el margen, factor, resultado de la cuenta de 100 y baja máxima. El 20% es el tamaño anterior, para comparar.</p>
        </section>`;
    },

    async _loadRegime() {
        this._regimeLoaded = true;
        try {
            const res = await fetch('/data/train-regime-sniper-20261217.json');
            if (!res.ok) return;
            this._regimeRun = await res.json();
            if (this._open) this.render();
        } catch (e) {
            this._regimeRun = null;
        }
    },

    async _loadSniper() {
        this._sniperLoaded = true;
        try {
            const res = await fetch('/data/train-sniper-wide-20261217.json');
            if (!res.ok) return;
            this._sniperRun = await res.json();
            if (this._open) this.render();
        } catch (e) {
            this._sniperRun = null;
        }
    },

    _smallAccount() {
        return `<section class="plain-learn" id="smallAccount">
            <h3>Cuenta chica, margen aislado</h3>
            <p>Pensada para 50 o 100 USDT. Cada operación usa una parte de la cuenta, no toda. Si se liquida, se pierde ese margen y el resto sigue.</p>
            <ul>
                <li>10x: un movimiento en contra de cerca de 9,6% liquida ese margen.</li>
                <li>20x: cerca de 4,6%.</li>
                <li>30x: cerca de 2,9%.</li>
                <li>50x: cerca de 1,6%. Con comisiones de mercado, el costo de ida y vuelta se come cerca del 7% de ese margen.</li>
            </ul>
            <p class="plain-note">Sigue siendo simulado. No se envían órdenes a Binance.</p>
        </section>`;
    },

    async _loadFast() {
        this._fastLoaded = true;
        try {
            const res = await fetch('/data/train-fast-short-20261217.json');
            if (!res.ok) return;
            this._fastRun = await res.json();
            if (this._open) this.render();
        } catch (e) {
            this._fastRun = null;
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
