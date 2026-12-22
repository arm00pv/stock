import os
from datetime import datetime, timezone
import requests
from dotenv import load_dotenv

from database import get_alert_channels, log_alert_delivery

load_dotenv()

VALID_CHANNEL_TYPES = ('discord', 'telegram', 'webhook')
VALID_EVENTS = ('daily_pick', 'sell_flag', 'trade', 'test')


def _utc_iso():
    return datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')


def _mask_secret(url_or_token):
    if not url_or_token:
        return ''
    s = str(url_or_token)
    if len(s) <= 16:
        return '****'
    return f"{s[:12]}...{s[-4:]}"


def get_env_channels():
    """Synthesizes virtual channels from environment variables if configured."""
    channels = []
    discord_url = os.environ.get('DISCORD_WEBHOOK_URL', '').strip()
    if discord_url:
        channels.append({
            'id': 'env:discord',
            'name': 'Env Discord Webhook',
            'channel_type': 'discord',
            'target_url': discord_url,
            'chat_id': '',
            'events': ['daily_pick', 'sell_flag', 'trade', 'test'],
            'min_score': float(os.environ.get('ALERT_MIN_SCORE', 65)),
            'enabled': True,
            'source': 'env',
        })

    tg_token = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
    tg_chat = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
    if tg_token and tg_chat:
        channels.append({
            'id': 'env:telegram',
            'name': 'Env Telegram Bot',
            'channel_type': 'telegram',
            'target_url': tg_token,
            'chat_id': tg_chat,
            'events': ['daily_pick', 'sell_flag', 'trade', 'test'],
            'min_score': float(os.environ.get('ALERT_MIN_SCORE', 65)),
            'enabled': True,
            'source': 'env',
        })

    generic_url = os.environ.get('ALERT_WEBHOOK_URL', '').strip()
    if generic_url:
        channels.append({
            'id': 'env:webhook',
            'name': 'Env Generic Webhook',
            'channel_type': 'webhook',
            'target_url': generic_url,
            'chat_id': '',
            'events': ['daily_pick', 'sell_flag', 'trade', 'test'],
            'min_score': float(os.environ.get('ALERT_MIN_SCORE', 65)),
            'enabled': True,
            'source': 'env',
        })
    return channels


def get_all_configured_channels(masked=False):
    db_channels = [{**c, 'source': 'db'} for c in get_alert_channels()]
    all_ch = get_env_channels() + db_channels
    if not masked:
        return all_ch
    safe = []
    for ch in all_ch:
        safe.append({
            **ch,
            'target_preview': _mask_secret(ch.get('target_url')),
            'target_url': '',  # Never echo raw secrets back to the browser
        })
    return safe


def _send_discord(webhook_url, title, body, color=0x38BDF8, fields=None):
    embed = {
        'title': title,
        'description': body,
        'color': color,
        'timestamp': _utc_iso(),
        'footer': {'text': 'Apex Desk Signal Engine'},
    }
    if fields:
        embed['fields'] = [{'name': k, 'value': str(v), 'inline': True} for k, v in fields]
    resp = requests.post(webhook_url, json={'embeds': [embed]}, timeout=10)
    resp.raise_for_status()


def _send_telegram(bot_token, chat_id, title, body, fields=None):
    lines = [f"*{title}*", body]
    if fields:
        lines.append("")
        for k, v in fields:
            lines.append(f"• *{k}:* `{v}`")
    text = "\n".join(lines)
    url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
    resp = requests.post(
        url,
        json={'chat_id': chat_id, 'text': text, 'parse_mode': 'Markdown', 'disable_web_page_preview': True},
        timeout=10,
    )
    resp.raise_for_status()


def _send_webhook(url, event_type, ticker, title, body, metadata=None):
    payload = {
        'source': 'apex_desk',
        'event_type': event_type,
        'ticker': ticker,
        'title': title,
        'message': body,
        'metadata': metadata or {},
        'timestamp': _utc_iso(),
    }
    resp = requests.post(url, json=payload, timeout=10)
    resp.raise_for_status()


