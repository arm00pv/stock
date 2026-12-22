import math
import numpy as np
import pandas as pd

from scoring import compute_indicators, download_ohlcv_batch


def _safe_float(v, default=None):
    try:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            return default
        f = float(v)
        return default if math.isnan(f) or math.isinf(f) else f
    except Exception:
        return default


def _score_bar_at(ind, idx, mode='growth'):
    """
    Fast look-ahead-free score at bar index `idx` using precomputed indicator series.
    Returns (score, signals_str) or (None, None).
    """
    if idx < 50 or idx >= len(ind['close']):
        return None, None

    price = _safe_float(ind['close'].iloc[idx])
    if not price or price <= 0:
        return None, None

    sma20 = _safe_float(ind['sma20'].iloc[idx])
    sma50 = _safe_float(ind['sma50'].iloc[idx])
    sma200 = _safe_float(ind['sma200'].iloc[idx])
    rsi = _safe_float(ind['rsi14'].iloc[idx], 50.0)
    macd_now = _safe_float(ind['macd_hist'].iloc[idx], 0.0)
    macd_prev = _safe_float(ind['macd_hist'].iloc[idx - 1], 0.0)
    vol10 = _safe_float(ind['avg_vol_10'].iloc[idx], 0.0)
    vol30 = _safe_float(ind['avg_vol_30'].iloc[idx], 0.0)
    rel_vol = (vol10 / vol30) if (vol30 and vol30 > 0) else 1.0

    if mode == 'dividend':
        score = 22.0  # Baseline yield & stability prior for dividend universe
        if sma200 and price > sma200:
            score += 18.0
        if sma50 and price > sma50:
            score += 14.0
        if 38 <= rsi <= 65:
            score += 14.0
        elif rsi < 38:
            score += 9.0
        if vol10 >= 100_000:
            score += 10.0
        # Reward lower 20-day volatility
        window = ind['close'].iloc[max(0, idx - 20):idx + 1].pct_change().dropna()
        ann_vol = float(window.std() * np.sqrt(252) * 100.0) if len(window) >= 5 else 25.0
        if ann_vol < 22:
            score += 14.0
        elif ann_vol < 35:
            score += 8.0
        else:
            score += 2.0
        return round(min(100.0, score), 1), f"RSI {rsi:.0f}"

    # Growth / Momentum scoring (strictly causal up to idx)
    trend = 0.0
    if sma50 and sma200:
        if price > sma200:
            trend += 10.0
        if price > sma50:
            trend += 8.0
        if sma50 > sma200:
            trend += 8.0
            # Golden cross within last 5 bars
            prev_s50 = _safe_float(ind['sma50'].iloc[max(0, idx - 5)])
            prev_s200 = _safe_float(ind['sma200'].iloc[max(0, idx - 5)])
            if prev_s50 and prev_s200 and prev_s50 <= prev_s200:
                trend += 6.0
    elif sma20 and price > sma20:
        trend += 14.0
    trend = min(32.0, trend)

    momentum = 0.0
    if 48 <= rsi <= 68:
        momentum += 13.0
    elif 38 <= rsi < 48:
        momentum += 8.0
    elif 68 < rsi <= 76:
        momentum += 7.0
    elif rsi < 32:
        momentum += 6.0
    else:
        momentum += 2.0

    if macd_now > 0 and macd_now > macd_prev:
        momentum += 10.0
    elif macd_now > 0:
        momentum += 6.0

    if idx >= 3 and ind['close'].iloc[idx] > ind['close'].iloc[idx - 1] > ind['close'].iloc[idx - 2] > ind['close'].iloc[idx - 3]:
        momentum += 6.0
    momentum = min(29.0, momentum)

    volume_pts = 0.0
    if vol10 >= 1_000_000:
        volume_pts += 12.0
    elif vol10 >= 100_000:
        volume_pts += 8.0
    elif vol10 >= 25_000:
        volume_pts += 4.0

    if rel_vol >= 1.4:
        volume_pts += 12.0
    elif rel_vol >= 1.1:
        volume_pts += 8.0
    else:
        volume_pts += 4.0
    volume_pts = min(24.0, volume_pts)

    baseline_quality = 10.0
    total = round(min(100.0, trend + momentum + volume_pts + baseline_quality), 1)
    return total, f"RSI {rsi:.0f}, RV {rel_vol:.1f}x"


