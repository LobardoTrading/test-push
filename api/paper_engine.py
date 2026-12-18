"""Shared paper short simulator.

Fees 0.05% and slippage 0.02% per side. Max hold 16 bars.
If target and stop print on the same bar, the stop counts.
Learning does not filter until 20 closed trades, then it may raise
the minimum confidence using only trades already closed.
Leverage is capped at 10x. A short liquidates if price rises 9%
before the stop, which is inside a 10x liquidation.
"""

FEE = 0.0005
SLIP = 0.0002
MAX_HOLD = 16
MAX_LEVERAGE = 10
LIQ_MOVE = 0.09


def fill_short(bars, signal_index, sl, tp):
    if signal_index + 1 >= len(bars) or sl is None or tp is None:
        return None
    entry_bar = bars[signal_index + 1]
    entry = entry_bar['o'] * (1 - SLIP)
    if entry <= 0:
        return None
    liq = entry * (1 + LIQ_MOVE)
    exit_index = min(len(bars) - 1, signal_index + MAX_HOLD)
    exit_price = None
    reason = 'tiempo'
    for j in range(signal_index + 1, exit_index + 1):
        bar = bars[j]
        hit_liq = bar['h'] >= liq
        hit_sl = bar['h'] >= sl
        hit_tp = bar['l'] <= tp
        if hit_liq and (not hit_sl or liq <= sl):
            exit_price = liq * (1 + SLIP)
            exit_index = j
            reason = 'liquidacion'
            break
        if hit_sl:
            exit_price = sl * (1 + SLIP)
            exit_index = j
            reason = 'tope'
            break
        if hit_tp:
            exit_price = tp * (1 - SLIP)
            exit_index = j
            reason = 'objetivo'
            break
        if j == exit_index:
            exit_price = bar['c'] * (1 + SLIP)
    if exit_price is None:
        return None
    pnl = (entry - exit_price) / entry - FEE * 2
    return {
        'pnl': pnl,
        'entry': entry,
        'exit': exit_price,
        'exitIndex': exit_index,
        'reason': reason,
        'openTime': bars[signal_index]['t'],
        'closeTime': bars[exit_index]['t'],
    }


def _money(price):
    text = f'{float(price):,.2f}'
    return '$' + text.replace(',', 'X').replace('.', ',').replace('X', '.')


def settle_position(position, bars, max_hold=MAX_HOLD):
    """Walk closed candles after the entry. Stop wins if the same bar hits both sides."""
    if not position or not bars:
        return None
    direction = position.get('direction') or 'SHORT'
    try:
        entry = float(position['entry'])
        sl = float(position['sl']) if position.get('sl') not in (None, '') else None
        tp = float(position['tp']) if position.get('tp') not in (None, '') else None
    except (TypeError, ValueError, KeyError):
        return None
    if entry <= 0:
        return None
    lev = float(position.get('leverage') or MAX_LEVERAGE) or MAX_LEVERAGE
    try:
        liq = float(position['liq']) if position.get('liq') not in (None, '') else None
    except (TypeError, ValueError):
        liq = None
    if liq is None:
        liq = entry * (1 + LIQ_MOVE) if direction == 'SHORT' else entry * (1 - LIQ_MOVE)
    entry_open = int(position.get('entryCandleOpen') or 0)
    after = [bar for bar in bars if int(bar.get('t') or 0) > entry_open]
    for held, bar in enumerate(after, start=1):
        high = float(bar['h'])
        low = float(bar['l'])
        if direction == 'SHORT':
            hit_sl = sl is not None and high >= sl
            hit_tp = tp is not None and low <= tp
            hit_liq = high >= liq
            # Same candle reaching the stop and the target counts the stop.
            # The stop is also closer than liquidation as price rises.
            if hit_sl and (hit_tp or not hit_liq or (sl is not None and sl <= liq)):
                return _close(position, sl * (1 + SLIP), 'tope', bar, held,
                              f'Cerró en el tope: el precio subió a {_money(sl * (1 + SLIP))}')
            if hit_liq:
                return _close(position, liq * (1 + SLIP), 'liquidacion', bar, held,
                              f'Cerró por liquidación: el precio subió a {_money(liq * (1 + SLIP))}')
            if hit_tp:
                return _close(position, tp * (1 - SLIP), 'objetivo', bar, held,
                              f'Cerró en el objetivo: el precio bajó a {_money(tp * (1 - SLIP))}')
        else:
            hit_sl = sl is not None and low <= sl
            hit_tp = tp is not None and high >= tp
            hit_liq = low <= liq
            if hit_sl or (hit_tp and hit_sl):
                return _close(position, sl * (1 - SLIP), 'tope', bar, held,
                              f'Cerró en el tope: el precio bajó a {_money(sl * (1 - SLIP))}')
            if hit_liq and not hit_sl:
                return _close(position, liq * (1 - SLIP), 'liquidacion', bar, held,
                              f'Cerró por liquidación: el precio bajó a {_money(liq * (1 - SLIP))}')
            if hit_tp:
                return _close(position, tp * (1 + SLIP), 'objetivo', bar, held,
                              f'Cerró en el objetivo: el precio subió a {_money(tp * (1 + SLIP))}')
        if held >= max_hold:
            raw = float(bar['c'])
            exit_price = raw * (1 + SLIP) if direction == 'SHORT' else raw * (1 - SLIP)
            return _close(position, exit_price, 'tiempo', bar, held,
                          f'Cerró por tiempo: llevaba {held} velas y el precio estaba en {_money(exit_price)}')
    return None


