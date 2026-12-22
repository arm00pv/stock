import math
import threading
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
import yfinance as yf

from cache import get as cache_get, set as cache_set

SMA_SHORT = 50
SMA_LONG = 200
MIN_AVG_VOLUME = 100_000
_yf_download_lock = threading.Lock()

BENCHMARK_SYMBOLS = [
    ('SPY', 'S&P 500'),
    ('QQQ', 'Nasdaq 100'),
    ('DIA', 'Dow 30'),
    ('IWM', 'Russell 2000'),
    ('^VIX', 'VIX'),
]


def _safe_float(val, default=None):
    try:
        if val is None or (isinstance(val, float) and math.isnan(val)):
            return default
        f = float(val)
        return default if math.isnan(f) or math.isinf(f) else f
    except Exception:
        return default


def extract_ticker_df(data, ticker, single_ticker=False):
    """
    Safely extracts a single-ticker OHLCV DataFrame from yf.download output,
    handling both MultiIndex (multi-ticker) and flat (single-ticker) formats.
    """
    if data is None or data.empty:
        return pd.DataFrame()

    if isinstance(data.columns, pd.MultiIndex):
        if ticker in data.columns.get_level_values(0):
            df = data[ticker].copy()
        elif ticker in data.columns.get_level_values(-1):
            df = data.xs(ticker, axis=1, level=-1).copy()
        else:
            return pd.DataFrame()
    else:
        if not single_ticker:
            return pd.DataFrame()
        df = data.copy()

    if 'Close' not in df.columns:
        return pd.DataFrame()
    df = df.dropna(subset=['Close'])
    return df


def _days_to_yf_period(days):
    if days <= 10:
        return '1mo'
    if days <= 45:
        return '3mo'
    if days <= 120:
        return '6mo'
    if days <= 365:
        return '1y'
    return '2y'


def download_ohlcv_batch(tickers, days=320, period=None):
    """Downloads daily OHLCV bars for a list of tickers in one batched call."""
    unique = [t.strip().upper() for t in dict.fromkeys(tickers) if t and t.strip()]
    if not unique:
        return {}

    yf_period = period or _days_to_yf_period(days)
    single = len(unique) == 1

    try:
        with _yf_download_lock:
            raw = yf.download(
                unique if not single else unique[0],
                period=yf_period,
                interval='1d',
                group_by='ticker',
                auto_adjust=False,
                progress=False,
                threads=4,
                timeout=15,
            )
    except Exception as e:
        print(f"Batch OHLCV download failed: {e}")
        return {}

    result = {}
    for t in unique:
        df = extract_ticker_df(raw, t, single_ticker=single)
        if not df.empty:
            result[t] = df
    return result


def get_batch_quotes(tickers, ttl=120):
    """
    Fetches latest price, previous close, and daily % change for multiple tickers
    in a single batched yf.download call with per-ticker caching.
    """
    unique = [t.strip().upper() for t in dict.fromkeys(tickers) if t and t.strip()]
    quotes = {}
    missing = []

    for t in unique:
        cached = cache_get(f"quote:{t}")
        if cached is not None:
            quotes[t] = cached
        else:
            missing.append(t)

    if missing:
        frames = download_ohlcv_batch(missing, period='1mo')
        for t in missing:
            df = frames.get(t)
            if df is not None and not df.empty:
                last_close = _safe_float(df['Close'].iloc[-1])
                prev_close = _safe_float(df['Close'].iloc[-2], last_close) if len(df) >= 2 else last_close
                last_vol = _safe_float(df['Volume'].iloc[-1], 0.0) if 'Volume' in df.columns else 0.0
                change = (last_close - prev_close) if (last_close is not None and prev_close) else 0.0
                change_pct = ((change / prev_close) * 100.0) if prev_close else 0.0
                q = {
                    'ticker': t,
                    'price': round(last_close, 4) if last_close is not None else None,
                    'prev_close': round(prev_close, 4) if prev_close is not None else None,
                    'change': round(change, 4),
                    'change_pct': round(change_pct, 2),
                    'volume': int(last_vol or 0),
                }
                cache_set(f"quote:{t}", q, ttl=ttl)
                quotes[t] = q
            else:
                quotes[t] = {
                    'ticker': t,
                    'price': None,
                    'prev_close': None,
                    'change': 0.0,
                    'change_pct': 0.0,
                    'volume': 0,
                }

    return quotes


