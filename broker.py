import os
import requests
from dotenv import load_dotenv

load_dotenv()

PAPER_BASE_URL = 'https://paper-api.alpaca.markets'
LIVE_BASE_URL = 'https://api.alpaca.markets'


def _get_config():
    api_key = os.environ.get('ALPACA_API_KEY', '').strip()
    secret_key = os.environ.get('ALPACA_SECRET_KEY', '').strip()
    paper_flag = os.environ.get('ALPACA_PAPER', 'true').strip().lower() != 'false'
    explicit_url = os.environ.get('ALPACA_BASE_URL', '').strip().rstrip('/')
    base_url = explicit_url or (PAPER_BASE_URL if paper_flag else LIVE_BASE_URL)
    mode = 'paper' if 'paper-api' in base_url or paper_flag else 'live'
    return {
        'api_key': api_key,
        'secret_key': secret_key,
        'base_url': base_url,
        'mode': mode,
    }


def is_configured():
    cfg = _get_config()
    return bool(cfg['api_key'] and cfg['secret_key'])


def _headers():
    cfg = _get_config()
    if not cfg['api_key'] or not cfg['secret_key']:
        raise ValueError("Alpaca API credentials are not configured (set ALPACA_API_KEY and ALPACA_SECRET_KEY).")
    return {
        'APCA-API-KEY-ID': cfg['api_key'],
        'APCA-API-SECRET-KEY': cfg['secret_key'],
        'Accept': 'application/json',
        'Content-Type': 'application/json',
    }


def _request(method, path, params=None, json_body=None):
    cfg = _get_config()
    url = f"{cfg['base_url']}{path}"
    resp = requests.request(
        method,
        url,
        headers=_headers(),
        params=params,
        json=json_body,
        timeout=12,
    )
    if resp.status_code >= 400:
        try:
            detail = resp.json().get('message') or resp.text
        except Exception:
            detail = resp.text
        raise RuntimeError(f"Alpaca API {resp.status_code}: {detail}")
    if resp.status_code == 204 or not resp.text:
        return {}
    return resp.json()


def get_account_overview():
    """Returns Alpaca connection status, account balances, positions, and recent orders."""
    cfg = _get_config()
    if not is_configured():
        return {
            'configured': False,
            'mode': cfg['mode'],
            'base_url': cfg['base_url'],
            'account': None,
            'positions': [],
            'orders': [],
            'setup_hint': 'Set ALPACA_API_KEY and ALPACA_SECRET_KEY in your .env file (paper-api.alpaca.markets is used by default).',
        }

    acct = _request('GET', '/v2/account')
    raw_positions = _request('GET', '/v2/positions') or []
    raw_orders = _request('GET', '/v2/orders', params={'status': 'all', 'limit': 25, 'direction': 'desc'}) or []

    equity = float(acct.get('equity') or 0)
    last_equity = float(acct.get('last_equity') or equity)
    day_pnl = equity - last_equity
    day_pnl_pct = (day_pnl / last_equity * 100.0) if last_equity > 0 else 0.0

    positions = [
        {
            'symbol': p.get('symbol'),
            'qty': float(p.get('qty') or 0),
            'side': p.get('side', 'long'),
            'avg_entry_price': float(p.get('avg_entry_price') or 0),
            'current_price': float(p.get('current_price') or 0),
            'market_value': float(p.get('market_value') or 0),
            'unrealized_pl': float(p.get('unrealized_pl') or 0),
            'unrealized_plpc': round(float(p.get('unrealized_plpc') or 0) * 100.0, 2),
        }
        for p in raw_positions
    ]

    orders = [
        {
            'id': o.get('id'),
            'symbol': o.get('symbol'),
            'side': (o.get('side') or '').upper(),
            'type': (o.get('type') or '').upper(),
            'qty': o.get('qty'),
            'notional': o.get('notional'),
            'filled_qty': o.get('filled_qty'),
            'filled_avg_price': o.get('filled_avg_price'),
            'status': (o.get('status') or '').upper(),
            'submitted_at': (o.get('submitted_at') or '')[:19].replace('T', ' '),
        }
        for o in raw_orders
    ]

    return {
        'configured': True,
        'mode': cfg['mode'],
        'base_url': cfg['base_url'],
        'account': {
            'account_number': acct.get('account_number'),
            'status': acct.get('status'),
            'currency': acct.get('currency', 'USD'),
            'equity': round(equity, 2),
            'cash': round(float(acct.get('cash') or 0), 2),
            'buying_power': round(float(acct.get('buying_power') or 0), 2),
            'portfolio_value': round(float(acct.get('portfolio_value') or equity), 2),
            'day_pnl': round(day_pnl, 2),
            'day_pnl_pct': round(day_pnl_pct, 2),
            'pattern_day_trader': bool(acct.get('pattern_day_trader', False)),
        },
        'positions': positions,
        'orders': orders,
    }


