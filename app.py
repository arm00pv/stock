import hmac
import os
import traceback
from datetime import datetime
import pytz
from dotenv import load_dotenv
from flask import Flask, abort, jsonify, render_template, request
from werkzeug.middleware.proxy_fix import ProxyFix

load_dotenv()

from alerts import (
    VALID_CHANNEL_TYPES,
    dispatch_alert,
    get_all_configured_channels,
    notify_daily_pick,
    notify_trade,
    send_custom_message,
    send_daily_digest,
)
from backtester import run_backtest
from broker import (
    cancel_order as alpaca_cancel_order,
    close_position as alpaca_close_position,
    get_account_overview as alpaca_get_overview,
    submit_order as alpaca_submit_order,
)
from cache import get as get_from_cache, set as set_in_cache
from database import (
    PORTFOLIOS,
    add_to_watchlist,
    create_alert_channel,
    delete_alert_channel,
    deposit_cash,
    execute_investment,
    execute_sell,
    get_aggregated_positions,
    get_db_backend,
    get_distinct_sectors,
    get_pick_history_with_performance,
    get_portfolio_holdings,
    get_portfolio_summary_detailed,
    get_recent_alert_logs,
    get_recent_job_runs,
    get_recently_picked_tickers,
    get_stock_metadata_map,
    get_strategy_performance_stats,
    get_tickers_by_category,
    get_todays_pick_for_category,
    get_watchlist,
    init_db,
    query_stocks,
    remove_from_watchlist,
    save_daily_pick,
    seed_starter_data_if_empty,
    toggle_alert_channel,
)
from enricher import run_enrichment
from jobs import get_active_job_names, launch_background_job
from performance_tracker import run_performance_check
from scoring import (
    get_batch_quotes,
    get_market_benchmarks,
    get_ticker_deep_dive,
    screen_candidates,
)
from scraper import run_scraper_pipeline
from sentiment_analyzer import (
    get_news_for_ticker,
    get_sentiment_for_tickers,
    run_sentiment_analysis,
)
from utils import is_market_open

app = Flask(__name__)

# --- Configuration ---
SCRAPER_API_KEY = os.environ.get('SCRAPER_API_KEY', 'your-super-secret-key')
app.wsgi_app = ProxyFix(app.wsgi_app, x_prefix=1)

# --- Constants ---
MAX_TICKERS_TO_SCREEN = 80

# --- Categories ---
CATEGORIES = {
    'hot_stock': {
        'db_categories': ['sp500', 'generic_stock', 'etf'],
        'display_name': 'Hot Momentum',
        'subtitle': 'Multi-factor trend, RSI & volume leaders',
        'mode': 'growth',
        'price_limit': None,
    },
    'penny_stock': {
        'db_categories': ['penny', 'generic_stock', 'etf'],
        'display_name': '$5 or Less',
        'subtitle': 'Low-priced momentum setups under $5',
        'mode': 'growth',
        'price_limit': 5.0,
    },
    'monthly_dividend': {
        'db_categories': ['monthly_dividend'],
        'display_name': 'Monthly Dividends',
        'subtitle': 'Yield quality, trend & stability ranked',
        'mode': 'dividend',
        'price_limit': None,
    },
    'high_yield_dividend': {
        'db_categories': ['high_yield'],
        'display_name': 'High-Yield Dividends',
        'subtitle': 'High income screened against yield traps',
        'mode': 'dividend',
        'price_limit': None,
    },
}

if os.environ.get('AUTO_INIT_DB', 'true').lower() != 'false':
    try:
        init_db()
        seed_starter_data_if_empty()
    except Exception as init_err:
        print(f"Startup DB init warning: {init_err}")


def _require_api_key():
    provided = request.headers.get('X-API-Key', '')
    if not provided or not hmac.compare_digest(provided, SCRAPER_API_KEY):
        abort(401)


def _select_candidate_universe(db_categories, price_limit=None, exclude_recent=True):
    """
    Uses SQL filtering & prioritization (S&P 500 + market cap + price cap)
    instead of random sampling.
    """
    rows = query_stocks(
        categories=db_categories,
        max_price=price_limit,
        limit=MAX_TICKERS_TO_SCREEN + 40,
    )
    tickers = [r['ticker'] for r in rows]
    meta_map = {r['ticker']: r for r in rows}

    if exclude_recent:
        recent = set()
        for cat in ('sp500', 'penny', 'monthly_dividend', 'high_yield', 'daily_investment_pick'):
            recent.update(get_recently_picked_tickers(cat, days=30))
        filtered = [t for t in tickers if t not in recent]
        if filtered:
            tickers = filtered

    return tickers[:MAX_TICKERS_TO_SCREEN], meta_map