def get_market_benchmarks():
    """Returns cached daily performance for major market indices."""
    cached = cache_get("market:benchmarks")
    if cached is not None:
        return cached

    symbols = [s for s, _ in BENCHMARK_SYMBOLS]
    quotes = get_batch_quotes(symbols, ttl=180)
    items = []
    for sym, label in BENCHMARK_SYMBOLS:
        q = quotes.get(sym, {})
        items.append({
            'symbol': sym.replace('^', ''),
            'raw_symbol': sym,
            'label': label,
            'price': q.get('price'),
            'change': q.get('change', 0.0),
            'change_pct': q.get('change_pct', 0.0),
        })
    cache_set("market:benchmarks", items, ttl=180)
    return items


def compute_indicators(df):
    """Computes technical indicators (SMA20/50/200, RSI14, MACD, ATR14, volume ratios)."""
    close = df['Close'].astype(float)
    volume = df['Volume'].astype(float) if 'Volume' in df.columns else pd.Series(0.0, index=df.index)
    high = df['High'].astype(float) if 'High' in df.columns else close
    low = df['Low'].astype(float) if 'Low' in df.columns else close

    sma20 = close.rolling(20).mean()
    sma50 = close.rolling(SMA_SHORT).mean()
    sma200 = close.rolling(SMA_LONG).mean()

    # Wilder-style EMA RSI(14)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi14 = 100.0 - (100.0 / (1.0 + rs))
    rsi14 = rsi14.fillna(50.0)

    # MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd = ema12 - ema26
    macd_signal = macd.ewm(span=9, adjust=False).mean()
    macd_hist = macd - macd_signal

    # ATR(14) & annualized volatility
    prev_close = close.shift(1)
    tr = pd.concat([(high - low), (high - prev_close).abs(), (low - prev_close).abs()], axis=1).max(axis=1)
    atr14 = tr.rolling(14).mean()
    daily_returns = close.pct_change().dropna()
    ann_vol = float(daily_returns.tail(30).std() * np.sqrt(252) * 100.0) if len(daily_returns) >= 10 else None

    avg_vol_10 = volume.rolling(10).mean()
    avg_vol_30 = volume.rolling(30).mean()

    return {
        'close': close,
        'volume': volume,
        'sma20': sma20,
        'sma50': sma50,
        'sma200': sma200,
        'rsi14': rsi14,
        'macd': macd,
        'macd_signal': macd_signal,
        'macd_hist': macd_hist,
        'atr14': atr14,
        'ann_vol': ann_vol,
        'avg_vol_10': avg_vol_10,
        'avg_vol_30': avg_vol_30,
    }


def score_to_grade(score):
    if score >= 85:
        return 'A+'
    if score >= 75:
        return 'A'
    if score >= 65:
        return 'B+'
    if score >= 55:
        return 'B'
    if score >= 45:
        return 'C'
    return 'D'


