import io
import time
import pandas as pd
import requests
import yfinance as yf
from dotenv import load_dotenv

from database import (
    bulk_mark_sp500,
    get_tickers_needing_enrichment,
    update_stock_enrichment,
)

load_dotenv()


def scrape_sp500_tickers():
    """
    Scrapes the Wikipedia page for the list of S&P 500 companies.
    Returns a set of ticker symbols.
    """
    print("Scraping Wikipedia for S&P 500 component list...")
    try:
        url = 'https://en.wikipedia.org/wiki/List_of_S%26P_500_companies'
        headers = {'User-Agent': 'Mozilla/5.0'}
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        tables = pd.read_html(io.StringIO(response.text))
        sp500_table = tables[0]
        tickers = {str(s).strip().replace('.', '-') for s in sp500_table['Symbol'].tolist()}
        print(f"Successfully scraped {len(tickers)} S&P 500 tickers.")
        return tickers
    except Exception as e:
        print(f"Could not scrape S&P 500 list: {e}")
        return set()


def run_enrichment(batch_limit=40, delay_seconds=0.8):
    """
    Enriches a bounded batch of unenriched/stalest securities with fundamentals
    (market cap, sector, industry, P/E, dividend yield, payout ratio, last price, avg volume)
    and updates S&P 500 membership in bulk.
    """
    print(f"--- Starting Data Enrichment Pipeline (batch_limit={batch_limit}) ---")

    sp500_tickers = scrape_sp500_tickers()
    if sp500_tickers:
        bulk_mark_sp500(list(sp500_tickers))

    tickers = get_tickers_needing_enrichment(limit=batch_limit)
    print(f"Selected {len(tickers)} tickers for enrichment.")
    enriched_count = 0

    for ticker in tickers:
        try:
            stock_info = yf.Ticker(ticker).info or {}
            market_cap = stock_info.get('marketCap')
            sector = stock_info.get('sector')
            industry = stock_info.get('industry')
            company_name = stock_info.get('shortName') or stock_info.get('longName')
            pe_ratio = stock_info.get('trailingPE')
            dividend_yield = stock_info.get('dividendYield')
            payout_ratio = stock_info.get('payoutRatio')
            last_price = stock_info.get('regularMarketPrice') or stock_info.get('currentPrice')
            avg_volume = stock_info.get('averageVolume10days') or stock_info.get('averageVolume')
            is_sp500 = (ticker in sp500_tickers) if sp500_tickers else None

            update_stock_enrichment(
                ticker=ticker,
                market_cap=market_cap,
                sector=sector,
                is_sp500=is_sp500,
                company_name=company_name,
                industry=industry,
                pe_ratio=pe_ratio,
                dividend_yield=dividend_yield,
                payout_ratio=payout_ratio,
                last_price=last_price,
                avg_volume=avg_volume,
            )
            enriched_count += 1
        except Exception as e:
            print(f"  -> Error enriching {ticker}: {e}")

        if delay_seconds > 0:
            time.sleep(delay_seconds)

    summary = f"Enriched {enriched_count}/{len(tickers)} tickers (S&P 500 synced: {len(sp500_tickers)})."
    print(f"--- Data Enrichment Pipeline Finished: {summary} ---")
    return summary


if __name__ == '__main__':
    run_enrichment()