def find_smart_candidate(category_key, top_n=5):
    """Runs the multi-factor scoring engine for a configured category."""
    details = CATEGORIES[category_key]
    tickers, meta_map = _select_candidate_universe(
        details['db_categories'],
        price_limit=details.get('price_limit'),
        exclude_recent=True,
    )
    if not tickers:
        return None, []

    ranked = screen_candidates(
        tickers=tickers,
        mode=details['mode'],
        metadata_map=meta_map,
        price_limit=details.get('price_limit'),
        sentiment_fetcher=get_sentiment_for_tickers,
        top_n=top_n,
    )
    if ranked:
        return ranked[0], ranked

    # Graceful fallback if market data is temporarily unreachable
    fallback_ticker = tickers[0]
    fallback = {
        'ticker': fallback_ticker,
        'composite_score': 50.0,
        'grade': 'C',
        'tier': 'Fallback',
        'price': meta_map.get(fallback_ticker, {}).get('last_price'),
        'sentiment': None,
        'signals': ['Fallback selection'],
        'breakdown': {},
    }
    return fallback, [fallback]


def find_best_candidate_from_all():
    tickers, meta_map = _select_candidate_universe(
        ['sp500', 'penny', 'etf', 'generic_stock', 'bond'],
        exclude_recent=True,
    )
    ranked = screen_candidates(
        tickers=tickers,
        mode='growth',
        metadata_map=meta_map,
        sentiment_fetcher=get_sentiment_for_tickers,
        top_n=3,
    )
    return ranked[0] if ranked else None


def get_daily_pick_response(category_key, force_rescan=False):
    details = CATEGORIES[category_key]
    db_category = details['db_categories'][0]
    try:
        todays_pick = None if force_rescan else get_todays_pick_for_category(db_category)
        top_candidates = get_from_cache(f"top_candidates:{category_key}") or []

        if todays_pick:
            stock_ticker = todays_pick['ticker']
            pick_payload = todays_pick
        else:
            best, top_candidates = find_smart_candidate(category_key, top_n=5)
            set_in_cache(f"top_candidates:{category_key}", top_candidates, ttl=1800)
            stock_ticker = best['ticker'] if best else None
            if best and stock_ticker:
                rationale = {
                    'grade': best.get('grade'),
                    'signals': best.get('signals', []),
                    'breakdown': best.get('breakdown', {}),
                    'rsi': best.get('rsi'),
                    'sma50': best.get('sma50'),
                    'sma200': best.get('sma200'),
                    'rel_volume': best.get('rel_volume'),
                    'dividend_yield': best.get('dividend_yield'),
                    'change_pct': best.get('change_pct'),
                    'sector': best.get('sector'),
                    'company_name': best.get('company_name'),
                }
                save_daily_pick(
                    db_category,
                    stock_ticker,
                    sentiment_score=best.get('sentiment'),
                    composite_score=best.get('composite_score'),
                    tier=best.get('tier'),
                    rationale=rationale,
                    entry_price=best.get('price'),
                )
                try:
                    notify_daily_pick(details['display_name'], best)
                except Exception as alert_err:
                    print(f"Daily pick alert dispatch warning: {alert_err}")
            pick_payload = get_todays_pick_for_category(db_category) or {
                'ticker': stock_ticker,
                'composite_score': best.get('composite_score') if best else None,
                'tier': best.get('tier') if best else None,
                'sentiment_score': best.get('sentiment') if best else None,
                'entry_price': best.get('price') if best else None,
                'rationale': None,
            }

        history = get_pick_history_with_performance(db_category, limit=40)
        return jsonify({
            'category_key': category_key,
            'display_name': details['display_name'],
            'subtitle': details['subtitle'],
            'ticker': stock_ticker or 'No suitable stock found today.',
            'pick': pick_payload,
            'top_candidates': top_candidates,
            'history': history,
        })
    except Exception as e:
        traceback.print_exc()
        return jsonify({'ticker': f'Error: {e}', 'error': str(e), 'history': []}), 500


# --- UI & Core Pick Endpoints ---
@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/market-overview')
def api_market_overview():
    ny_tz = pytz.timezone('America/New_York')
    now_et = datetime.now(ny_tz)
    try:
        market_open = is_market_open()
    except Exception:
        market_open = False

    benchmarks = get_market_benchmarks()
    return jsonify({
        'market_open': market_open,
        'server_time_et': now_et.strftime('%Y-%m-%d %H:%M:%S %Z'),
        'db_backend': get_db_backend(),
        'benchmarks': benchmarks,
        'categories': [
            {
                'key': k,
                'display_name': v['display_name'],
                'subtitle': v['subtitle'],
                'mode': v['mode'],
            }
            for k, v in CATEGORIES.items()
        ],
    })


@app.route('/api/hot-stock')
def api_hot_stock():
    return get_daily_pick_response('hot_stock')


@app.route('/api/penny-stock')
def api_penny_stock():
    return get_daily_pick_response('penny_stock')