def score_growth_candidate(ticker, df, metadata=None, sentiment_score=None, price_limit=None):
    """
    Multi-factor 0-100 scoring for growth/momentum candidates:
      - Trend Structure (0-30)
      - Momentum & Entry Timing (0-25)
      - Volume & Liquidity (0-20)
      - Quality / Fundamentals (0-15)
      - News Sentiment (0-10)
    Returns None if hard filters (price_limit, missing data) are violated.
    """
    if df is None or len(df) < 25:
        return None

    ind = compute_indicators(df)
    close = ind['close']
    price = _safe_float(close.iloc[-1])
    if price is None or price <= 0:
        return None
    if price_limit is not None and price > price_limit:
        return None

    prev_price = _safe_float(close.iloc[-2], price)
    change_pct = ((price - prev_price) / prev_price * 100.0) if prev_price else 0.0

    sma20 = _safe_float(ind['sma20'].iloc[-1])
    sma50 = _safe_float(ind['sma50'].iloc[-1])
    sma200 = _safe_float(ind['sma200'].iloc[-1])
    rsi = _safe_float(ind['rsi14'].iloc[-1], 50.0)
    macd_hist_now = _safe_float(ind['macd_hist'].iloc[-1], 0.0)
    macd_hist_prev = _safe_float(ind['macd_hist'].iloc[-2], 0.0) if len(close) >= 2 else 0.0
    avg_vol_10 = _safe_float(ind['avg_vol_10'].iloc[-1], 0.0)
    avg_vol_30 = _safe_float(ind['avg_vol_30'].iloc[-1], 0.0)
    rel_vol = (avg_vol_10 / avg_vol_30) if avg_vol_30 and avg_vol_30 > 0 else 1.0

    signals = []
    meta = metadata or {}

    # 1. Trend Structure (0-30)
    trend_score = 0.0
    golden_cross_recent = False
    if sma50 and sma200:
        if price > sma200:
            trend_score += 8
            signals.append("Above SMA200")
        if price > sma50:
            trend_score += 7
        if sma50 > sma200:
            trend_score += 7
            # Check if Golden Cross occurred within the last 7 trading days
            lookback = min(7, len(close) - 1)
            for idx in range(-lookback, 0):
                s50_prev = _safe_float(ind['sma50'].iloc[idx - 1])
                s200_prev = _safe_float(ind['sma200'].iloc[idx - 1])
                s50_curr = _safe_float(ind['sma50'].iloc[idx])
                s200_curr = _safe_float(ind['sma200'].iloc[idx])
                if s50_prev and s200_prev and s50_curr and s200_curr:
                    if s50_prev <= s200_prev and s50_curr > s200_curr:
                        golden_cross_recent = True
                        break
            if golden_cross_recent:
                trend_score += 8
                signals.append("Golden Cross")
            else:
                signals.append("Bullish SMA50>200")
        elif sma20 and price > sma20:
            trend_score += 4
    elif sma20 and price > sma20:
        trend_score += 12
        signals.append("Above SMA20")

    # Upward SMA50 slope bonus
    if len(close) >= 60:
        sma50_10d_ago = _safe_float(ind['sma50'].iloc[-10])
        if sma50 and sma50_10d_ago and sma50 > sma50_10d_ago:
            trend_score = min(30.0, trend_score + 4)

    # 2. Momentum & Entry Timing (0-25)
    momentum_score = 0.0
    if 48 <= rsi <= 68:
        momentum_score += 11
        signals.append(f"RSI {rsi:.0f} Sweet Spot")
    elif 38 <= rsi < 48:
        momentum_score += 7
        signals.append(f"RSI {rsi:.0f} Recovering")
    elif 68 < rsi <= 76:
        momentum_score += 6
        signals.append(f"RSI {rsi:.0f} Strong")
    elif rsi < 32:
        momentum_score += 5
        signals.append(f"RSI {rsi:.0f} Oversold")
    else:
        momentum_score += 2

    if macd_hist_now > 0 and macd_hist_now > macd_hist_prev:
        momentum_score += 8
        signals.append("MACD Expanding")
    elif macd_hist_now > 0:
        momentum_score += 5

    # 3-day consecutive green closes or 20-day breakout
    if len(close) >= 4 and close.iloc[-1] > close.iloc[-2] > close.iloc[-3] > close.iloc[-4]:
        momentum_score += 6
        signals.append("3-Day Win Streak")
    elif len(close) >= 21:
        ret_20d = (price - float(close.iloc[-21])) / float(close.iloc[-21]) * 100.0
        if 3.0 <= ret_20d <= 25.0:
            momentum_score += 5
            signals.append(f"+{ret_20d:.1f}% 20d Trend")
    momentum_score = min(25.0, momentum_score)

    # 3. Volume & Liquidity (0-20)
    volume_score = 0.0
    if avg_vol_10 >= 1_000_000:
        volume_score += 10
    elif avg_vol_10 >= MIN_AVG_VOLUME:
        volume_score += 7
    elif avg_vol_10 >= 25_000:
        volume_score += 3

    if rel_vol >= 1.5:
        volume_score += 10
        signals.append(f"{rel_vol:.1f}x Vol Surge")
    elif rel_vol >= 1.15:
        volume_score += 7
        signals.append(f"{rel_vol:.1f}x Vol Lift")
    elif rel_vol >= 0.9:
        volume_score += 4
    volume_score = min(20.0, volume_score)

    # 4. Fundamental Quality (0-15)
    quality_score = 7.0  # Neutral baseline when unenriched
    if meta.get('is_sp500'):
        quality_score += 4.0
        signals.append("S&P 500")
    mcap = _safe_float(meta.get('market_cap'))
    if mcap:
        if mcap >= 10_000_000_000:
            quality_score += 2.5
        elif mcap >= 2_000_000_000:
            quality_score += 1.5
    pe = _safe_float(meta.get('pe_ratio'))
    if pe and 5 <= pe <= 35:
        quality_score += 2.0
    elif pe and pe > 80:
        quality_score -= 2.0
    quality_score = max(0.0, min(15.0, quality_score))

    # 5. News Sentiment (0-10)
    if sentiment_score is not None:
        sent_val = max(-1.0, min(1.0, float(sentiment_score)))
        sentiment_pts = round((sent_val + 1.0) * 5.0, 1)
        if sent_val >= 0.25:
            signals.append(f"Positive News ({sent_val:+.2f})")
        elif sent_val <= -0.2:
            signals.append(f"Negative News ({sent_val:+.2f})")
    else:
        sentiment_pts = 5.0  # Neutral when no news API key or no recent articles

    total = round(trend_score + momentum_score + volume_score + quality_score + sentiment_pts, 1)

    if golden_cross_recent and total >= 70:
        tier = "Golden Cross Conviction"
    elif total >= 72:
        tier = "High Conviction"
    elif total >= 58:
        tier = "Momentum Setup"
    else:
        tier = "Watchlist Candidate"

    return {
        'ticker': ticker,
        'composite_score': total,
        'grade': score_to_grade(total),
        'tier': tier,
        'price': round(price, 2),
        'change_pct': round(change_pct, 2),
        'rsi': round(rsi, 1),
        'sma50': round(sma50, 2) if sma50 else None,
        'sma200': round(sma200, 2) if sma200 else None,
        'rel_volume': round(rel_vol, 2),
        'avg_volume': int(avg_vol_10),
        'volatility_pct': round(ind['ann_vol'], 1) if ind['ann_vol'] is not None else None,
        'sentiment': round(float(sentiment_score), 3) if sentiment_score is not None else None,
        'sector': meta.get('sector'),
        'company_name': meta.get('company_name'),
        'market_cap': meta.get('market_cap'),
        'dividend_yield': meta.get('dividend_yield'),
        'signals': signals[:5],
        'breakdown': {
            'trend': round(trend_score, 1),
            'momentum': round(momentum_score, 1),
            'volume': round(volume_score, 1),
            'quality': round(quality_score, 1),
            'sentiment': round(sentiment_pts, 1),
        },
    }


