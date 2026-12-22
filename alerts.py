import os
from datetime import datetime, timezone
import requests
from dotenv import load_dotenv

from database import get_alert_channels, log_alert_delivery

load_dotenv()

VALID_CHANNEL_TYPES = ('discord', 'telegram', 'webhook')
VALID_EVENTS = ('daily_pick', 'daily_digest', 'sell_flag', 'trade', 'custom', 'test')
DEFAULT_EVENTS = ['daily_pick', 'daily_digest', 'sell_flag', 'trade', 'custom']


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
            'events': list(DEFAULT_EVENTS) + ['test'],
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
            'events': list(DEFAULT_EVENTS) + ['test'],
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
            'events': list(DEFAULT_EVENTS) + ['test'],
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


def _format_discord_fields(fields):
    formatted = []
    for item in fields or []:
        if len(item) == 3:
            name, value, inline = item
        else:
            name, value = item[0], item[1]
            inline = True
        formatted.append({
            'name': str(name)[:256],
            'value': str(value)[:1024] or '—',
            'inline': bool(inline),
        })
    return formatted


def _send_discord(webhook_url, title, body, color=0x38BDF8, fields=None, url=None, extra_embeds=None):
    embed = {
        'title': str(title)[:256],
        'description': str(body)[:4096],
        'color': color,
        'timestamp': _utc_iso(),
        'footer': {'text': 'Apex Desk · Smart Stock Picker'},
    }
    if url:
        embed['url'] = url
    if fields:
        embed['fields'] = _format_discord_fields(fields)

    embeds = [embed]
    if extra_embeds:
        embeds.extend(extra_embeds[:9])

    payload = {
        'username': 'Apex Desk',
        'embeds': embeds,
    }
    resp = requests.post(webhook_url, json=payload, timeout=10)
    resp.raise_for_status()


def _send_telegram(bot_token, chat_id, title, body, fields=None):
    lines = [f"*{title}*", body]
    if fields:
        lines.append("")
        for item in fields:
            k, v = item[0], item[1]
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


def dispatch_alert(
    event_type,
    title,
    body,
    ticker=None,
    score=None,
    severity='info',
    fields=None,
    metadata=None,
    channel_id=None,
    url=None,
    extra_embeds=None,
):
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
        ch_events = ch.get('events') or []
        if event_type not in ('test', 'custom') and event_type not in ch_events:
            # Allow existing channels subscribed to daily_pick to also receive daily_digest
            if not (event_type == 'daily_digest' and 'daily_pick' in ch_events):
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
                _send_discord(
                    target,
                    title,
                    body,
                    color=color,
                    fields=fields,
                    url=url,
                    extra_embeds=extra_embeds,
                )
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

    if not results and event_type in ('test', 'daily_digest', 'custom'):
        log_alert_delivery('System', 'local', event_type, ticker, 'skipped', 'No enabled alert channels configured')

    return results


def notify_daily_pick(category_name, pick_dict):
    """Broadcasts a high-conviction daily pick with a direct quote link and factor summary."""
    if not pick_dict or not pick_dict.get('ticker'):
        return []
    ticker = pick_dict['ticker']
    score = pick_dict.get('composite_score')
    grade = pick_dict.get('grade', '')
    tier = pick_dict.get('tier', 'Screened Pick')
    price = pick_dict.get('price')
    signals = ", ".join(pick_dict.get('signals') or []) or 'Multi-factor rank #1'

    fields = [
        ('Category', category_name, True),
        ('Score', f"{score:.1f} ({grade})" if score is not None else '—', True),
        ('Price', f"${price:.2f}" if price else '—', True),
        ('Tier', tier, True),
    ]
    return dispatch_alert(
        event_type='daily_pick',
        title=f"Daily Pick: {ticker}",
        body=f"**Signals:** {signals}",
        ticker=ticker,
        score=score,
        severity='bull',
        fields=fields,
        metadata=pick_dict,
        url=f"https://finance.yahoo.com/quote/{ticker}",
    )


def notify_sell_flag(ticker, sentiment_score):
    """Broadcasts a negative news sentiment warning for a held position."""
    return dispatch_alert(
        event_type='sell_flag',
        title=f"Sell Flag Alert: {ticker}",
        body=f"Negative news sentiment crossed threshold (`{sentiment_score:+.3f}`). Review open position.",
        ticker=ticker,
        severity='bear',
        fields=[('Ticker', ticker, True), ('Sentiment', f"{sentiment_score:+.3f}", True)],
        metadata={'sentiment_score': sentiment_score},
        url=f"https://finance.yahoo.com/quote/{ticker}",
    )