@app.route('/api/monthly-dividend')
def api_monthly_dividend_stock():
    return get_daily_pick_response('monthly_dividend')


@app.route('/api/high-yield-dividend')
def api_high_yield_dividend_stock():
    return get_daily_pick_response('high_yield_dividend')


@app.route('/api/picks/<category_key>/rescan', methods=['POST'])
def api_rescan_category(category_key):
    if category_key not in CATEGORIES:
        return jsonify({'error': 'Invalid category key'}), 404
    return get_daily_pick_response(category_key, force_rescan=True)


# --- Interactive Screener & Stock Deep-Dive ---
@app.route('/api/screener')
def api_screener():
    category = request.args.get('category', '').strip()
    sector = request.args.get('sector', '').strip() or None
    search = request.args.get('search', '').strip() or None
    sp500_only = request.args.get('sp500_only', '').lower() in ('1', 'true', 'yes')
    mode = request.args.get('mode', 'growth').strip().lower()
    if mode not in ('growth', 'dividend'):
        mode = 'growth'

    max_price = request.args.get('max_price', '').strip()
    max_price_val = float(max_price) if max_price else None
    limit = min(int(request.args.get('limit', 25)), 50)

    db_categories = None
    if category and category in CATEGORIES:
        db_categories = CATEGORIES[category]['db_categories']
        if mode == 'growth' and CATEGORIES[category]['mode'] == 'dividend' and 'mode' not in request.args:
            mode = 'dividend'
        if max_price_val is None and CATEGORIES[category].get('price_limit'):
            max_price_val = CATEGORIES[category]['price_limit']
    elif category and category != 'all':
        db_categories = [category]

    cache_key = f"screener:{category}:{sector}:{search}:{sp500_only}:{mode}:{max_price_val}:{limit}"
    cached = get_from_cache(cache_key)
    if cached is not None:
        return jsonify(cached)

    rows = query_stocks(
        categories=db_categories,
        sector=sector,
        search=search,
        max_price=max_price_val,
        sp500_only=sp500_only,
        limit=max(limit * 2, 40),
    )
    tickers = [r['ticker'] for r in rows]
    meta_map = {r['ticker']: r for r in rows}

    scored = screen_candidates(
        tickers=tickers[:45],
        mode=mode,
        metadata_map=meta_map,
        price_limit=max_price_val,
        sentiment_fetcher=None,
        top_n=limit,
    )

    payload = {
        'mode': mode,
        'total_matched': len(rows),
        'results': scored,
        'sectors': get_distinct_sectors(),
    }
    set_in_cache(cache_key, payload, ttl=180)
    return jsonify(payload)


@app.route('/api/ticker/<symbol>')
def api_ticker_detail(symbol):
    clean_symbol = symbol.strip().upper()
    if not clean_symbol or len(clean_symbol) > 15:
        return jsonify({'error': 'Invalid ticker symbol'}), 400
    period = request.args.get('period', '6mo').strip()
    meta_map = get_stock_metadata_map([clean_symbol])
    payload = get_ticker_deep_dive(
        clean_symbol,
        period=period,
        metadata=meta_map.get(clean_symbol),
        news_fetcher=get_news_for_ticker,
    )
    if not payload:
        return jsonify({'error': f"Could not load market data for '{clean_symbol}'"}), 404
    return jsonify(payload)