def score_dividend_candidate(ticker, df, metadata=None, sentiment_score=None):
    """
    Multi-factor 0-100 scoring for dividend candidates:
      - Yield Quality (0-35): rewards sustainable 3-9% yields, penalizes >15% yield traps
      - Trend & Drawdown Protection (0-30): avoids falling knives
      - Stability & Liquidity (0-20): favors lower volatility & liquid names
      - Payout & Sentiment (0-15)
    """
    if df is None or len(df) < 25:
        return None

    ind = compute_indicators(df)
    close = ind['close']
    price = _safe_float(close.iloc[-1])
    if price is None or price <= 0:
        return None

    prev_price = _safe_float(close.iloc[-2], price)
    change_pct = ((price - prev_price) / prev_price * 100.0) if prev_price else 0.0
    sma50 = _safe_float(ind['sma50'].iloc[-1])
    sma200 = _safe_float(ind['sma200'].iloc[-1])
    rsi = _safe_float(ind['rsi14'].iloc[-1], 50.0)
    avg_vol_10 = _safe_float(ind['avg_vol_10'].iloc[-1], 0.0)
    ann_vol = ind['ann_vol']

    meta = metadata or {}
    div_yield = _safe_float(meta.get('dividend_yield'))
    # Normalize yfinance dividend yield (sometimes returned as 0.045 or 4.5)
    if div_yield is not None and div_yield <= 1.0:
        div_yield = div_yield * 100.0
    payout = _safe_float(meta.get('payout_ratio'))
    if payout is not None and payout <= 3.0:
        payout = payout * 100.0

    signals = []

    # 1. Yield Quality (0-35)
    yield_score = 18.0
    if div_yield is not None:
        if 3.5 <= div_yield <= 9.0:
            yield_score = 33.0
            signals.append(f"{div_yield:.1f}% Sweet-Spot Yield")
        elif 2.0 <= div_yield < 3.5:
            yield_score = 26.0
            signals.append(f"{div_yield:.1f}% Core Yield")
        elif 9.0 < div_yield <= 13.5:
            yield_score = 24.0
            signals.append(f"{div_yield:.1f}% High Yield")
        elif div_yield > 13.5:
            yield_score = 14.0
            signals.append(f"{div_yield:.1f}% Yield-Trap Caution")
        else:
            yield_score = 12.0

    # 2. Trend & Drawdown Protection (0-30)
    trend_score = 0.0
    if sma200 and price > sma200:
        trend_score += 12
        signals.append("Above SMA200")
    if sma50 and price > sma50:
        trend_score += 10
        signals.append("Above SMA50")
    if 38 <= rsi <= 65:
        trend_score += 8
        signals.append(f"RSI {rsi:.0f} Balanced")
    elif rsi < 38:
        trend_score += 5
        signals.append(f"RSI {rsi:.0f} Value Dip")

    # 3. Stability & Liquidity (0-20)
    stability_score = 0.0
    if ann_vol is not None:
        if ann_vol < 22:
            stability_score += 12
            signals.append("Low Volatility")
        elif ann_vol < 35:
            stability_score += 8
        else:
            stability_score += 3
    else:
        stability_score += 7

    if avg_vol_10 >= 500_000:
        stability_score += 8
    elif avg_vol_10 >= MIN_AVG_VOLUME:
        stability_score += 5
    else:
        stability_score += 2

    # 4. Payout & Sentiment (0-15)
    payout_sent_score = 8.0
    if payout is not None:
        if 20 <= payout <= 80:
            payout_sent_score += 4
            signals.append("Sustainable Payout")
        elif payout > 110:
            payout_sent_score -= 3
    if sentiment_score is not None:
        sent_val = max(-1.0, min(1.0, float(sentiment_score)))
        payout_sent_score += sent_val * 3.0
    payout_sent_score = max(0.0, min(15.0, payout_sent_score))

    total = round(yield_score + trend_score + stability_score + payout_sent_score, 1)
    tier = "Dividend Conviction" if total >= 72 else ("Dividend Quality" if total >= 58 else "Income Watchlist")

    return {
        'ticker': ticker,
        'composite_score': total,
        'grade': score_to_grade(total),
        'tier': tier,
        'price': round(price, 2),
        'change_pct': round(change_pct, 2),
        'rsi': round(rsi, 1),
        'sma50': round(sma50, 2) if sma50 else None,
        'sma200': round(sma200, 2) if sma200 else None,
        'rel_volume': 1.0,
        'avg_volume': int(avg_vol_10),
        'volatility_pct': round(ann_vol, 1) if ann_vol is not None else None,
        'sentiment': round(float(sentiment_score), 3) if sentiment_score is not None else None,
        'sector': meta.get('sector'),
        'company_name': meta.get('company_name'),
        'market_cap': meta.get('market_cap'),
        'dividend_yield': round(div_yield, 2) if div_yield is not None else None,
        'signals': signals[:5],
        'breakdown': {
            'yield_quality': round(yield_score, 1),
            'trend': round(trend_score, 1),
            'stability': round(stability_score, 1),
            'payout_sentiment': round(payout_sent_score, 1),
        },
    }


