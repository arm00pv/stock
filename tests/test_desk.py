import os
import sys
import tempfile
from datetime import datetime, timedelta
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def isolated_env(monkeypatch, tmp_path):
    db_file = str(tmp_path / "test_stocks.db")
    monkeypatch.setenv("DB_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_DB_PATH", db_file)
    monkeypatch.setenv("SCRAPER_API_KEY", "test-secret-key")
    monkeypatch.setenv("AUTO_INIT_DB", "false")

    import cache
    import database
    cache.flush()
    database.init_db()
    database.seed_starter_data_if_empty()
    return db_file


def _make_synthetic_ohlcv(start_price=100.0, trend=0.002, days=260, volume=1_500_000):
    dates = pd.bdate_range(end=datetime.now(), periods=days)
    rng = np.random.default_rng(42)
    returns = trend + rng.normal(0, 0.008, size=days)
    closes = start_price * np.cumprod(1 + returns)
    opens = closes * (1 - 0.002)
    highs = np.maximum(opens, closes) * 1.008
    lows = np.minimum(opens, closes) * 0.992
    vols = np.full(days, volume, dtype=float)
    vols[-10:] = volume * 1.6  # volume expansion
    return pd.DataFrame(
        {'Open': opens, 'High': highs, 'Low': lows, 'Close': closes, 'Volume': vols},
        index=dates,
    )


def test_growth_and_dividend_scoring():
    import scoring

    bull_df = _make_synthetic_ohlcv(start_price=80.0, trend=0.0025, days=260)
    res = scoring.score_growth_candidate(
        'NVDA',
        bull_df,
        metadata={'is_sp500': True, 'market_cap': 2e12, 'pe_ratio': 30.0, 'sector': 'Technology'},
        sentiment_score=0.45,
    )
    assert res is not None
    assert 0 <= res['composite_score'] <= 100
    assert res['composite_score'] >= 65
    assert res['grade'] in ('A+', 'A', 'B+')
    assert 'breakdown' in res and 'trend' in res['breakdown']
    assert len(res['signals']) >= 1

    # Price limit enforcement
    assert scoring.score_growth_candidate('NVDA', bull_df, price_limit=5.0) is None

    # Dividend scoring rewards sweet-spot yield and flags yield trap
    div_df = _make_synthetic_ohlcv(start_price=55.0, trend=0.0006, days=260)
    healthy = scoring.score_dividend_candidate('O', div_df, metadata={'dividend_yield': 0.055, 'payout_ratio': 0.72})
    trap = scoring.score_dividend_candidate('TRAP', div_df, metadata={'dividend_yield': 0.19, 'payout_ratio': 1.45})
    assert healthy is not None and trap is not None
    assert healthy['composite_score'] > trap['composite_score']


def test_extract_ticker_df_single_and_multi():
    import scoring

    df = _make_synthetic_ohlcv(days=40)
    # Single-ticker flat DataFrame
    single_out = scoring.extract_ticker_df(df, 'AAPL', single_ticker=True)
    assert len(single_out) == len(df)

    # Multi-ticker MultiIndex DataFrame
    multi = pd.concat({'AAPL': df, 'MSFT': df * 2}, axis=1)
    multi_out = scoring.extract_ticker_df(multi, 'MSFT', single_ticker=False)
    assert len(multi_out) == len(df)
    assert pytest.approx(multi_out['Close'].iloc[-1]) == df['Close'].iloc[-1] * 2