# --- Portfolio & Paper Trading Desk ---
@app.route('/api/portfolio/<portfolio_name>')
def portfolio_data(portfolio_name):
    if portfolio_name not in PORTFOLIOS:
        return jsonify({'error': 'Invalid portfolio name'}), 404

    summary = get_portfolio_summary_detailed(portfolio_name)
    raw_transactions = get_portfolio_holdings(portfolio_name)
    positions = get_aggregated_positions(portfolio_name)

    all_tickers = list({p['ticker'] for p in positions} | {t['ticker'] for t in raw_transactions[:50]})
    quotes = get_batch_quotes(all_tickers, ttl=120) if all_tickers else {}
    meta_map = get_stock_metadata_map(all_tickers) if all_tickers else {}

    total_market_value = 0.0
    total_cost_basis = 0.0
    detailed_positions = []
    sector_totals = {}

    for pos in positions:
        ticker = pos['ticker']
        q = quotes.get(ticker, {})
        current_price = q.get('price') or pos['avg_price']
        current_value = pos['shares'] * current_price
        unrealized_pnl = current_value - pos['cost_basis']
        unrealized_pnl_pct = (unrealized_pnl / pos['cost_basis'] * 100.0) if pos['cost_basis'] > 0 else 0.0
        sector = (meta_map.get(ticker) or {}).get('sector') or 'Unclassified'

        total_market_value += current_value
        total_cost_basis += pos['cost_basis']
        sector_totals[sector] = sector_totals.get(sector, 0.0) + current_value

        # Check stop-loss / take-profit alert status
        risk_alert = None
        if pos.get('stop_loss') and current_price <= pos['stop_loss']:
            risk_alert = 'STOP_LOSS_HIT'
        elif pos.get('take_profit') and current_price >= pos['take_profit']:
            risk_alert = 'TAKE_PROFIT_HIT'

        detailed_positions.append({
            **pos,
            'sector': sector,
            'current_price': round(current_price, 2),
            'day_change_pct': q.get('change_pct', 0.0),
            'current_value': round(current_value, 2),
            'unrealized_pnl': round(unrealized_pnl, 2),
            'unrealized_pnl_pct': round(unrealized_pnl_pct, 2),
            'risk_alert': risk_alert,
        })

    for pos in detailed_positions:
        pos['weight_pct'] = round((pos['current_value'] / total_market_value * 100.0), 1) if total_market_value > 0 else 0.0

    detailed_positions.sort(key=lambda x: x['current_value'], reverse=True)

    sector_allocation = [
        {
            'sector': sec,
            'value': round(val, 2),
            'weight_pct': round((val / total_market_value * 100.0), 1) if total_market_value > 0 else 0.0,
        }
        for sec, val in sorted(sector_totals.items(), key=lambda kv: kv[1], reverse=True)
    ]

    # Legacy-compatible transaction list enriched with current price
    detailed_holdings = []
    for tx in raw_transactions[:100]:
        ticker = tx['ticker']
        q = quotes.get(ticker, {})
        cur_price = q.get('price') or tx['purchase_price']
        detailed_holdings.append({
            **tx,
            'current_price': round(cur_price, 2),
            'current_value': round(tx['shares'] * cur_price, 2),
        })

    cash_balance = summary['cash_balance']
    total_invested = summary['total_invested']
    realized_pnl = summary['realized_pnl']
    total_assets = cash_balance + total_market_value
    unrealized_pnl = total_market_value - total_cost_basis
    total_pnl = total_assets - total_invested
    total_pnl_pct = (total_pnl / total_invested * 100.0) if total_invested > 0 else 0.0

    return jsonify({
        'portfolio_name': portfolio_name,
        'cash_balance': round(cash_balance, 2),
        'total_invested': round(total_invested, 2),
        'current_market_value': round(total_market_value, 2),
        'total_assets': round(total_assets, 2),
        'unrealized_pnl': round(unrealized_pnl, 2),
        'realized_pnl': round(realized_pnl, 2),
        'total_pnl': round(total_pnl, 2),
        'total_pnl_pct': round(total_pnl_pct, 2),
        'positions': detailed_positions,
        'sector_allocation': sector_allocation,
        'holdings': detailed_holdings,
    })


@app.route('/api/portfolio/<portfolio_name>/trade', methods=['POST'])
def api_portfolio_trade(portfolio_name):
    """Interactive paper-trading desk order ticket (BUY, SELL, or DEPOSIT)."""
    if portfolio_name not in PORTFOLIOS:
        return jsonify({'status': 'error', 'message': 'Invalid portfolio name.'}), 404

    payload = request.get_json(silent=True) or {}
    action = str(payload.get('action', '')).strip().upper()

    try:
        if action == 'DEPOSIT':
            amount = float(payload.get('amount', 0))
            res = deposit_cash(portfolio_name, amount)
            return jsonify({'status': 'success', 'message': f"Deposited ${amount:.2f} into {portfolio_name}.", **res})

        ticker = str(payload.get('ticker', '')).strip().upper()
        if not ticker:
            return jsonify({'status': 'error', 'message': 'Ticker symbol is required.'}), 400

        price = payload.get('price')
        if price is not None and str(price).strip() != '':
            exec_price = float(price)
        else:
            q = get_batch_quotes([ticker], ttl=30).get(ticker, {})
            exec_price = q.get('price')

        if not exec_price or exec_price <= 0:
            return jsonify({'status': 'error', 'message': f"Could not resolve a live price for {ticker}."}), 400

        notes = (payload.get('notes') or '').strip()[:240] or None

        if action == 'BUY':
            amount = payload.get('amount')
            shares = payload.get('shares')
            if shares is not None and str(shares).strip() != '':
                shares_val = float(shares)
                amount_val = shares_val * exec_price
            elif amount is not None and str(amount).strip() != '':
                amount_val = float(amount)
                shares_val = amount_val / exec_price
            else:
                return jsonify({'status': 'error', 'message': 'Provide either dollar amount or shares.'}), 400

            if shares_val <= 0 or amount_val <= 0:
                return jsonify({'status': 'error', 'message': 'Order size must be positive.'}), 400

            use_cash = bool(payload.get('use_cash', False))
            stop_loss = float(payload['stop_loss']) if payload.get('stop_loss') not in (None, '') else None
            take_profit = float(payload['take_profit']) if payload.get('take_profit') not in (None, '') else None

            execute_investment(
                portfolio_name=portfolio_name,
                ticker=ticker,
                shares=shares_val,
                price=exec_price,
                investment_amount=amount_val,
                deposit_cash_first=not use_cash,
                stop_loss=stop_loss,
                take_profit=take_profit,
                notes=notes,
            )
            msg = f"Bought {shares_val:.4f} shares of {ticker} @ ${exec_price:.2f} (${amount_val:.2f})."
            try:
                notify_trade(portfolio_name, 'BUY', ticker, msg)
            except Exception:
                pass
            return jsonify({
                'status': 'success',
                'message': msg,
            })

        if action == 'SELL':
            shares = payload.get('shares')
            sell_all = bool(payload.get('sell_all', False))
            if sell_all:
                positions = {p['ticker']: p for p in get_aggregated_positions(portfolio_name)}
                pos = positions.get(ticker)
                if not pos:
                    return jsonify({'status': 'error', 'message': f"No open position in {ticker}."}), 400
                shares_val = pos['shares']
            else:
                shares_val = float(shares or 0)

            res = execute_sell(portfolio_name, ticker, shares_val, exec_price, notes=notes)
            msg = f"Sold {res['shares_sold']:.4f} shares of {ticker} @ ${exec_price:.2f} (Realized P&L: ${res['realized_pnl']:+.2f})."
            try:
                notify_trade(portfolio_name, 'SELL', ticker, msg)
            except Exception:
                pass
            return jsonify({
                'status': 'success',
                'message': msg,
                **res,
            })

        return jsonify({'status': 'error', 'message': "Action must be 'BUY', 'SELL', or 'DEPOSIT'."}), 400
    except ValueError as ve:
        return jsonify({'status': 'error', 'message': str(ve)}), 400
    except Exception as e:
        traceback.print_exc()
        return jsonify({'status': 'error', 'message': f'Order execution failed: {e}'}), 500


