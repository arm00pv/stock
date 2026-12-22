import os
from collections import defaultdict
from datetime import datetime
import requests
import yfinance as yf
from dotenv import load_dotenv

load_dotenv()
from database import PORTFOLIOS, get_aggregated_positions, set_sell_flag

# --- Configuration ---
MARKETAUX_API_KEY = os.environ.get('MARKETAUX_API_KEY', '').strip()
SENTIMENT_THRESHOLD = -0.20  # Flag a stock if average sentiment is below this
NEWS_API_URL = "https://api.marketaux.com/v1/news/all"


def _has_valid_marketaux_key():
    return bool(MARKETAUX_API_KEY and MARKETAUX_API_KEY not in ('YOUR_DEFAULT_KEY_HERE', 'demo'))


def get_sentiment_for_tickers(tickers):
    """
    Fetches news from Marketaux for a given list of tickers and returns
    a dictionary of their average sentiment scores. Gracefully skips when unconfigured.
    """
    if not tickers or not _has_valid_marketaux_key():
        return {}

    print(f"Fetching sentiment for {len(tickers)} tickers...")
    ticker_sentiments = defaultdict(list)
    results = {}

    params = {
        'api_token': MARKETAUX_API_KEY,
        'symbols': ",".join(tickers),
        'limit': 100,
    }

    try:
        response = requests.get(NEWS_API_URL, params=params, timeout=12)
        response.raise_for_status()
        news_data = response.json()

        for article in news_data.get('data', []):
            for entity in article.get('entities', []):
                ticker = entity.get('symbol')
                if ticker in tickers:
                    sentiment = entity.get('sentiment_score')
                    if sentiment is not None:
                        ticker_sentiments[ticker].append(float(sentiment))

        for ticker, scores in ticker_sentiments.items():
            if scores:
                results[ticker] = sum(scores) / len(scores)

    except requests.exceptions.RequestException as e:
        print(f"Error calling Marketaux API: {e}")
    except Exception as e:
        print(f"An error occurred during sentiment processing: {e}")

    print(f"Got sentiment for {len(results)} tickers.")
    return results


def get_news_for_ticker(ticker, limit=8):
    """
    Returns recent news articles and average sentiment for a single ticker.
    Uses Marketaux if configured, otherwise falls back to Yahoo Finance news.
    """
    symbol = ticker.strip().upper()
    articles = []
    scores = []

    if _has_valid_marketaux_key():
        try:
            resp = requests.get(
                NEWS_API_URL,
                params={'api_token': MARKETAUX_API_KEY, 'symbols': symbol, 'limit': limit},
                timeout=10,
            )
            resp.raise_for_status()
            for item in resp.json().get('data', []):
                ent_score = None
                for ent in item.get('entities', []):
                    if ent.get('symbol') == symbol and ent.get('sentiment_score') is not None:
                        ent_score = float(ent['sentiment_score'])
                        scores.append(ent_score)
                        break
                articles.append({
                    'title': item.get('title') or 'Market update',
                    'source': item.get('source') or 'Marketaux',
                    'url': item.get('url') or '',
                    'published_at': (item.get('published_at') or '')[:16].replace('T', ' '),
                    'sentiment': round(ent_score, 2) if ent_score is not None else None,
                })
        except Exception as e:
            print(f"Marketaux single-ticker news error for {symbol}: {e}")

    if not articles:
        try:
            raw_news = yf.Ticker(symbol).news or []
            for item in raw_news[:limit]:
                content = item.get('content') if isinstance(item.get('content'), dict) else item
                title = content.get('title') or item.get('title')
                if not title:
                    continue
                provider = content.get('provider', {})
                source = provider.get('displayName') if isinstance(provider, dict) else (item.get('publisher') or 'Yahoo Finance')
                canonical = content.get('canonicalUrl', {})
                url = canonical.get('url') if isinstance(canonical, dict) else (item.get('link') or '')
                pub_raw = content.get('pubDate') or item.get('providerPublishTime')
                if isinstance(pub_raw, (int, float)):
                    published = datetime.fromtimestamp(pub_raw).strftime('%Y-%m-%d %H:%M')
                elif isinstance(pub_raw, str):
                    published = pub_raw[:16].replace('T', ' ')
                else:
                    published = ''
                articles.append({
                    'title': title,
                    'source': source or 'Yahoo Finance',
                    'url': url,
                    'published_at': published,
                    'sentiment': None,
                })
        except Exception as e:
            print(f"yfinance news fallback error for {symbol}: {e}")

    avg_sent = round(sum(scores) / len(scores), 3) if scores else None
    return {'articles': articles[:limit], 'avg_sentiment': avg_sent}


def get_all_portfolio_tickers():
    """Fetches all unique tickers currently held in open positions across all portfolios."""
    all_tickers = set()
    for name in PORTFOLIOS:
        for pos in get_aggregated_positions(name):
            all_tickers.add(pos['ticker'])
    return sorted(all_tickers)


def run_sentiment_analysis():
    """
    Fetches news for all open portfolio holdings, calculates average sentiment,
    and sets a sell_flag for stocks with consistently negative news.
    """
    print("--- Starting Sentiment Analysis Pipeline ---")

    tickers_to_check = get_all_portfolio_tickers()
    if not tickers_to_check:
        return "No open holdings in any portfolio to analyze."

    if not _has_valid_marketaux_key():
        return "Skipped: MARKETAUX_API_KEY not configured."

    ticker_sentiments = get_sentiment_for_tickers(tickers_to_check)
    flagged = 0

    for ticker in tickers_to_check:
        average_sentiment = ticker_sentiments.get(ticker)
        if average_sentiment is None:
            set_sell_flag(ticker, False)
            continue
        if average_sentiment < SENTIMENT_THRESHOLD:
            print(f"  -> FLAG SET: {ticker} sentiment ({average_sentiment:.4f}) < {SENTIMENT_THRESHOLD}")
            set_sell_flag(ticker, True)
            try:
                from alerts import notify_sell_flag
                notify_sell_flag(ticker, average_sentiment)
            except Exception as alert_err:
                print(f"  -> Alert dispatch error for {ticker}: {alert_err}")
            flagged += 1
        else:
            set_sell_flag(ticker, False)

    summary = f"Analyzed {len(tickers_to_check)} held tickers; flagged {flagged} for negative sentiment."
    print(f"--- Sentiment Analysis Pipeline Finished: {summary} ---")
    return summary


if __name__ == '__main__':
    run_sentiment_analysis()