def notify_trade(portfolio_name, side, ticker, summary_msg):
    """Broadcasts paper, automated, or Alpaca broker order executions."""
    return dispatch_alert(
        event_type='trade',
        title=f"{side.upper()} Executed: {ticker}",
        body=summary_msg,
        ticker=ticker,
        severity='bull' if side.upper() == 'BUY' else 'warn',
        fields=[('Portfolio', portfolio_name, True), ('Side', side.upper(), True), ('Symbol', ticker, True)],
        url=f"https://finance.yahoo.com/quote/{ticker}",
    )


def send_daily_digest(benchmarks, picks_by_category, portfolio_summaries=None, flagged_tickers=None, channel_id=None):
    """
    Sends a comprehensive Daily Market & Picks Digest to Discord (and other active channels).
    """
    tape_lines = []
    for b in (benchmarks or []):
        sym = b.get('symbol', '')
        price = b.get('price')
        chg = b.get('change_pct', 0.0) or 0.0
        arrow = "🟢" if chg > 0 else ("🔴" if chg < 0 else "⚪")
        p_txt = f"${price:.2f}" if price is not None else "—"
        tape_lines.append(f"{arrow} **{sym}** {p_txt} (`{chg:+.2f}%`)")

    body = " · ".join(tape_lines) if tape_lines else "Daily smart stock picker summary."

    fields = []
    for item in (picks_by_category or []):
        cat_name = item.get('display_name') or item.get('category')
        ticker = item.get('ticker')
        if not ticker:
            fields.append((cat_name, "No pick selected today", False))
            continue
        score = item.get('composite_score')
        grade = item.get('grade') or ''
        price = item.get('entry_price') or item.get('price')
        tier = item.get('tier') or 'Screened'
        signals = ", ".join((item.get('signals') or [])[:3])
        score_txt = f"Score `{score:.1f}` ({grade})" if score is not None else tier
        price_txt = f" @ `${price:.2f}`" if price else ""
        sig_txt = f"\n_{signals}_" if signals else ""
        fields.append((cat_name, f"**[{ticker}](https://finance.yahoo.com/quote/{ticker})**{price_txt} · {score_txt}{sig_txt}", False))

    if portfolio_summaries:
        port_lines = []
        for p in portfolio_summaries:
            if p.get('total_invested', 0) > 0 or p.get('total_assets', 0) > 0:
                port_lines.append(
                    f"• **{p['portfolio_name']}**: `${p['total_assets']:.2f}` (`{p['total_pnl']:+.2f}` / `{p['total_pnl_pct']:+.1f}%`)"
                )
        if port_lines:
            fields.append(("Paper Portfolios", "\n".join(port_lines), False))

    if flagged_tickers:
        fields.append(("⚠️ Active Sell / Risk Flags", ", ".join(f"`{t}`" for t in flagged_tickers), False))

    today_label = datetime.now().strftime('%b %d, %Y')
    return dispatch_alert(
        event_type='daily_digest',
        title=f"Apex Desk Daily Digest — {today_label}",
        body=body,
        ticker='DIGEST',
        severity='info',
        fields=fields,
        metadata={'picks': picks_by_category, 'benchmarks': benchmarks},
        channel_id=channel_id,
    )


def send_custom_message(title, body, severity='info', ticker=None, channel_id=None):
    """Sends a manual custom message or trade note to Discord / active alert channels."""
    clean_title = (title or 'Apex Desk Update').strip()[:200]
    clean_body = (body or '').strip()[:2000]
    if not clean_body:
        raise ValueError("Message body is required.")
    clean_ticker = ticker.strip().upper() if ticker else None
    url = f"https://finance.yahoo.com/quote/{clean_ticker}" if clean_ticker else None
    fields = [('Ticker', clean_ticker, True)] if clean_ticker else None
    return dispatch_alert(
        event_type='custom',
        title=clean_title,
        body=clean_body,
        ticker=clean_ticker,
        severity=severity,
        fields=fields,
        channel_id=channel_id,
        url=url,
    )