def screen_candidates(
    tickers,
    mode='growth',
    metadata_map=None,
    price_limit=None,
    sentiment_fetcher=None,
    top_n=10,
):
    """
    Screens and ranks a list of tickers using multi-factor scoring.
    Optionally enriches top candidates with news sentiment before final ranking.
    """
    if not tickers:
        return []

    metadata_map = metadata_map or {}
    frames = download_ohlcv_batch(tickers, days=320)
    scored = []

    for t in tickers:
        df = frames.get(t)
        if df is None or df.empty:
            continue
        meta = metadata_map.get(t, {})
        if mode == 'dividend':
            res = score_dividend_candidate(t, df, metadata=meta)
        else:
            res = score_growth_candidate(t, df, metadata=meta, price_limit=price_limit)
        if res is not None:
            scored.append(res)

    scored.sort(key=lambda x: x['composite_score'], reverse=True)

    # Enrich top candidates with live news sentiment if fetcher is provided
    if sentiment_fetcher and scored:
        top_slice = scored[:min(12, len(scored))]
        top_symbols = [c['ticker'] for c in top_slice]
        try:
            sent_map = sentiment_fetcher(top_symbols) or {}
        except Exception:
            sent_map = {}

        if sent_map:
            rescored = []
            for c in top_slice:
                t = c['ticker']
                sent = sent_map.get(t)
                if sent is not None:
                    df = frames.get(t)
                    meta = metadata_map.get(t, {})
                    updated = (
                        score_dividend_candidate(t, df, metadata=meta, sentiment_score=sent)
                        if mode == 'dividend'
                        else score_growth_candidate(t, df, metadata=meta, sentiment_score=sent, price_limit=price_limit)
                    )
                    rescored.append(updated or c)
                else:
                    rescored.append(c)
            scored[:len(top_slice)] = rescored
            scored.sort(key=lambda x: x['composite_score'], reverse=True)

    return scored[:top_n]