def dispatch_alert(event_type, title, body, ticker=None, score=None, severity='info', fields=None, metadata=None, channel_id=None):
    """
    Delivers a signal alert across all enabled matching channels (Discord, Telegram, Webhook)
    and logs every delivery outcome in `alert_logs`.
    """
    color_map = {'bull': 0x10B981, 'bear': 0xEF4444, 'warn': 0xF59E0B, 'info': 0x38BDF8}
    color = color_map.get(severity, 0x38BDF8)

    channels = get_all_configured_channels(masked=False)
    results = []

    for ch in channels:
        if channel_id is not None and str(ch['id']) != str(channel_id):
            continue
        if not ch.get('enabled'):
            continue
        if event_type != 'test' and event_type not in (ch.get('events') or []):
            continue
        if event_type == 'daily_pick' and score is not None and float(score) < float(ch.get('min_score', 0)):
            continue

        ctype = ch['channel_type']
        cname = ch['name']
        target = (ch.get('target_url') or '').strip()

        if not target:
            log_alert_delivery(cname, ctype, event_type, ticker, 'skipped', 'Missing webhook URL or bot token')
            results.append({'channel': cname, 'status': 'skipped', 'error': 'Missing target'})
            continue

        try:
            if ctype == 'discord':
                _send_discord(target, title, body, color=color, fields=fields)
            elif ctype == 'telegram':
                chat_id = (ch.get('chat_id') or '').strip()
                if not chat_id:
                    raise ValueError("Missing Telegram chat_id")
                _send_telegram(target, chat_id, title, body, fields=fields)
            elif ctype == 'webhook':
                _send_webhook(target, event_type, ticker, title, body, metadata=metadata)
            else:
                raise ValueError(f"Unsupported channel type: {ctype}")

            log_alert_delivery(cname, ctype, event_type, ticker, 'sent', f"{title} — {body[:160]}")
            results.append({'channel': cname, 'channel_type': ctype, 'status': 'sent'})
        except Exception as exc:
            err_msg = str(exc)[:240]
            log_alert_delivery(cname, ctype, event_type, ticker, 'failed', err_msg)
            results.append({'channel': cname, 'channel_type': ctype, 'status': 'failed', 'error': err_msg})

    if not results and event_type == 'test':
        log_alert_delivery('System', 'local', 'test', ticker, 'skipped', 'No enabled alert channels configured')

    return results


def notify_daily_pick(category_name, pick_dict):
    """Convenience helper to broadcast a high-conviction daily pick."""
    if not pick_dict or not pick_dict.get('ticker'):
        return []
    ticker = pick_dict['ticker']
    score = pick_dict.get('composite_score')
    grade = pick_dict.get('grade', '')
    tier = pick_dict.get('tier', 'Screened Pick')
    price = pick_dict.get('price')
    signals = ", ".join(pick_dict.get('signals') or []) or 'Multi-factor rank #1'

    fields = [
        ('Category', category_name),
        ('Score', f"{score:.1f} ({grade})" if score is not None else '—'),
        ('Tier', tier),
        ('Price', f"${price:.2f}" if price else '—'),
    ]
    return dispatch_alert(
        event_type='daily_pick',
        title=f"Daily Pick: {ticker}",
        body=f"Signals: {signals}",
        ticker=ticker,
        score=score,
        severity='bull',
        fields=fields,
        metadata=pick_dict,
    )


def notify_sell_flag(ticker, sentiment_score):
    """Broadcasts a negative news sentiment warning for a held position."""
    return dispatch_alert(
        event_type='sell_flag',
        title=f"Sell Flag Alert: {ticker}",
        body=f"Negative news sentiment crossed threshold ({sentiment_score:+.3f}). Review open position.",
        ticker=ticker,
        severity='bear',
        fields=[('Ticker', ticker), ('Sentiment', f"{sentiment_score:+.3f}")],
        metadata={'sentiment_score': sentiment_score},
    )


def notify_trade(portfolio_name, side, ticker, summary_msg):
    """Broadcasts paper or broker order executions."""
    return dispatch_alert(
        event_type='trade',
        title=f"{side.upper()} Executed: {ticker}",
        body=summary_msg,
        ticker=ticker,
        severity='bull' if side.upper() == 'BUY' else 'warn',
        fields=[('Portfolio', portfolio_name), ('Side', side.upper()), ('Symbol', ticker)],
    )
