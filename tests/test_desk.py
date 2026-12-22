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


def test_walk_forward_backtester_and_metrics():
    import backtester

    frames = {
        'NVDA': _make_synthetic_ohlcv(start_price=100.0, trend=0.003, days=260, volume=2_000_000),
        'AAPL': _make_synthetic_ohlcv(start_price=150.0, trend=0.001, days=260, volume=1_500_000),
        'LAGG': _make_synthetic_ohlcv(start_price=80.0, trend=-0.002, days=260, volume=800_000),
        'SPY': _make_synthetic_ohlcv(start_price=500.0, trend=0.0008, days=260, volume=5_000_000),
    }

    result = backtester.run_backtest(
        tickers=['NVDA', 'AAPL', 'LAGG'],
        mode='growth',
        lookback_days=140,
        rebalance_days=10,
        top_k=2,
        initial_capital=10000.0,
        min_score=50.0,
        stop_loss_pct=8,
        take_profit_pct=25,
        benchmark='SPY',
        frames_override=frames,
    )

    m = result['metrics']
    assert len(result['equity_curve']) == result['config']['lookback_days']
    assert m['final_equity'] > 0
    assert m['total_trades'] >= 1
    assert m['max_drawdown_pct'] <= 0.0
    assert 'alpha_pct' in m and 'sharpe_ratio' in m and 'win_rate_pct' in m


def test_alerts_channels_masking_and_dispatch(isolated_env, monkeypatch):
    import alerts
    import app as app_module

    sent_calls = []

    class FakeResp:
        def raise_for_status(self):
            return None

    def fake_post(url, json=None, timeout=10):
        sent_calls.append((url, json))
        return FakeResp()

    monkeypatch.setattr(alerts.requests, 'post', fake_post)
    client = app_module.app.test_client()

    # Create Discord channel
    r = client.post('/api/alerts/channels', json={
        'name': 'Desk Discord',
        'channel_type': 'discord',
        'target_url': 'https://discord.com/api/webhooks/1234567890/secret-token-xyz',
        'events': ['daily_pick', 'sell_flag', 'trade'],
        'min_score': 70,
    })
    assert r.status_code == 201
    cid = r.get_json()['id']

    # Verify secrets are masked on GET
    overview = client.get('/api/alerts').get_json()
    assert len(overview['channels']) == 1
    assert overview['channels'][0]['target_url'] == ''
    assert 'secret-token' not in overview['channels'][0]['target_preview']

    # Low-score pick should NOT fire when min_score=70
    low = alerts.notify_daily_pick('Hot Momentum', {'ticker': 'LOW', 'composite_score': 55.0, 'grade': 'B', 'price': 10.0})
    assert low == []

    # High-score pick SHOULD fire and log
    high = alerts.notify_daily_pick('Hot Momentum', {'ticker': 'NVDA', 'composite_score': 82.0, 'grade': 'A', 'price': 140.0})
    assert len(high) == 1 and high[0]['status'] == 'sent'
    assert len(sent_calls) == 1
    assert 'embeds' in sent_calls[0][1]

    # Test signal route + toggle + delete
    test_r = client.post('/api/alerts/test', json={'channel_id': cid})
    assert test_r.status_code == 200
    assert test_r.get_json()['results'][0]['status'] == 'sent'

    assert client.patch(f'/api/alerts/channels/{cid}', json={'enabled': False}).status_code == 200
    assert client.delete(f'/api/alerts/channels/{cid}').status_code == 200