def run_backtest(
    tickers,
    mode='growth',
    lookback_days=252,
    rebalance_days=10,
    top_k=3,
    initial_capital=10000.0,
    min_score=60.0,
    stop_loss_pct=None,
    take_profit_pct=None,
    benchmark='SPY',
    frames_override=None,
):
    """
    Walk-forward historical strategy backtester with zero look-ahead bias.
    Rebalances into the top `top_k` highest-scoring tickers every `rebalance_days`
    trading sessions, optionally enforcing stop-loss / take-profit exits and
    comparing the equity curve against `benchmark` (default SPY).
    """
    clean_tickers = [t.strip().upper() for t in dict.fromkeys(tickers) if t and t.strip()]
    if not clean_tickers:
        raise ValueError("At least one ticker is required to run a backtest.")

    top_k = max(1, min(int(top_k), 10))
    rebalance_days = max(1, min(int(rebalance_days), 63))
    initial_capital = max(100.0, float(initial_capital))
    lookback_days = max(30, min(int(lookback_days), 504))
    min_score = float(min_score)
    sl_frac = (float(stop_loss_pct) / 100.0) if stop_loss_pct not in (None, '', 0, '0') else None
    tp_frac = (float(take_profit_pct) / 100.0) if take_profit_pct not in (None, '', 0, '0') else None

    if frames_override is not None:
        frames = frames_override
    else:
        fetch_symbols = list(dict.fromkeys(clean_tickers + [benchmark]))
        period = '2y' if lookback_days > 180 else '1y'
        frames = download_ohlcv_batch(fetch_symbols, period=period)

    # Normalize indices to tz-naive dates & precompute indicators
    indicators = {}
    date_sets = []
    for sym, df in frames.items():
        if df is None or len(df) < 60:
            continue
        norm_df = df.copy()
        idx = norm_df.index
        if getattr(idx, 'tz', None) is not None:
            idx = idx.tz_localize(None)
        norm_df.index = idx.normalize()
        norm_df = norm_df[~norm_df.index.duplicated(keep='last')].sort_index()
        indicators[sym] = {
            'df': norm_df,
            'ind': compute_indicators(norm_df),
            'pos_map': {d: i for i, d in enumerate(norm_df.index)},
        }
        if sym in clean_tickers:
            date_sets.append(norm_df.index)

    active_tickers = [t for t in clean_tickers if t in indicators]
    if not active_tickers:
        raise ValueError("No sufficient historical price data was found for the selected tickers.")

    # Use benchmark trading calendar if available, else union of active tickers
    if benchmark in indicators:
        master_dates = list(indicators[benchmark]['df'].index)
    else:
        master_dates = sorted(set().union(*[set(ds) for ds in date_sets]))

    if len(master_dates) < 40:
        raise ValueError("Insufficient trading days for backtest window.")

    # Start simulation after warmup window so indicators (SMA50/200) are valid
    sim_dates = master_dates[-min(lookback_days, len(master_dates) - 55):]
    if len(sim_dates) < 15:
        sim_dates = master_dates[50:]

    cash = initial_capital
    holdings = {}  # ticker -> {'shares', 'entry_price', 'entry_date', 'entry_score'}
    closed_trades = []
    equity_curve = []

    bench_start = None
    if benchmark in indicators:
        b_df = indicators[benchmark]['df']
        for d in sim_dates:
            if d in indicators[benchmark]['pos_map']:
                bench_start = float(b_df.loc[d, 'Close'])
                break

    def _get_close(sym, dt):
        entry = indicators.get(sym)
        if not entry:
            return None
        pos = entry['pos_map'].get(dt)
        if pos is not None:
            return _safe_float(entry['df']['Close'].iloc[pos])
        # Fallback to latest prior bar if symbol missed a day
        prior = entry['df'].loc[entry['df'].index <= dt]
        return _safe_float(prior['Close'].iloc[-1]) if not prior.empty else None

    for day_i, dt in enumerate(sim_dates):
        date_str = dt.strftime('%Y-%m-%d')

        # 1. Check stop-loss / take-profit exits on open holdings
        for sym in list(holdings.keys()):
            price = _get_close(sym, dt)
            if not price:
                continue
            pos = holdings[sym]
            ret = (price - pos['entry_price']) / pos['entry_price']
            exit_reason = None
            if sl_frac and ret <= -sl_frac:
                exit_reason = 'Stop Loss'
            elif tp_frac and ret >= tp_frac:
                exit_reason = 'Take Profit'

            if exit_reason:
                cash += pos['shares'] * price
                closed_trades.append({
                    'ticker': sym,
                    'entry_date': pos['entry_date'],
                    'exit_date': date_str,
                    'entry_price': round(pos['entry_price'], 2),
                    'exit_price': round(price, 2),
                    'return_pct': round(ret * 100.0, 2),
                    'entry_score': pos['entry_score'],
                    'exit_reason': exit_reason,
                })
                del holdings[sym]

        # 2. Periodic Rebalance
        if day_i % rebalance_days == 0:
            ranked = []
            for sym in active_tickers:
                pos_idx = indicators[sym]['pos_map'].get(dt)
                if pos_idx is None:
                    continue
                sc, _ = _score_bar_at(indicators[sym]['ind'], pos_idx, mode=mode)
                if sc is not None and sc >= min_score:
                    ranked.append((sym, sc))
            ranked.sort(key=lambda x: x[1], reverse=True)
            target_syms = {sym: sc for sym, sc in ranked[:top_k]}

            # Close holdings no longer in target set
            for sym in list(holdings.keys()):
                if sym not in target_syms:
                    price = _get_close(sym, dt)
                    if price:
                        pos = holdings[sym]
                        cash += pos['shares'] * price
                        ret = (price - pos['entry_price']) / pos['entry_price']
                        closed_trades.append({
                            'ticker': sym,
                            'entry_date': pos['entry_date'],
                            'exit_date': date_str,
                            'entry_price': round(pos['entry_price'], 2),
                            'exit_price': round(price, 2),
                            'return_pct': round(ret * 100.0, 2),
                            'entry_score': pos['entry_score'],
                            'exit_reason': 'Rebalance',
                        })
                        del holdings[sym]

            # Allocate available cash equally into new target tickers
            new_entries = [sym for sym in target_syms if sym not in holdings]
            if new_entries and cash > 1.0:
                per_slot = cash / len(new_entries)
                for sym in new_entries:
                    price = _get_close(sym, dt)
                    if price and price > 0:
                        shares = per_slot / price
                        cash -= per_slot
                        holdings[sym] = {
                            'shares': shares,
                            'entry_price': price,
                            'entry_date': date_str,
                            'entry_score': target_syms[sym],
                        }

        # 3. Mark-to-market daily equity
        holdings_val = 0.0
        for sym, pos in holdings.items():
            price = _get_close(sym, dt) or pos['entry_price']
            holdings_val += pos['shares'] * price
        total_eq = cash + holdings_val

        bench_eq = initial_capital
        if bench_start:
            b_now = _get_close(benchmark, dt)
            if b_now:
                bench_eq = initial_capital * (b_now / bench_start)

        equity_curve.append({
            'time': date_str,
            'strategy': round(total_eq, 2),
            'benchmark': round(bench_eq, 2),
        })

    # Close remaining open positions at final bar for complete trade stats
    last_dt = sim_dates[-1]
    last_date_str = last_dt.strftime('%Y-%m-%d')
    for sym, pos in list(holdings.items()):
        price = _get_close(sym, last_dt) or pos['entry_price']
        ret = (price - pos['entry_price']) / pos['entry_price']
        closed_trades.append({
            'ticker': sym,
            'entry_date': pos['entry_date'],
            'exit_date': last_date_str,
            'entry_price': round(pos['entry_price'], 2),
            'exit_price': round(price, 2),
            'return_pct': round(ret * 100.0, 2),
            'entry_score': pos['entry_score'],
            'exit_reason': 'End of Test',
        })

    # Compute institutional summary statistics
    eq_series = pd.Series([p['strategy'] for p in equity_curve], dtype=float)
    bench_series = pd.Series([p['benchmark'] for p in equity_curve], dtype=float)
    final_equity = float(eq_series.iloc[-1])
    total_return_pct = ((final_equity - initial_capital) / initial_capital) * 100.0
    bench_return_pct = ((float(bench_series.iloc[-1]) - initial_capital) / initial_capital) * 100.0
    alpha_pct = total_return_pct - bench_return_pct

    years = max(len(sim_dates) / 252.0, 1 / 252.0)
    cagr_pct = (((final_equity / initial_capital) ** (1.0 / years)) - 1.0) * 100.0 if final_equity > 0 else -100.0

    daily_rets = eq_series.pct_change().dropna()
    sharpe = float((daily_rets.mean() / daily_rets.std()) * np.sqrt(252)) if len(daily_rets) >= 5 and daily_rets.std() > 0 else 0.0

    running_max = eq_series.cummax()
    drawdowns = ((eq_series - running_max) / running_max) * 100.0
    max_drawdown_pct = float(drawdowns.min()) if not drawdowns.empty else 0.0

    wins = [t['return_pct'] for t in closed_trades if t['return_pct'] > 0]
    losses = [abs(t['return_pct']) for t in closed_trades if t['return_pct'] < 0]
    win_rate_pct = (len(wins) / len(closed_trades) * 100.0) if closed_trades else 0.0
    profit_factor = round(sum(wins) / sum(losses), 2) if losses else (round(sum(wins), 2) if wins else 0.0)

    return {
        'config': {
            'mode': mode,
            'universe_size': len(active_tickers),
            'lookback_days': len(sim_dates),
            'rebalance_days': rebalance_days,
            'top_k': top_k,
            'initial_capital': initial_capital,
            'min_score': min_score,
            'stop_loss_pct': stop_loss_pct,
            'take_profit_pct': take_profit_pct,
            'benchmark': benchmark,
            'start_date': sim_dates[0].strftime('%Y-%m-%d'),
            'end_date': last_date_str,
        },
        'metrics': {
            'final_equity': round(final_equity, 2),
            'total_return_pct': round(total_return_pct, 2),
            'benchmark_return_pct': round(bench_return_pct, 2),
            'alpha_pct': round(alpha_pct, 2),
            'cagr_pct': round(cagr_pct, 2),
            'sharpe_ratio': round(sharpe, 2),
            'max_drawdown_pct': round(max_drawdown_pct, 2),
            'win_rate_pct': round(win_rate_pct, 1),
            'profit_factor': profit_factor,
            'total_trades': len(closed_trades),
        },
        'equity_curve': equity_curve,
        'trades': list(reversed(closed_trades))[:80],
    }
