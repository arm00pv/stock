from datetime import datetime, timedelta
import pandas as pd
import yfinance as yf
from dotenv import load_dotenv

from database import get_untracked_picks, add_performance_record

load_dotenv()


def _to_naive_timestamp(d):
    if isinstance(d, pd.Timestamp):
        return d.tz_localize(None).normalize() if d.tzinfo is not None else d.normalize()
    if isinstance(d, datetime):
        return pd.Timestamp(d.date())
    return pd.Timestamp(d)


def calculate_performance(ticker, start_date, end_date):
    """Calculates the percentage performance of a ticker between two dates safely across timezones."""
    try:
        start_ts = _to_naive_timestamp(start_date)
        end_ts = _to_naive_timestamp(end_date)

        hist = yf.Ticker(ticker).history(
            start=(start_ts - timedelta(days=5)).strftime('%Y-%m-%d'),
            end=(end_ts + timedelta(days=5)).strftime('%Y-%m-%d'),
            auto_adjust=False,
        )
        if hist is None or hist.empty or 'Close' not in hist.columns:
            return None

        idx = hist.index.tz_localize(None).normalize() if getattr(hist.index, 'tz', None) is not None else hist.index.normalize()
        hist = hist.copy()
        hist.index = idx

        before_start = hist.loc[hist.index <= start_ts]
        if before_start.empty:
            before_start = hist.loc[hist.index >= start_ts]
        after_end = hist.loc[hist.index >= end_ts]
        if after_end.empty:
            after_end = hist.loc[hist.index <= end_ts]

        if before_start.empty or after_end.empty:
            return None

        start_price = float(before_start.iloc[-1]['Close'])
        end_price = float(after_end.iloc[0]['Close'])

        if start_price > 0 and end_price > 0:
            return round(((end_price - start_price) / start_price) * 100.0, 2)
    except Exception as e:
        print(f"Could not calculate performance for {ticker} from {start_date} to {end_date}: {e}")
    return None


def run_performance_check():
    """
    Checks for untracked picks and calculates their performance (and SPY benchmark)
    at 7, 30, and 90-day intervals.
    """
    print("--- Starting Performance Tracking Pipeline ---")

    picks_to_check = get_untracked_picks()
    if not picks_to_check:
        print("No new picks to track performance for.")
        return "No untracked picks due for evaluation."

    print(f"Found {len(picks_to_check)} picks that need performance tracking.")
    today = datetime.now().date()
    recorded = 0

    for pick in picks_to_check:
        pick_id = pick['id']
        ticker = pick['ticker']
        pick_date = pick['pick_date']

        for days in (7, 30, 90):
            target_date = pick_date + timedelta(days=days)
            if target_date <= today:
                performance = calculate_performance(ticker, pick_date, target_date)
                if performance is not None:
                    spy_perf = calculate_performance('SPY', pick_date, target_date)
                    print(f"  -> Tracking {ticker}: {days}d return {performance:+.2f}% (SPY: {spy_perf}%)")
                    add_performance_record(pick_id, days, performance, benchmark_percent=spy_perf)
                    recorded += 1
                else:
                    print(f"  -> Failed to track {ticker} for {days}-day interval.")

    summary = f"Evaluated {len(picks_to_check)} picks; recorded {recorded} performance checkpoints."
    print(f"--- Performance Tracking Pipeline Finished: {summary} ---")
    return summary


if __name__ == '__main__':
    run_performance_check()