def submit_order(
    symbol,
    side,
    notional=None,
    qty=None,
    order_type='market',
    time_in_force='day',
    limit_price=None,
    stop_loss=None,
    take_profit=None,
):
    """
    Submits a paper (or configured live) order to Alpaca Markets.
    Supports notional dollar orders, share quantity orders, limit orders, and bracket orders.
    """
    clean_symbol = str(symbol or '').strip().upper()
    clean_side = str(side or '').strip().lower()
    clean_type = str(order_type or 'market').strip().lower()

    if not clean_symbol:
        raise ValueError("Symbol is required.")
    if clean_side not in ('buy', 'sell'):
        raise ValueError("Side must be 'buy' or 'sell'.")
    if clean_type not in ('market', 'limit'):
        raise ValueError("Order type must be 'market' or 'limit'.")

    body = {
        'symbol': clean_symbol,
        'side': clean_side,
        'type': clean_type,
        'time_in_force': time_in_force,
    }

    if qty not in (None, ''):
        qty_val = float(qty)
        if qty_val <= 0:
            raise ValueError("Quantity must be positive.")
        body['qty'] = str(qty_val)
    elif notional not in (None, ''):
        notional_val = float(notional)
        if notional_val < 1.0:
            raise ValueError("Notional amount must be at least $1.00.")
        body['notional'] = str(round(notional_val, 2))
    else:
        raise ValueError("Provide either share quantity (`qty`) or dollar amount (`notional`).")

    if clean_type == 'limit':
        if limit_price in (None, '') or float(limit_price) <= 0:
            raise ValueError("A positive limit_price is required for limit orders.")
        body['limit_price'] = str(round(float(limit_price), 2))

    # Bracket order support when both stop_loss & take_profit are provided (requires whole-share qty on Alpaca)
    if stop_loss not in (None, '') and take_profit not in (None, ''):
        if 'notional' in body:
            raise ValueError("Alpaca bracket orders (Stop Loss + Take Profit) require share quantity (`qty`) instead of notional dollars.")
        body['order_class'] = 'bracket'
        body['stop_loss'] = {'stop_price': str(round(float(stop_loss), 2))}
        body['take_profit'] = {'limit_price': str(round(float(take_profit), 2))}

    res = _request('POST', '/v2/orders', json_body=body)
    return {
        'id': res.get('id'),
        'symbol': res.get('symbol'),
        'side': (res.get('side') or '').upper(),
        'status': (res.get('status') or '').upper(),
        'type': (res.get('type') or '').upper(),
        'qty': res.get('qty'),
        'notional': res.get('notional'),
    }


def cancel_order(order_id):
    if not order_id:
        raise ValueError("Order ID is required.")
    _request('DELETE', f"/v2/orders/{order_id}")
    return {'cancelled': True, 'order_id': order_id}


def close_position(symbol):
    clean_symbol = str(symbol or '').strip().upper()
    if not clean_symbol:
        raise ValueError("Symbol is required.")
    res = _request('DELETE', f"/v2/positions/{clean_symbol}")
    return {'closed': True, 'symbol': clean_symbol, 'order_id': res.get('id')}