def test_alpaca_broker_unconfigured_and_mocked_order(isolated_env, monkeypatch):
    import app as app_module
    import broker

    monkeypatch.delenv('ALPACA_API_KEY', raising=False)
    monkeypatch.delenv('ALPACA_SECRET_KEY', raising=False)
    client = app_module.app.test_client()

    # Unconfigured state returns clean guidance
    unconf = client.get('/api/broker/alpaca')
    assert unconf.status_code == 200
    assert unconf.get_json()['configured'] is False
    assert unconf.get_json()['mode'] == 'paper'

    # Configure mock Alpaca credentials & responses
    monkeypatch.setenv('ALPACA_API_KEY', 'PK_TEST_KEY')
    monkeypatch.setenv('ALPACA_SECRET_KEY', 'SK_TEST_SECRET')
    monkeypatch.setenv('ALPACA_PAPER', 'true')

    def fake_request(method, path, params=None, json_body=None):
        if method == 'GET' and path == '/v2/account':
            return {'account_number': 'PA1234', 'status': 'ACTIVE', 'equity': '100500.00', 'last_equity': '100000.00', 'cash': '50000.00', 'buying_power': '100000.00'}
        if method == 'GET' and path == '/v2/positions':
            return [{'symbol': 'AAPL', 'qty': '2', 'avg_entry_price': '200', 'current_price': '210', 'market_value': '420', 'unrealized_pl': '20', 'unrealized_plpc': '0.05'}]
        if method == 'GET' and path == '/v2/orders':
            return []
        if method == 'POST' and path == '/v2/orders':
            assert json_body['symbol'] == 'MSFT'
            assert json_body['notional'] == '50.0'
            return {'id': 'ord-123', 'symbol': 'MSFT', 'side': 'buy', 'status': 'accepted', 'type': 'market', 'notional': '50.0'}
        if method == 'DELETE' and path == '/v2/orders/ord-123':
            return {}
        return {}

    monkeypatch.setattr(broker, '_request', fake_request)

    ov = client.get('/api/broker/alpaca').get_json()
    assert ov['configured'] is True
    assert ov['account']['equity'] == 100500.0
    assert len(ov['positions']) == 1

    ord_r = client.post('/api/broker/alpaca/order', json={'symbol': 'MSFT', 'side': 'buy', 'notional': 50})
    assert ord_r.status_code == 201
    assert ord_r.get_json()['order']['id'] == 'ord-123'

    # Bracket order with notional must be rejected cleanly with 400
    bad_bracket = client.post('/api/broker/alpaca/order', json={'symbol': 'MSFT', 'side': 'buy', 'notional': 50, 'stop_loss': 400, 'take_profit': 500})
    assert bad_bracket.status_code == 400

    cancel_r = client.delete('/api/broker/alpaca/order/ord-123')
    assert cancel_r.status_code == 200


def test_discord_digest_custom_message_and_cron_auth(isolated_env, monkeypatch):
    import alerts
    import app as app_module
    import database

    monkeypatch.setattr(app_module, 'SCRAPER_API_KEY', 'test-secret-key')
    monkeypatch.setenv('DISCORD_WEBHOOK_URL', 'https://discord.com/api/webhooks/999/test-discord-hook')
    monkeypatch.setattr(app_module, 'get_market_benchmarks', lambda: [
        {'symbol': 'SPY', 'price': 600.0, 'change_pct': 0.85},
        {'symbol': 'QQQ', 'price': 520.0, 'change_pct': 1.12},
    ])
    monkeypatch.setattr(app_module, 'get_batch_quotes', lambda tickers, ttl=120: {
        t: {'ticker': t, 'price': 150.0, 'change_pct': 1.5} for t in tickers
    })

    database.save_daily_pick(
        'sp500',
        'NVDA',
        sentiment_score=0.5,
        composite_score=84.5,
        tier='High Conviction',
        rationale={'grade': 'A', 'signals': ['Golden Cross', 'RSI 58 Sweet Spot']},
        entry_price=145.0,
    )

    sent_payloads = []

    class FakeResp:
        def raise_for_status(self):
            return None

    def fake_post(url, json=None, timeout=10):
        sent_payloads.append((url, json))
        return FakeResp()

    monkeypatch.setattr(alerts.requests, 'post', fake_post)
    client = app_module.app.test_client()

    # 1. On-demand Daily Digest to Discord
    dig_r = client.post('/api/alerts/digest', json={'compute_missing': False})
    assert dig_r.status_code == 200
    dig_json = dig_r.get_json()
    assert dig_json['sent_count'] == 1
    assert sent_payloads[0][1]['username'] == 'Apex Desk'
    embed = sent_payloads[0][1]['embeds'][0]
    assert 'Daily Digest' in embed['title']
    assert 'SPY' in embed['description']
    assert any('NVDA' in f['value'] for f in embed['fields'])

    # 2. Custom broadcast message to Discord
    msg_r = client.post('/api/alerts/send', json={
        'title': 'Breakout Watch',
        'ticker': 'AAPL',
        'message': 'Watching volume above SMA50.',
        'severity': 'bull',
    })
    assert msg_r.status_code == 200
    assert sent_payloads[1][1]['embeds'][0]['url'] == 'https://finance.yahoo.com/quote/AAPL'

    # 3. Protected cron route enforces X-API-Key
    assert client.post('/api/run-discord-digest').status_code == 401
    cron_ok = client.post('/api/run-discord-digest', headers={'X-API-Key': 'test-secret-key'}, json={'compute_missing': False})
    assert cron_ok.status_code in (200, 202)