def get_ticker_deep_dive(symbol, period='6mo', metadata=None, news_fetcher=None):
    """
    Returns full OHLCV candles, technical indicator overlays (SMA50, SMA200, RSI14),
    key fundamentals, composite score, and recent news for the Trading Desk inspector.
    """
    symbol = symbol.strip().upper()
    cache_key = f"deep_dive:{symbol}:{period}"
    cached = cache_get(cache_key)
    if cached is not None:
        return cached

    period_days = {'1mo': 45, '3mo': 110, '6mo': 210, '1y': 380, '2y': 750}.get(period, 210)
    # Always fetch enough bars to compute SMA200 accurately
    fetch_days = max(period_days, 330)
    frames = download_ohlcv_batch([symbol], days=fetch_days)
    df = frames.get(symbol)
    if df is None or df.empty:
        return None

    ind = compute_indicators(df)

    # Pull lightweight fundamentals from yfinance if needed
    info = {}
    try:
        yf_info = yf.Ticker(symbol).info or {}
        info = {
            'company_name': yf_info.get('shortName') or yf_info.get('longName'),
            'sector': yf_info.get('sector'),
            'industry': yf_info.get('industry'),
            'market_cap': yf_info.get('marketCap'),
            'pe_ratio': _safe_float(yf_info.get('trailingPE')),
            'forward_pe': _safe_float(yf_info.get('forwardPE')),
            'dividend_yield': _safe_float(yf_info.get('dividendYield')),
            'payout_ratio': _safe_float(yf_info.get('payoutRatio')),
            'week_52_high': _safe_float(yf_info.get('fiftyTwoWeekHigh')),
            'week_52_low': _safe_float(yf_info.get('fiftyTwoWeekLow')),
            'beta': _safe_float(yf_info.get('beta')),
            'summary': (yf_info.get('longBusinessSummary') or '')[:420],
        }
    except Exception:
        pass

    merged_meta = {**(metadata or {}), **{k: v for k, v in info.items() if v is not None}}

    news_items = []
    avg_sentiment = None
    if news_fetcher:
        try:
            news_payload = news_fetcher(symbol)
            news_items = news_payload.get('articles', [])
            avg_sentiment = news_payload.get('avg_sentiment')
        except Exception:
            pass

    analysis = score_growth_candidate(symbol, df, metadata=merged_meta, sentiment_score=avg_sentiment)

    # Slice display window by trading bar count (robust across holidays/clock offsets)
    bar_counts = {'1mo': 22, '3mo': 65, '6mo': 130, '1y': 252, '2y': 504}
    df_view = df.tail(bar_counts.get(period, 130))

    candles = []
    volumes = []
    sma50_series = []
    sma200_series = []
    rsi_series = []

    for ts, row in df_view.iterrows():
        date_str = ts.strftime('%Y-%m-%d')
        o = _safe_float(row.get('Open'), _safe_float(row.get('Close')))
        h = _safe_float(row.get('High'), o)
        l = _safe_float(row.get('Low'), o)
        c = _safe_float(row.get('Close'), o)
        v = int(_safe_float(row.get('Volume'), 0) or 0)
        if c is None:
            continue
        candles.append({'time': date_str, 'open': round(o, 2), 'high': round(h, 2), 'low': round(l, 2), 'close': round(c, 2)})
        volumes.append({'time': date_str, 'value': v, 'color': 'rgba(16, 185, 129, 0.35)' if c >= o else 'rgba(239, 68, 68, 0.35)'})

        s50 = _safe_float(ind['sma50'].loc[ts])
        if s50 is not None:
            sma50_series.append({'time': date_str, 'value': round(s50, 2)})
        s200 = _safe_float(ind['sma200'].loc[ts])
        if s200 is not None:
            sma200_series.append({'time': date_str, 'value': round(s200, 2)})
        rv = _safe_float(ind['rsi14'].loc[ts])
        if rv is not None:
            rsi_series.append({'time': date_str, 'value': round(rv, 1)})

    div_yield_pct = merged_meta.get('dividend_yield')
    if div_yield_pct is not None and div_yield_pct <= 1.0:
        div_yield_pct = round(div_yield_pct * 100.0, 2)
    elif div_yield_pct is not None:
        div_yield_pct = round(div_yield_pct, 2)

    payload = {
        'ticker': symbol,
        'period': period,
        'analysis': analysis,
        'fundamentals': {
            'company_name': merged_meta.get('company_name') or symbol,
            'sector': merged_meta.get('sector') or 'Unknown',
            'industry': merged_meta.get('industry') or '—',
            'market_cap': merged_meta.get('market_cap'),
            'pe_ratio': round(merged_meta['pe_ratio'], 2) if _safe_float(merged_meta.get('pe_ratio')) else None,
            'forward_pe': round(merged_meta['forward_pe'], 2) if _safe_float(merged_meta.get('forward_pe')) else None,
            'dividend_yield': div_yield_pct,
            'week_52_high': round(merged_meta['week_52_high'], 2) if _safe_float(merged_meta.get('week_52_high')) else None,
            'week_52_low': round(merged_meta['week_52_low'], 2) if _safe_float(merged_meta.get('week_52_low')) else None,
            'beta': round(merged_meta['beta'], 2) if _safe_float(merged_meta.get('beta')) else None,
            'summary': merged_meta.get('summary') or '',
        },
        'chart': {
            'candles': candles,
            'volumes': volumes,
            'sma50': sma50_series,
            'sma200': sma200_series,
            'rsi14': rsi_series,
        },
        'news': news_items,
    }
    cache_set(cache_key, payload, ttl=300)
    return payload