def test_portfolio_buy_sell_positions_and_pnl(isolated_env):
    import database

    database.deposit_cash('main', 100.0)
    database.execute_investment('main', 'AAPL', 2.0, 20.0, 40.0, deposit_cash_first=False, stop_loss=18.0, take_profit=30.0, notes='Test entry')
    database.execute_investment('main', 'AAPL', 2.0, 30.0, 60.0, deposit_cash_first=False)

    positions = database.get_aggregated_positions('main')
    assert len(positions) == 1
    assert positions[0]['ticker'] == 'AAPL'
    assert pytest.approx(positions[0]['shares']) == 4.0
    assert pytest.approx(positions[0]['avg_price']) == 25.0  # (40 + 60) / 4

    # Sell half at $35 -> +$20 realized P&L
    sell_res = database.execute_sell('main', 'AAPL', 2.0, 35.0, notes='Trim profits')
    assert pytest.approx(sell_res['realized_pnl']) == 20.0
    assert pytest.approx(sell_res['cash_balance']) == 70.0

    summary = database.get_portfolio_summary_detailed('main')
    assert pytest.approx(summary['realized_pnl']) == 20.0
    assert pytest.approx(summary['cash_balance']) == 70.0

    positions_after = database.get_aggregated_positions('main')
    assert pytest.approx(positions_after[0]['shares']) == 2.0
    assert pytest.approx(positions_after[0]['avg_price']) == 25.0


def test_api_security_and_trading_endpoints(isolated_env, monkeypatch):
    import app as app_module

    monkeypatch.setattr(app_module, 'SCRAPER_API_KEY', 'test-secret-key')
    monkeypatch.setattr(app_module, 'get_batch_quotes', lambda tickers, ttl=120: {
        t: {'ticker': t, 'price': 150.0, 'prev_close': 148.0, 'change': 2.0, 'change_pct': 1.35, 'volume': 500000}
        for t in tickers
    })

    client = app_module.app.test_client()

    # Home page renders
    resp = client.get('/')
    assert resp.status_code == 200
    assert b'APEX DESK' in resp.data

    # trigger-investment MUST require X-API-Key
    unauth = client.post('/api/trigger-investment/main')
    assert unauth.status_code == 401

    # run-performance-tracker MUST exist and require X-API-Key
    assert client.post('/api/run-performance-tracker').status_code == 401

    # Paper trading Buy -> Portfolio Valuation -> Sell flow
    buy_resp = client.post('/api/portfolio/main/trade', json={'action': 'BUY', 'ticker': 'NVDA', 'amount': 75.0, 'notes': 'Desk test'})
    assert buy_resp.status_code == 200
    assert buy_resp.get_json()['status'] == 'success'

    port_resp = client.get('/api/portfolio/main')
    assert port_resp.status_code == 200
    pdata = port_resp.get_json()
    assert len(pdata['positions']) == 1
    assert pdata['positions'][0]['ticker'] == 'NVDA'
    assert pytest.approx(pdata['current_market_value']) == 75.0

    sell_resp = client.post('/api/portfolio/main/trade', json={'action': 'SELL', 'ticker': 'NVDA', 'sell_all': True})
    assert sell_resp.status_code == 200
    assert sell_resp.get_json()['status'] == 'success'

    # Watchlist CRUD
    add_w = client.post('/api/watchlist', json={'ticker': 'AMD', 'notes': 'Momentum watch'})
    assert add_w.status_code == 201
    list_w = client.get('/api/watchlist').get_json()['items']
    assert any(i['ticker'] == 'AMD' for i in list_w)
    del_w = client.delete('/api/watchlist/AMD')
    assert del_w.status_code == 200


def test_performance_tracker_timezone_handling(monkeypatch):
    import performance_tracker

    df = _make_synthetic_ohlcv(start_price=100.0, trend=0.005, days=30)
    df.index = df.index.tz_localize('America/New_York')

    class FakeTicker:
        def history(self, start=None, end=None, auto_adjust=False):
            return df

    monkeypatch.setattr(performance_tracker.yf, 'Ticker', lambda sym: FakeTicker())
    start_d = df.index[5].date()
    end_d = df.index[20].date()
    perf = performance_tracker.calculate_performance('AAPL', start_d, end_d)
    assert perf is not None
    expected = round(((df['Close'].iloc[20] - df['Close'].iloc[5]) / df['Close'].iloc[5]) * 100.0, 2)
    assert perf == expected
