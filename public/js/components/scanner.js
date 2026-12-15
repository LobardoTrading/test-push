/**
 * Scanner — Volatility & New Pairs Scanner
 * Fetches all Binance Futures pairs and identifies opportunities
 */
const Scanner = {
    _allSymbols: [],
    _volatilityData: [],
    _newPairs: [],
    _lastScan: 0,
    _SCAN_INTERVAL: 60000, // 1 minute
    _initialized: false,

    async init() {
        if (this._initialized) return;
        this._initialized = true;

        console.log('🔍 Scanner: Initializing...');
        this._bindSidebarTabs();

        // Fetch all Binance Futures symbols
        await this._fetchAllSymbols();

        // Initial scan
        await this.refresh();

        // Auto-refresh
        setInterval(() => this.refresh(), this._SCAN_INTERVAL);

        console.log(`🔍 Scanner: Initialized with ${this._allSymbols.length} symbols`);
    },

    async _fetchAllSymbols() {
        try {
            const response = await fetch('/api/symbols');
            const data = await response.json();
            if (!response.ok || data.error) throw new Error(data.error || 'symbols');
            this._allSymbols = (data.symbols || []).map(s => ({
                symbol: s.pair,
                baseAsset: s.symbol,
                onboardDate: s.onboardDate || 0,
                price: s.price,
                change: s.change,
                volume: s.volume
            }));
        } catch (e) {
            console.error('Scanner: Failed to fetch symbols', e);
        }
    },

    async refresh() {
        const now = Date.now();
        if (now - this._lastScan < 10000) return; // Throttle
        this._lastScan = now;

        await Promise.all([
            this._scanVolatility(),
            this._scanNewPairs()
        ]);

        this.render();
    },

    async _scanVolatility() {
        try {
            const response = await fetch('/api/symbols?mode=top_movers');
            const data = await response.json();
            if (!response.ok || data.error) throw new Error(data.error || 'movers');
            const ranked = (data.top_volatile || []).filter(t => t.volume > 1000000);
            this._volError = false;
            this._volTotal = ranked.length;
            this._volatilityData = ranked
                .slice(0, 10)
                .map(t => ({
                    symbol: t.pair,
                    price: t.price,
                    change: t.change,
                    volume: t.volume,
                    high: t.high,
                    low: t.low,
                    volatility: t.volatility
                }));
        } catch (e) {
            this._volError = true;
            console.error('Scanner: Volatility scan failed', e);
        }
    },

    _calcVolatility(ticker) {
        const high = parseFloat(ticker.highPrice);
        const low = parseFloat(ticker.lowPrice);
        const price = parseFloat(ticker.lastPrice);
        const change = Math.abs(parseFloat(ticker.priceChangePercent));

        // Volatility = (High-Low range) + absolute change
        const range = ((high - low) / price) * 100;
        return range + change;
    },

    async _scanNewPairs() {
        const now = Date.now();
        const thirtyDaysAgo = now - (30 * 24 * 60 * 60 * 1000);

        // Find pairs listed in last 30 days
        this._newPairs = this._allSymbols
            .filter(s => s.onboardDate > thirtyDaysAgo)
            .sort((a, b) => b.onboardDate - a.onboardDate)
            .slice(0, 10);

        // Prices already came from /api/symbols. Fill gaps from the price map.
        this._newPairs = this._newPairs.map(p => {
            const base = p.baseAsset;
            const quoted = (State.prices && State.prices[base]) || {};
            return {
                ...p,
                price: p.price || quoted.price || 0,
                change: p.change != null ? p.change : (quoted.change || 0),
                volume: p.volume || quoted.volume || 0
            };
        });
    },

    render() {
        this._renderVolatility();
        this._renderNewPairs();
    },

    _renderVolatility() {
        const container = document.getElementById('scannerVolatility');
        if (!container) return;

        if (this._volatilityData.length === 0) {
            container.innerHTML = `<div class="scanner-empty">${this._volError ? 'No llegaron los pares.' : 'Buscando pares.'}</div>`;
            return;
        }

        const note = this._volTotal > 10
            ? `<div class="scanner-empty">Se muestran 10 de ${this._volTotal}</div>`
            : '';
        container.innerHTML = note + this._volatilityData.slice(0, 10).map(item => `
            <div class="scanner-item" onclick="Scanner.selectSymbol('${item.symbol}')">
                <div>
                    <div class="scanner-item-symbol">${item.symbol.replace('USDT', '')}</div>
                    <div class="scanner-item-vol">Vol: $${this._formatVolume(item.volume)}</div>
                </div>
                <div>
                    <div class="scanner-item-change ${item.change >= 0 ? 'up' : 'down'}">
                        ${item.change >= 0 ? '+' : ''}${item.change.toFixed(2)}%
                    </div>
                    <div class="scanner-item-vol">Rango: ${item.volatility.toFixed(1)}%</div>
                </div>
            </div>
        `).join('');
    },

    _renderNewPairs() {
        const container = document.getElementById('scannerNew');
        if (!container) return;

        if (this._newPairs.length === 0) {
            container.innerHTML = '<div class="scanner-empty">Sin pares nuevos</div>';
            return;
        }

        container.innerHTML = this._newPairs.map(item => {
            const daysAgo = Math.floor((Date.now() - item.onboardDate) / (24 * 60 * 60 * 1000));
            return `
                <div class="scanner-item" onclick="Scanner.selectSymbol('${item.symbol}')">
                    <div>
                        <div class="scanner-item-symbol">${item.baseAsset}</div>
                        <div class="scanner-item-vol">Hace ${daysAgo}d</div>
                    </div>
                    <div>
                        <div class="scanner-item-change ${item.change >= 0 ? 'up' : 'down'}">
                            ${item.change >= 0 ? '+' : ''}${item.change.toFixed(2)}%
                        </div>
                    </div>
                </div>
            `;
        }).join('');
    },

    selectSymbol(symbol) {
        const base = symbol.replace('USDT', '');
        State.set('symbol', base);
        Utils.showNotification(`Seleccionado: ${symbol}`, 'info', 2000);
    },

    _formatVolume(vol) {
        if (vol >= 1e9) return (vol / 1e9).toFixed(1) + 'B';
        if (vol >= 1e6) return (vol / 1e6).toFixed(1) + 'M';
        if (vol >= 1e3) return (vol / 1e3).toFixed(1) + 'K';
        return vol.toFixed(0);
    },

    _bindSidebarTabs() {
        // Only bind to left sidebar tabs
        const leftSidebar = document.querySelector('.sidebar-left');
        if (!leftSidebar) return;

        leftSidebar.querySelectorAll('.sidebar-tab').forEach(tab => {
            tab.addEventListener('click', () => {
                const tabName = tab.dataset.tab;

                // Update tabs
                leftSidebar.querySelectorAll('.sidebar-tab').forEach(t => t.classList.remove('active'));
                tab.classList.add('active');

                // Update content
                leftSidebar.querySelectorAll('.sidebar-content').forEach(c => c.classList.remove('active'));
                const content = document.getElementById(`sidebar-${tabName}`);
                if (content) content.classList.add('active');

                // Refresh scanner when switching to it
                if (tabName === 'scanner') {
                    this.refresh();
                }
            });
        });
    },

    // Get high volatility opportunities for LAB
    getOpportunities(minVolatility = 10) {
        return this._volatilityData.filter(v => v.volatility >= minVolatility);
    },

    // Get all tradeable symbols
    getAllSymbols() {
        return this._allSymbols;
    }
};

// Initialized by App.init()