# --- Watchlist ---
@app.route('/api/watchlist', methods=['GET', 'POST'])
def api_watchlist():
    if request.method == 'POST':
        payload = request.get_json(silent=True) or {}
        ticker = str(payload.get('ticker', '')).strip().upper()
        if not ticker:
            return jsonify({'error': 'Ticker is required'}), 400
        notes = (payload.get('notes') or '').strip()[:240] or None
        target_price = float(payload['target_price']) if payload.get('target_price') not in (None, '') else None
        add_to_watchlist(ticker, notes=notes, target_price=target_price)
        return jsonify({'status': 'success', 'ticker': ticker}), 201

    items = get_watchlist()
    tickers = [i['ticker'] for i in items]
    quotes = get_batch_quotes(tickers, ttl=120) if tickers else {}
    enriched = []
    for item in items:
        q = quotes.get(item['ticker'], {})
        enriched.append({
            **item,
            'price': q.get('price'),
            'change': q.get('change', 0.0),
            'change_pct': q.get('change_pct', 0.0),
        })
    return jsonify({'items': enriched})


@app.route('/api/watchlist/<symbol>', methods=['DELETE'])
def api_watchlist_delete(symbol):
    remove_from_watchlist(symbol)
    return jsonify({'status': 'success', 'ticker': symbol.upper()})


# --- Strategy Backtester ---
@app.route('/api/backtest', methods=['POST'])
def api_run_backtest():
    payload = request.get_json(silent=True) or {}
    category = str(payload.get('category', 'hot_stock')).strip()
    custom_tickers = str(payload.get('tickers', '')).strip()
    mode = str(payload.get('mode', 'growth')).strip().lower()
    if mode not in ('growth', 'dividend'):
        mode = 'growth'

    if custom_tickers:
        tickers = [t.strip().upper() for t in custom_tickers.split(',') if t.strip()][:30]
    elif category in CATEGORIES:
        rows = query_stocks(categories=CATEGORIES[category]['db_categories'], limit=25)
        tickers = [r['ticker'] for r in rows]
        if 'mode' not in payload:
            mode = CATEGORIES[category]['mode']
    else:
        rows = query_stocks(limit=25)
        tickers = [r['ticker'] for r in rows]

    try:
        result = run_backtest(
            tickers=tickers,
            mode=mode,
            lookback_days=int(payload.get('lookback_days', 252)),
            rebalance_days=int(payload.get('rebalance_days', 10)),
            top_k=int(payload.get('top_k', 3)),
            initial_capital=float(payload.get('initial_capital', 10000.0)),
            min_score=float(payload.get('min_score', 60.0)),
            stop_loss_pct=payload.get('stop_loss_pct'),
            take_profit_pct=payload.get('take_profit_pct'),
            benchmark=str(payload.get('benchmark', 'SPY')).strip().upper() or 'SPY',
        )
        return jsonify(result)
    except ValueError as ve:
        return jsonify({'error': str(ve)}), 400
    except Exception as e:
        traceback.print_exc()
        return jsonify({'error': f'Backtest failed: {e}'}), 500


