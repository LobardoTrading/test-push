/* Per-coin futures context. Real values or "sin dato". */

const CoinPanel = {
    _symbol: null,

    init() {
        this.refresh(State.symbol || 'BTC');
        State.subscribe('symbol', (symbol) => this.refresh(symbol));
    },

    async refresh(symbol) {
        const root = document.getElementById('coinPanel');
        if (!root) return;
        this._symbol = symbol;
        root.innerHTML = `<h3>Datos de ${symbol}</h3><p class="plain-note">Leyendo futuros.</p>`;
        try {
            const res = await fetch('/api/coin?symbol=' + encodeURIComponent(symbol));
            const data = await res.json();
            if (this._symbol !== symbol) return;
            if (!res.ok || data.error) {
                root.innerHTML = `<h3>Datos de ${symbol}</h3><p>Sin dato. ${data.error || 'El servidor no respondió.'}</p>`;
                return;
            }
            root.innerHTML = this._html(data);
        } catch (e) {
            root.innerHTML = `<h3>Datos de ${symbol}</h3><p>Sin dato. ${e.message}</p>`;
        }
    },

    _line(label, field, fmt) {
        if (!field || field.missing || field.value == null) {
            return `<div class="coin-row"><span>${label}</span><b>sin dato</b><small>${field && field.reason ? field.reason : 'sin respuesta'}</small></div>`;
        }
        const when = field.time ? new Date(field.time).toLocaleTimeString('es-AR', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23', timeZone: 'America/Argentina/Buenos_Aires' }) : '';
        return `<div class="coin-row"><span>${label}</span><b>${fmt(field.value)}</b><small>${when}${field.source ? ' · ' + field.source : ''}</small></div>`;
    },

    _html(data) {
        const pct = (n) => `${n >= 0 ? '+' : ''}${Number(n).toFixed(2)}%`;
        const num = (n) => Number(n).toLocaleString('es-AR', { maximumFractionDigits: 2 });
        const price = (n) => '$' + Number(n).toLocaleString('es-AR', { maximumFractionDigits: 4 });
        const ohlc = data.ohlc || {};
        const candles = ['15m', '1h', '4h', '1d'].map(tf => {
            const field = ohlc[tf];
            if (!field || field.missing || !field.value) return `<li>${tf}: sin dato. ${field && field.reason ? field.reason : ''}</li>`;
            const c = field.value;
            return `<li>${tf}: O ${price(c.open)} H ${price(c.high)} L ${price(c.low)} C ${price(c.close)}</li>`;
        }).join('');
        const note = (typeof data.shortNote === 'string' && data.shortNote) || '';
        return `
            <h3>Datos de ${data.symbol}</h3>
            <p class="plain-note">La entrada sigue saliendo de la vela cerrada. Esto la explica.</p>
            ${note ? `<p class="coin-note">${note}</p>` : ''}
            ${this._line('Precio', data.price, price)}
            ${this._line('Cambio 24h', data.change24h, pct)}
            ${this._line('Volumen 24h', data.volumeQuote, (n) => num(n) + ' USDT')}
            ${this._line('Funding', data.fundingRate, (n) => (n * 100).toFixed(4) + '%')}
            ${this._line('Próximo funding', data.nextFundingTime, (n) => new Date(n).toLocaleString('es-AR', { hour: '2-digit', minute: '2-digit', day: '2-digit', month: '2-digit', hourCycle: 'h23', timeZone: 'America/Argentina/Buenos_Aires' }))}
            ${this._line('Interés abierto', data.openInterest, num)}
            ${this._line('Cambio del interés', data.openInterestChangePct, pct)}
            ${this._line('Largos/cortos global', data.globalLongShort, (n) => Number(n).toFixed(2))}
            ${this._line('Top traders, cuentas', data.topTraderAccounts, (n) => Number(n).toFixed(2))}
            ${this._line('Top traders, posiciones', data.topTraderPositions, (n) => Number(n).toFixed(2))}
            ${this._line('Libro (demanda − oferta)', data.bookImbalance, (n) => Number(n).toFixed(2))}
            ${this._line('Base mark/índice', data.basisIndexPct, pct)}
            ${this._line('Base mark/último', data.basisLastPct, pct)}
            ${this._line('Correlación con BTC, 1h', data.btcCorrelation1h, (n) => Number(n).toFixed(2))}
            ${this._line('Liquidaciones', data.liquidations, (rows) => Array.isArray(rows) ? rows.length + ' recientes' : 'sin lista')}
            <h4>Velas cerradas</h4>
            <ul class="coin-ohlc">${candles}</ul>
        `;
    },
};