def _close(position, exit_price, reason, bar, held, sentence):
    entry = float(position['entry'])
    leverage = float(position.get('leverage') or MAX_LEVERAGE) or MAX_LEVERAGE
    margin = float(position.get('margin') or 100)
    size = float(position.get('size') or margin * leverage)
    direction = position.get('direction') or 'SHORT'
    if direction == 'SHORT':
        pnl = (entry - exit_price) / entry * size - size * FEE * 2
    else:
        pnl = (exit_price - entry) / entry * size - size * FEE * 2
    pnl_pct = pnl / margin if margin else 0.0
    return {
        'exit': exit_price,
        'reason': reason,
        'sentence': sentence,
        'pnl': pnl,
        'pnlPct': pnl_pct,
        'closeTime': int(bar['t']),
        'held': held,
    }


def metrics(trades):
    if not trades:
        return {
            'trades': 0, 'winRate': 0.0, 'expectancy': 0.0,
            'profitFactor': 0.0, 'maxDrawdown': 0.0, 'liquidations': 0,
        }
    wins = 0
    gross_p = 0.0
    gross_l = 0.0
    equity = 0.0
    peak = 0.0
    max_dd = 0.0
    liq = 0
    for trade in trades:
        pnl = trade['pnl']
        if pnl > 0:
            wins += 1
            gross_p += pnl
        else:
            gross_l += abs(pnl)
        if trade.get('reason') == 'liquidacion':
            liq += 1
        equity += pnl
        peak = max(peak, equity)
        max_dd = max(max_dd, peak - equity)
    return {
        'trades': len(trades),
        'winRate': wins / len(trades),
        'expectancy': equity / len(trades),
        'profitFactor': (gross_p / gross_l) if gross_l else (99.0 if gross_p else 0.0),
        'maxDrawdown': max_dd,
        'liquidations': liq,
    }


class Learner:
    """Past-only confidence floor. Matches the engine's 20-trade gate."""

    def __init__(self):
        self.trades = []
        self.min_conf = None
        self.changes = []

    def allow(self, confidence):
        if len(self.trades) < 20 or self.min_conf is None:
            return True
        return confidence >= self.min_conf

    def observe(self, confidence, pnl, when=None):
        self.trades.append({'c': confidence, 'pnl': pnl})
        if len(self.trades) < 20:
            return
        nxt = self._fit()
        prev = self.min_conf
        if nxt is not None and nxt != prev:
            below = [t for t in self.trades if t['c'] < nxt]
            losses = sum(1 for t in below if t['pnl'] <= 0)
            text = f'La confianza mínima pasó de {prev if prev is not None else "sin piso"} a {nxt}%.'
            if len(below) >= 5:
                text += f' Por debajo se perdieron {losses} de {len(below)}.'
            text += f' Se basó en {len(self.trades)} operaciones cerradas.'
            self.min_conf = nxt
            self.changes.append({
                'at': when,
                'trades': len(self.trades),
                'from': prev,
                'to': nxt,
                'text': text,
            })
        elif nxt is not None:
            self.min_conf = nxt

    def _fit(self):
        best = None
        best_exp = None
        for th in (50, 55, 60, 65, 70, 75, 80):
            above = [t for t in self.trades if t['c'] >= th]
            below = [t for t in self.trades if t['c'] < th]
            if len(above) < 8 or len(below) < 5:
                continue
            exp_a = sum(t['pnl'] for t in above) / len(above)
            exp_b = sum(t['pnl'] for t in below) / len(below)
            if exp_a > exp_b and exp_a > 0 and (best_exp is None or exp_a > best_exp):
                best = th
                best_exp = exp_a
        return best


def edge(signal, rsi, ema):
    """Precommitted rule. Do not retune."""
    if not signal or signal['trades'] < 30:
        if signal and signal['expectancy'] > 0 and signal['profitFactor'] > 1:
            return 'weak'
        return 'none'
    beats = signal['expectancy'] > rsi['expectancy'] and signal['expectancy'] > ema['expectancy']
    worse = max(rsi['maxDrawdown'], ema['maxDrawdown'], 0.0001)
    if (signal['profitFactor'] > 1.15 and signal['expectancy'] > 0 and beats
            and signal['maxDrawdown'] <= worse * 1.5):
        return 'present'
    if signal['expectancy'] > 0 and signal['profitFactor'] > 1:
        return 'weak'
    return 'none'