# --- Signal Alerts (Discord / Telegram / Webhook) ---
@app.route('/api/alerts', methods=['GET'])
def api_alerts_overview():
    return jsonify({
        'channels': get_all_configured_channels(masked=True),
        'logs': get_recent_alert_logs(limit=40),
    })


@app.route('/api/alerts/channels', methods=['POST'])
def api_alerts_create_channel():
    payload = request.get_json(silent=True) or {}
    name = str(payload.get('name', '')).strip()
    channel_type = str(payload.get('channel_type', '')).strip().lower()
    target_url = str(payload.get('target_url', '')).strip()
    chat_id = str(payload.get('chat_id', '')).strip() or None
    events = payload.get('events') or ['daily_pick', 'sell_flag', 'trade']
    min_score = float(payload.get('min_score', 65))

    if not name:
        return jsonify({'error': 'Channel name is required.'}), 400
    if channel_type not in VALID_CHANNEL_TYPES:
        return jsonify({'error': f"Channel type must be one of: {', '.join(VALID_CHANNEL_TYPES)}."}), 400
    if not target_url:
        return jsonify({'error': 'Webhook URL or Telegram bot token is required.'}), 400
    if channel_type == 'telegram' and not chat_id:
        return jsonify({'error': 'Telegram chat_id is required.'}), 400

    cid = create_alert_channel(
        name=name,
        channel_type=channel_type,
        target_url=target_url,
        chat_id=chat_id,
        events=events,
        min_score=min_score,
        enabled=True,
    )
    return jsonify({'status': 'success', 'id': cid, 'message': f"Saved alert channel '{name}'."}), 201


@app.route('/api/alerts/channels/<int:channel_id>', methods=['PATCH', 'DELETE'])
def api_alerts_modify_channel(channel_id):
    if request.method == 'DELETE':
        delete_alert_channel(channel_id)
        return jsonify({'status': 'success', 'message': 'Alert channel deleted.'})
    payload = request.get_json(silent=True) or {}
    toggle_alert_channel(channel_id, bool(payload.get('enabled', True)))
    return jsonify({'status': 'success', 'message': 'Alert channel updated.'})


@app.route('/api/alerts/test', methods=['POST'])
def api_alerts_test():
    payload = request.get_json(silent=True) or {}
    channel_id = payload.get('channel_id')
    results = dispatch_alert(
        event_type='test',
        title='Apex Desk Test Signal',
        body='Signal routing is connected and ready for daily picks, digests, sell flags, and trade executions.',
        ticker='SPY',
        severity='info',
        fields=[('Status', 'Operational'), ('Environment', get_db_backend().upper())],
        channel_id=channel_id,
    )
    return jsonify({'status': 'success', 'results': results})


def _build_and_send_daily_digest(channel_id=None, compute_missing=False):
    benchmarks = get_market_benchmarks()
    picks_by_category = []

    for cat_key, details in CATEGORIES.items():
        db_category = details['db_categories'][0]
        pick = get_todays_pick_for_category(db_category)
        if not pick and compute_missing:
            best, _ = find_smart_candidate(cat_key, top_n=3)
            if best and best.get('ticker'):
                rationale = {
                    'grade': best.get('grade'),
                    'signals': best.get('signals', []),
                    'breakdown': best.get('breakdown', {}),
                }
                save_daily_pick(
                    db_category,
                    best['ticker'],
                    sentiment_score=best.get('sentiment'),
                    composite_score=best.get('composite_score'),
                    tier=best.get('tier'),
                    rationale=rationale,
                    entry_price=best.get('price'),
                )
                pick = get_todays_pick_for_category(db_category)

        rationale = (pick.get('rationale') or {}) if pick else {}
        picks_by_category.append({
            'category': cat_key,
            'display_name': details['display_name'],
            'ticker': pick.get('ticker') if pick else None,
            'composite_score': pick.get('composite_score') if pick else None,
            'grade': rationale.get('grade') if pick else None,
            'tier': pick.get('tier') if pick else None,
            'entry_price': pick.get('entry_price') if pick else None,
            'signals': rationale.get('signals', []) if pick else [],
        })

    portfolio_summaries = []
    flagged_tickers = set()
    all_open_tickers = set()
    portfolio_positions = {}

    for p_name in PORTFOLIOS:
        pos_list = get_aggregated_positions(p_name)
        portfolio_positions[p_name] = pos_list
        for pos in pos_list:
            all_open_tickers.add(pos['ticker'])
            if pos.get('sell_flag'):
                flagged_tickers.add(pos['ticker'])

    quotes = get_batch_quotes(list(all_open_tickers), ttl=120) if all_open_tickers else {}
    for p_name in PORTFOLIOS:
        s = get_portfolio_summary_detailed(p_name)
        mkt_val = 0.0
        for pos in portfolio_positions[p_name]:
            cur = quotes.get(pos['ticker'], {}).get('price') or pos['avg_price']
            mkt_val += pos['shares'] * cur
            if pos.get('stop_loss') and cur <= pos['stop_loss']:
                flagged_tickers.add(f"{pos['ticker']} (SL)")
            elif pos.get('take_profit') and cur >= pos['take_profit']:
                flagged_tickers.add(f"{pos['ticker']} (TP)")
        total_assets = s['cash_balance'] + mkt_val
        total_pnl = total_assets - s['total_invested']
        total_pnl_pct = (total_pnl / s['total_invested'] * 100.0) if s['total_invested'] > 0 else 0.0
        portfolio_summaries.append({
            'portfolio_name': p_name,
            'total_invested': round(s['total_invested'], 2),
            'total_assets': round(total_assets, 2),
            'total_pnl': round(total_pnl, 2),
            'total_pnl_pct': round(total_pnl_pct, 2),
        })

    results = send_daily_digest(
        benchmarks=benchmarks,
        picks_by_category=picks_by_category,
        portfolio_summaries=portfolio_summaries,
        flagged_tickers=sorted(flagged_tickers),
        channel_id=channel_id,
    )
    sent_count = sum(1 for r in results if r.get('status') == 'sent')
    return {
        'results': results,
        'sent_count': sent_count,
        'summary': f"Daily digest dispatched ({sent_count}/{len(results)} channel(s) sent).",
    }


@app.route('/api/alerts/digest', methods=['POST'])
def api_alerts_digest():
    payload = request.get_json(silent=True) or {}
    channel_id = payload.get('channel_id')
    compute_missing = bool(payload.get('compute_missing', False))
    try:
        res = _build_and_send_daily_digest(channel_id=channel_id, compute_missing=compute_missing)
        return jsonify({'status': 'success', **res})
    except Exception as e:
        traceback.print_exc()
        return jsonify({'status': 'error', 'message': f'Failed to send daily digest: {e}'}), 500


@app.route('/api/alerts/send', methods=['POST'])
def api_alerts_send_custom():
    payload = request.get_json(silent=True) or {}
    try:
        results = send_custom_message(
            title=payload.get('title') or 'Apex Desk Update',
            body=payload.get('message') or payload.get('body') or '',
            severity=payload.get('severity', 'info'),
            ticker=payload.get('ticker'),
            channel_id=payload.get('channel_id'),
        )
        sent_count = sum(1 for r in results if r.get('status') == 'sent')
        return jsonify({
            'status': 'success',
            'results': results,
            'message': f"Sent custom message to {sent_count}/{len(results)} channel(s)." if results else "No enabled alert channels configured.",
        })
    except ValueError as ve:
        return jsonify({'status': 'error', 'message': str(ve)}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': f'Failed to send message: {e}'}), 500


# --- Alpaca Paper / Live Broker Integration ---
@app.route('/api/broker/alpaca', methods=['GET'])
def api_alpaca_overview():
    try:
        return jsonify(alpaca_get_overview())
    except Exception as e:
        return jsonify({'configured': True, 'error': str(e), 'account': None, 'positions': [], 'orders': []}), 502


@app.route('/api/broker/alpaca/order', methods=['POST'])
def api_alpaca_order():
    payload = request.get_json(silent=True) or {}
    try:
        order = alpaca_submit_order(
            symbol=payload.get('symbol'),
            side=payload.get('side', 'buy'),
            notional=payload.get('notional'),
            qty=payload.get('qty'),
            order_type=payload.get('order_type', 'market'),
            time_in_force=payload.get('time_in_force', 'day'),
            limit_price=payload.get('limit_price'),
            stop_loss=payload.get('stop_loss'),
            take_profit=payload.get('take_profit'),
        )
        msg = f"Alpaca {order['side']} order submitted for {order['symbol']} ({order['status']})."
        try:
            notify_trade('alpaca_broker', order['side'], order['symbol'], msg)
        except Exception:
            pass
        return jsonify({'status': 'success', 'message': msg, 'order': order}), 201
    except ValueError as ve:
        return jsonify({'status': 'error', 'message': str(ve)}), 400
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 502


@app.route('/api/broker/alpaca/order/<order_id>', methods=['DELETE'])
def api_alpaca_cancel_order(order_id):
    try:
        res = alpaca_cancel_order(order_id)
        return jsonify({'status': 'success', 'message': 'Order cancelled.', **res})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 502


@app.route('/api/broker/alpaca/position/<symbol>', methods=['DELETE'])
def api_alpaca_close_position(symbol):
    try:
        res = alpaca_close_position(symbol)
        return jsonify({'status': 'success', 'message': f"Closing Alpaca position in {symbol.upper()}.", **res})
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 502


# --- Analytics & Jobs ---
@app.route('/api/analytics/performance')
def api_analytics_performance():
    return jsonify(get_strategy_performance_stats())


@app.route('/api/jobs', methods=['GET'])
def api_jobs_status():
    return jsonify({
        'active_jobs': get_active_job_names(),
        'recent_runs': get_recent_job_runs(limit=25),
        'db_backend': get_db_backend(),
    })


# --- Protected Automation Endpoints (n8n / cron) ---
@app.route('/api/trigger-investment/<portfolio_name>', methods=['POST'])
def trigger_investment(portfolio_name):
    _require_api_key()
    try:
        investment_amount = float((request.get_json(silent=True) or {}).get('amount', 5.00))
        if portfolio_name == 'daily_investment':
            if not is_market_open():
                return jsonify({'status': 'success', 'message': 'Market is closed today. No investment made.'})
            result = find_best_candidate_from_all()
            if result and result.get('ticker'):
                save_daily_pick(
                    'daily_investment_pick',
                    result['ticker'],
                    sentiment_score=result.get('sentiment'),
                    composite_score=result.get('composite_score'),
                    tier=result.get('tier'),
                    rationale={'signals': result.get('signals', []), 'breakdown': result.get('breakdown', {})},
                    entry_price=result.get('price'),
                )
        elif portfolio_name == 'main':
            result, _ = find_smart_candidate('hot_stock', top_n=3)
        elif portfolio_name == 'monthly_dividend':
            result, _ = find_smart_candidate('monthly_dividend', top_n=3)
        elif portfolio_name == 'high_yield_investment':
            result, _ = find_smart_candidate('high_yield_dividend', top_n=3)
        else:
            return jsonify({'status': 'error', 'message': 'Invalid portfolio name.'}), 404

        candidate_ticker = result.get('ticker') if result else None
        if not candidate_ticker:
            return jsonify({'status': 'error', 'message': f'No suitable stock found for {portfolio_name} portfolio investment.'})

        price = result.get('price')
        if not price or price <= 0:
            price = get_batch_quotes([candidate_ticker], ttl=30).get(candidate_ticker, {}).get('price')
        if not price or price <= 0:
            raise ValueError(f"Invalid price ('{price}') for {candidate_ticker}")

        shares_to_buy = investment_amount / price
        execute_investment(portfolio_name, candidate_ticker, shares_to_buy, price, investment_amount)
        msg = f"Successfully invested ${investment_amount:.2f} in {candidate_ticker} @ ${price:.2f} ({shares_to_buy:.4f} sh) for '{portfolio_name}' portfolio."
        try:
            notify_trade(portfolio_name, 'BUY', candidate_ticker, msg)
        except Exception as alert_err:
            print(f"Auto-investment alert dispatch warning: {alert_err}")
        return jsonify({
            'status': 'success',
            'ticker': candidate_ticker,
            'price': price,
            'shares': shares_to_buy,
            'message': msg,
        })
    except Exception as e:
        traceback.print_exc()
        return jsonify({'status': 'error', 'message': f'An unexpected server error occurred: {e}'}), 500


@app.route('/api/run-scraper', methods=['POST'])
def run_scraper_api():
    _require_api_key()
    res = launch_background_job('scraper', run_scraper_pipeline)
    code = 202 if res['started'] else 200
    return jsonify({'status': 'success', **res}), code


@app.route('/api/run-sentiment-analysis', methods=['POST'])
def run_sentiment_analysis_api():
    _require_api_key()
    res = launch_background_job('sentiment_analysis', run_sentiment_analysis)
    code = 202 if res['started'] else 200
    return jsonify({'status': 'success', **res}), code


@app.route('/api/run-enrichment', methods=['POST'])
def run_enrichment_api():
    _require_api_key()
    batch_limit = int((request.get_json(silent=True) or {}).get('batch_limit', 40))
    res = launch_background_job('enrichment', run_enrichment, batch_limit=batch_limit)
    code = 202 if res['started'] else 200
    return jsonify({'status': 'success', **res}), code


@app.route('/api/run-performance-tracker', methods=['POST'])
def run_performance_tracker_api():
    _require_api_key()
    res = launch_background_job('performance_tracker', run_performance_check)
    code = 202 if res['started'] else 200
    return jsonify({'status': 'success', **res}), code


@app.route('/api/run-discord-digest', methods=['POST'])
def run_discord_digest_api():
    _require_api_key()
    compute_missing = bool((request.get_json(silent=True) or {}).get('compute_missing', True))
    res = launch_background_job(
        'discord_digest',
        lambda: _build_and_send_daily_digest(compute_missing=compute_missing)['summary'],
    )
    code = 202 if res['started'] else 200
    return jsonify({'status': 'success', **res}), code


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5001))
    app.run(host='0.0.0.0', port=port, debug=os.environ.get('FLASK_DEBUG', 'false').lower() == 'true')
