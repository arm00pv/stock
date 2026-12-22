import json
import os
import sqlite3
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from dotenv import load_dotenv

load_dotenv()

try:
    import mysql.connector
except ImportError:
    mysql = None


PORTFOLIOS = ['main', 'monthly_dividend', 'daily_investment', 'high_yield_investment']

STARTER_LISTS = {
    'sp500': [
        'AAPL', 'MSFT', 'NVDA', 'GOOGL', 'AMZN', 'META', 'AVGO', 'JPM', 'V', 'MA',
        'JNJ', 'PG', 'UNH', 'HD', 'COST', 'AMD', 'NFLX', 'CRM', 'ORCL', 'LLY',
        'XOM', 'CVX', 'CAT', 'GE', 'PLTR', 'UBER', 'PANW', 'ANET', 'TSLA', 'WMT',
    ],
    'penny': [
        'NOK', 'RIG', 'BB', 'SOUN', 'BBAI', 'PLUG', 'OPEN', 'LCID', 'CLOV', 'GRAB',
        'BTG', 'NGD', 'VALE', 'F', 'DNA',
    ],
    'monthly_dividend': [
        'O', 'MAIN', 'STAG', 'ADC', 'GAIN', 'GLAD', 'GOOD', 'EPR', 'JEPI', 'JEPQ',
        'AGNC', 'LTC', 'SLG', 'LAND', 'PFLT',
    ],
    'high_yield': [
        'MO', 'VZ', 'T', 'ABBV', 'CVX', 'XOM', 'KO', 'PEP', 'IBM', 'SCHD',
        'VYM', 'PFE', 'BTI', 'PM', 'EPD', 'MPLX', 'KMI', 'PRU', 'MAIN', 'O',
    ],
    'etf': [
        'SPY', 'QQQ', 'IWM', 'DIA', 'VTI', 'VOO', 'SCHD', 'XLK', 'XLF', 'XLE',
        'XLV', 'XLI', 'SOXX', 'SMH', 'ARKK',
    ],
    'bond': [
        'TLT', 'IEF', 'SHY', 'BND', 'AGG', 'HYG', 'LQD', 'SGOV', 'TIP',
    ],
}

DEFAULT_WATCHLIST = [
    ('SPY', 'S&P 500 Benchmark ETF'),
    ('NVDA', 'AI & Semiconductor leader'),
    ('AAPL', 'Large-cap core holding'),
    ('MSFT', 'Cloud & enterprise software'),
    ('O', 'Monthly dividend REIT'),
    ('SCHD', 'Dividend equity ETF'),
]


def get_db_backend():
    """Returns 'mysql' if MySQL is configured and selected, otherwise 'sqlite'."""
    forced = os.environ.get('DB_BACKEND', '').strip().lower()
    if forced == 'sqlite':
        return 'sqlite'
    if forced == 'mysql':
        return 'mysql'
    if os.environ.get('DB_HOST') and mysql is not None:
        return 'mysql'
    return 'sqlite'


def get_sqlite_path():
    return os.environ.get(
        'SQLITE_DB_PATH',
        os.path.join(os.path.dirname(os.path.abspath(__file__)), 'stocks.db'),
    )


def _adapt_sql(sql, backend):
    """Converts MySQL-style %s placeholders to SQLite ? placeholders when needed."""
    if backend == 'sqlite':
        return sql.replace('%s', '?')
    return sql


def _format_date(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value[:10]
    return value.strftime('%Y-%m-%d')


def _format_datetime(value):
    if value is None:
        return None
    if isinstance(value, str):
        return value
    return value.strftime('%Y-%m-%d %H:%M:%S')


def get_db_connection():
    backend = get_db_backend()
    if backend == 'mysql':
        try:
            conn = mysql.connector.connect(
                host=os.environ.get('DB_HOST'),
                user=os.environ.get('DB_USER'),
                password=os.environ.get('DB_PASSWORD'),
                database=os.environ.get('DB_NAME'),
                connection_timeout=10,
                pool_name="stock_pool",
                pool_size=5,
            )
            return conn
        except Exception as err:
            print(f"Database connection error (MySQL): {err}")
            return None
    try:
        conn = sqlite3.connect(get_sqlite_path(), timeout=15, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        return conn
    except sqlite3.Error as err:
        print(f"Database connection error (SQLite): {err}")
        return None


def _ensure_column(cursor, backend, table, column, col_def):
    """Idempotently adds a column to an existing table across SQLite and MySQL."""
    if backend == 'sqlite':
        cursor.execute(f"PRAGMA table_info({table})")
        existing = {row[1] for row in cursor.fetchall()}
        if column not in existing:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")
    else:
        cursor.execute(
            """
            SELECT COUNT(*) FROM information_schema.COLUMNS
            WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s
            """,
            (table, column),
        )
        if cursor.fetchone()[0] == 0:
            cursor.execute(f"ALTER TABLE {table} ADD COLUMN {column} {col_def}")


def init_db():
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()

    auto_pk = "INTEGER PRIMARY KEY AUTOINCREMENT" if backend == 'sqlite' else "INT AUTO_INCREMENT PRIMARY KEY"

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS stocks (
            ticker VARCHAR(20) NOT NULL,
            category VARCHAR(50) NOT NULL,
            date_added DATE NOT NULL,
            source_url VARCHAR(255),
            last_seen_date DATE,
            market_cap BIGINT NULL,
            sector VARCHAR(255) NULL,
            is_sp500 TINYINT(1) DEFAULT 0,
            PRIMARY KEY (ticker, category)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS portfolio_summary (
            portfolio_name VARCHAR(50) PRIMARY KEY,
            cash_balance DECIMAL(18, 4) NOT NULL,
            total_invested DECIMAL(18, 4) NOT NULL
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS portfolio_transactions (
            id {auto_pk},
            portfolio_name VARCHAR(50) NOT NULL,
            ticker VARCHAR(20) NOT NULL,
            shares DECIMAL(18, 8) NOT NULL,
            purchase_price DECIMAL(18, 4) NOT NULL,
            purchase_date DATE NOT NULL,
            sell_flag TINYINT(1) DEFAULT 0,
            FOREIGN KEY (portfolio_name) REFERENCES portfolio_summary(portfolio_name)
        )
    """)

    if backend == 'sqlite':
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS daily_picks_history (
                id {auto_pk},
                pick_date DATE NOT NULL,
                category VARCHAR(50) NOT NULL,
                ticker VARCHAR(20) NOT NULL,
                sentiment_score FLOAT NULL,
                UNIQUE (pick_date, category)
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS pick_performance (
                id {auto_pk},
                pick_id INT NOT NULL,
                days_after_pick INT NOT NULL,
                performance_percent FLOAT NOT NULL,
                date_checked DATE NOT NULL,
                FOREIGN KEY (pick_id) REFERENCES daily_picks_history(id) ON DELETE CASCADE,
                UNIQUE (pick_id, days_after_pick)
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS watchlists (
                id {auto_pk},
                ticker VARCHAR(20) NOT NULL UNIQUE,
                notes VARCHAR(255) NULL,
                target_price FLOAT NULL,
                added_at DATETIME NOT NULL
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS job_runs (
                id {auto_pk},
                job_name VARCHAR(64) NOT NULL,
                status VARCHAR(24) NOT NULL,
                started_at DATETIME NOT NULL,
                finished_at DATETIME NULL,
                summary VARCHAR(255) NULL,
                details TEXT NULL
            )
        """)
    else:
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS daily_picks_history (
                id {auto_pk},
                pick_date DATE NOT NULL,
                category VARCHAR(50) NOT NULL,
                ticker VARCHAR(20) NOT NULL,
                sentiment_score FLOAT NULL,
                UNIQUE KEY unique_pick (pick_date, category)
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS pick_performance (
                id {auto_pk},
                pick_id INT NOT NULL,
                days_after_pick INT NOT NULL,
                performance_percent FLOAT NOT NULL,
                date_checked DATE NOT NULL,
                FOREIGN KEY (pick_id) REFERENCES daily_picks_history(id) ON DELETE CASCADE,
                UNIQUE KEY unique_performance_check (pick_id, days_after_pick)
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS watchlists (
                id {auto_pk},
                ticker VARCHAR(20) NOT NULL,
                notes VARCHAR(255) NULL,
                target_price FLOAT NULL,
                added_at DATETIME NOT NULL,
                UNIQUE KEY unique_watchlist_ticker (ticker)
            )
        """)
        cursor.execute(f"""
            CREATE TABLE IF NOT EXISTS job_runs (
                id {auto_pk},
                job_name VARCHAR(64) NOT NULL,
                status VARCHAR(24) NOT NULL,
                started_at DATETIME NOT NULL,
                finished_at DATETIME NULL,
                summary VARCHAR(255) NULL,
                details TEXT NULL
            )
        """)

    # Non-breaking schema upgrades for existing databases
    _ensure_column(cursor, backend, 'stocks', 'company_name', 'VARCHAR(255) NULL')
    _ensure_column(cursor, backend, 'stocks', 'industry', 'VARCHAR(255) NULL')
    _ensure_column(cursor, backend, 'stocks', 'pe_ratio', 'FLOAT NULL')
    _ensure_column(cursor, backend, 'stocks', 'dividend_yield', 'FLOAT NULL')
    _ensure_column(cursor, backend, 'stocks', 'payout_ratio', 'FLOAT NULL')
    _ensure_column(cursor, backend, 'stocks', 'last_price', 'FLOAT NULL')
    _ensure_column(cursor, backend, 'stocks', 'avg_volume', 'BIGINT NULL')
    _ensure_column(cursor, backend, 'stocks', 'last_enriched_at', 'DATETIME NULL')

    _ensure_column(cursor, backend, 'portfolio_summary', 'realized_pnl', 'DECIMAL(18, 4) DEFAULT 0')

    _ensure_column(cursor, backend, 'portfolio_transactions', 'tx_type', "VARCHAR(10) DEFAULT 'BUY'")
    _ensure_column(cursor, backend, 'portfolio_transactions', 'stop_loss', 'DECIMAL(18, 4) NULL')
    _ensure_column(cursor, backend, 'portfolio_transactions', 'take_profit', 'DECIMAL(18, 4) NULL')
    _ensure_column(cursor, backend, 'portfolio_transactions', 'notes', 'VARCHAR(255) NULL')

    _ensure_column(cursor, backend, 'daily_picks_history', 'composite_score', 'FLOAT NULL')
    _ensure_column(cursor, backend, 'daily_picks_history', 'tier', 'VARCHAR(64) NULL')
    _ensure_column(cursor, backend, 'daily_picks_history', 'rationale_json', 'TEXT NULL')
    _ensure_column(cursor, backend, 'daily_picks_history', 'entry_price', 'FLOAT NULL')

    _ensure_column(cursor, backend, 'pick_performance', 'benchmark_percent', 'FLOAT NULL')

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS alert_channels (
            id {auto_pk},
            name VARCHAR(80) NOT NULL,
            channel_type VARCHAR(24) NOT NULL,
            target_url VARCHAR(512) NULL,
            chat_id VARCHAR(120) NULL,
            events VARCHAR(255) NOT NULL DEFAULT 'daily_pick,sell_flag,trade',
            min_score FLOAT NOT NULL DEFAULT 65,
            enabled TINYINT(1) NOT NULL DEFAULT 1,
            created_at DATETIME NOT NULL
        )
    """)

    cursor.execute(f"""
        CREATE TABLE IF NOT EXISTS alert_logs (
            id {auto_pk},
            channel_name VARCHAR(80) NOT NULL,
            channel_type VARCHAR(24) NOT NULL,
            event_type VARCHAR(32) NOT NULL,
            ticker VARCHAR(20) NULL,
            status VARCHAR(24) NOT NULL,
            message VARCHAR(512) NULL,
            created_at DATETIME NOT NULL
        )
    """)

    for p_name in PORTFOLIOS:
        cursor.execute(
            _adapt_sql('SELECT COUNT(*) FROM portfolio_summary WHERE portfolio_name = %s', backend),
            (p_name,),
        )
        if cursor.fetchone()[0] == 0:
            cursor.execute(
                _adapt_sql(
                    'INSERT INTO portfolio_summary (portfolio_name, cash_balance, total_invested, realized_pnl) VALUES (%s, 0, 0, 0)',
                    backend,
                ),
                (p_name,),
            )

    conn.commit()
    cursor.close()
    conn.close()


def seed_starter_data_if_empty():
    """Seeds starter tickers and a default watchlist if the database is empty."""
    for category, tickers in STARTER_LISTS.items():
        if not get_tickers_by_category(category):
            replace_tickers_for_category(tickers, category)

    if not get_watchlist():
        for ticker, note in DEFAULT_WATCHLIST:
            add_to_watchlist(ticker, notes=note)


def save_daily_pick(category, ticker, sentiment_score=None, composite_score=None, tier=None, rationale=None, entry_price=None):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    today_str = datetime.now().strftime('%Y-%m-%d')
    rationale_str = json.dumps(rationale) if isinstance(rationale, (dict, list)) else rationale

    if backend == 'sqlite':
        sql = """
            INSERT INTO daily_picks_history (pick_date, category, ticker, sentiment_score, composite_score, tier, rationale_json, entry_price)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(pick_date, category) DO UPDATE SET
                ticker = excluded.ticker,
                sentiment_score = excluded.sentiment_score,
                composite_score = excluded.composite_score,
                tier = excluded.tier,
                rationale_json = excluded.rationale_json,
                entry_price = excluded.entry_price
        """
    else:
        sql = """
            INSERT INTO daily_picks_history (pick_date, category, ticker, sentiment_score, composite_score, tier, rationale_json, entry_price)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                ticker = VALUES(ticker),
                sentiment_score = VALUES(sentiment_score),
                composite_score = VALUES(composite_score),
                tier = VALUES(tier),
                rationale_json = VALUES(rationale_json),
                entry_price = VALUES(entry_price)
        """
    try:
        cursor.execute(
            sql,
            (today_str, category, ticker, sentiment_score, composite_score, tier, rationale_str, entry_price),
        )
        conn.commit()
    except Exception as err:
        print(f"Error saving daily pick: {err}")
    finally:
        cursor.close()
        conn.close()


def _parse_rationale(raw):
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def get_pick_history_for_category(category, limit=60):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    sql = _adapt_sql(
        """
        SELECT id, pick_date, ticker, sentiment_score, composite_score, tier, rationale_json, entry_price
        FROM daily_picks_history
        WHERE category = %s
        ORDER BY pick_date DESC
        LIMIT %s
        """,
        backend,
    )
    history = []
    try:
        cursor.execute(sql, (category, limit))
        for row in cursor.fetchall():
            history.append({
                'id': row[0],
                'date': _format_date(row[1]),
                'ticker': row[2],
                'sentiment_score': row[3],
                'composite_score': row[4],
                'tier': row[5],
                'rationale': _parse_rationale(row[6]),
                'entry_price': row[7],
            })
    except Exception as err:
        print(f"Error getting pick history: {err}")
    finally:
        cursor.close()
        conn.close()
    return history


def get_pick_history_with_performance(category, limit=60):
    """Returns pick history joined with 7d, 30d, and 90d tracked performance and SPY alpha."""
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    sql = _adapt_sql(
        """
        SELECT
            p.id, p.pick_date, p.ticker, p.sentiment_score, p.composite_score,
            p.tier, p.rationale_json, p.entry_price,
            pp7.performance_percent, pp7.benchmark_percent,
            pp30.performance_percent, pp30.benchmark_percent,
            pp90.performance_percent, pp90.benchmark_percent
        FROM daily_picks_history p
        LEFT JOIN pick_performance pp7 ON p.id = pp7.pick_id AND pp7.days_after_pick = 7
        LEFT JOIN pick_performance pp30 ON p.id = pp30.pick_id AND pp30.days_after_pick = 30
        LEFT JOIN pick_performance pp90 ON p.id = pp90.pick_id AND pp90.days_after_pick = 90
        WHERE p.category = %s
        ORDER BY p.pick_date DESC
        LIMIT %s
        """,
        backend,
    )
    history = []
    try:
        cursor.execute(sql, (category, limit))
        for row in cursor.fetchall():
            def _perf(val, bench):
                if val is None:
                    return None
                alpha = round(val - bench, 2) if bench is not None else None
                return {'return_pct': round(float(val), 2), 'benchmark_pct': round(float(bench), 2) if bench is not None else None, 'alpha_pct': alpha}

            history.append({
                'id': row[0],
                'date': _format_date(row[1]),
                'ticker': row[2],
                'sentiment_score': row[3],
                'composite_score': row[4],
                'tier': row[5],
                'rationale': _parse_rationale(row[6]),
                'entry_price': row[7],
                'performance': {
                    '7d': _perf(row[8], row[9]),
                    '30d': _perf(row[10], row[11]),
                    '90d': _perf(row[12], row[13]),
                },
            })
    except Exception as err:
        print(f"Error getting pick history with performance: {err}")
    finally:
        cursor.close()
        conn.close()
    return history


def get_todays_pick_for_category(category):
    history = get_pick_history_for_category(category, limit=5)
    if not history:
        return None
    today_str = datetime.now().strftime('%Y-%m-%d')
    for pick in history:
        if pick['date'] == today_str:
            return pick
    return None


def get_recently_picked_tickers(category, days=30):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return set()
    cursor = conn.cursor()
    cutoff_date = (datetime.now() - timedelta(days=days)).strftime('%Y-%m-%d')
    sql = _adapt_sql(
        "SELECT ticker FROM daily_picks_history WHERE category = %s AND pick_date > %s",
        backend,
    )
    tickers = set()
    try:
        cursor.execute(sql, (category, cutoff_date))
        tickers = {row[0] for row in cursor.fetchall()}
    except Exception as err:
        print(f"Error getting recent tickers: {err}")
    finally:
        cursor.close()
        conn.close()
    return tickers


def get_tickers_by_category(category):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    cursor.execute(_adapt_sql('SELECT ticker FROM stocks WHERE category = %s', backend), (category,))
    tickers = [item[0] for item in cursor.fetchall()]
    cursor.close()
    conn.close()
    return tickers


def query_stocks(categories=None, sector=None, search=None, min_cap=None, max_price=None, sp500_only=False, limit=300):
    """Queries enriched stocks with SQL filters so screening prioritizes quality over random sampling."""
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    clauses = ["1=1"]
    params = []

    if categories:
        placeholders = ",".join(["%s"] * len(categories))
        clauses.append(f"category IN ({placeholders})")
        params.extend(categories)
    if sector:
        clauses.append("sector = %s")
        params.append(sector)
    if search:
        clauses.append("(UPPER(ticker) LIKE %s OR UPPER(COALESCE(company_name, '')) LIKE %s)")
        like_term = f"%{search.upper()}%"
        params.extend([like_term, like_term])
    if min_cap is not None:
        clauses.append("market_cap >= %s")
        params.append(min_cap)
    if max_price is not None:
        clauses.append("(last_price IS NULL OR last_price <= %s)")
        params.append(max_price)
    if sp500_only:
        clauses.append("is_sp500 = 1")

    where_sql = " AND ".join(clauses)
    sql = _adapt_sql(
        f"""
        SELECT
            ticker,
            MAX(category) AS category,
            MAX(company_name) AS company_name,
            MAX(sector) AS sector,
            MAX(industry) AS industry,
            MAX(market_cap) AS market_cap,
            MAX(is_sp500) AS is_sp500,
            MAX(pe_ratio) AS pe_ratio,
            MAX(dividend_yield) AS dividend_yield,
            MAX(payout_ratio) AS payout_ratio,
            MAX(last_price) AS last_price,
            MAX(avg_volume) AS avg_volume
        FROM stocks
        WHERE {where_sql}
        GROUP BY ticker
        ORDER BY MAX(is_sp500) DESC, COALESCE(MAX(market_cap), 0) DESC, ticker ASC
        LIMIT %s
        """,
        backend,
    )
    params.append(limit)
    rows = []
    try:
        cursor.execute(sql, tuple(params))
        for r in cursor.fetchall():
            rows.append({
                'ticker': r[0],
                'category': r[1],
                'company_name': r[2],
                'sector': r[3],
                'industry': r[4],
                'market_cap': r[5],
                'is_sp500': bool(r[6]),
                'pe_ratio': r[7],
                'dividend_yield': r[8],
                'payout_ratio': r[9],
                'last_price': r[10],
                'avg_volume': r[11],
            })
    except Exception as err:
        print(f"Error querying stocks: {err}")
    finally:
        cursor.close()
        conn.close()
    return rows


def get_stock_metadata_map(tickers):
    """Returns a dict of ticker -> enriched metadata for fast lookup during scoring."""
    if not tickers:
        return {}
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return {}
    cursor = conn.cursor()
    placeholders = ",".join(["%s"] * len(tickers))
    sql = _adapt_sql(
        f"""
        SELECT
            ticker, MAX(company_name), MAX(sector), MAX(industry),
            MAX(market_cap), MAX(is_sp500), MAX(pe_ratio),
            MAX(dividend_yield), MAX(payout_ratio), MAX(last_price), MAX(avg_volume)
        FROM stocks
        WHERE ticker IN ({placeholders})
        GROUP BY ticker
        """,
        backend,
    )
    result = {}
    try:
        cursor.execute(sql, tuple(tickers))
        for r in cursor.fetchall():
            result[r[0]] = {
                'ticker': r[0],
                'company_name': r[1],
                'sector': r[2],
                'industry': r[3],
                'market_cap': r[4],
                'is_sp500': bool(r[5]),
                'pe_ratio': r[6],
                'dividend_yield': r[7],
                'payout_ratio': r[8],
                'last_price': r[9],
                'avg_volume': r[10],
            }
    except Exception as err:
        print(f"Error fetching stock metadata map: {err}")
    finally:
        cursor.close()
        conn.close()
    return result


def get_distinct_sectors():
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT DISTINCT sector FROM stocks WHERE sector IS NOT NULL AND sector != '' ORDER BY sector ASC")
        return [r[0] for r in cursor.fetchall()]
    except Exception:
        return []
    finally:
        cursor.close()
        conn.close()


def get_tickers_needing_enrichment(limit=50):
    """Returns tickers prioritizing unenriched or oldest-enriched records."""
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    sql = _adapt_sql(
        """
        SELECT ticker
        FROM stocks
        GROUP BY ticker
        ORDER BY
            CASE WHEN MAX(last_enriched_at) IS NULL THEN 0 ELSE 1 END ASC,
            MAX(last_enriched_at) ASC,
            MAX(is_sp500) DESC
        LIMIT %s
        """,
        backend,
    )
    try:
        cursor.execute(sql, (limit,))
        return [r[0] for r in cursor.fetchall()]
    except Exception as err:
        print(f"Error fetching tickers needing enrichment: {err}")
        return []
    finally:
        cursor.close()
        conn.close()


def bulk_mark_sp500(sp500_tickers):
    """Marks S&P 500 membership in bulk without waiting for per-ticker API calls."""
    if not sp500_tickers:
        return
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    try:
        cursor.execute("UPDATE stocks SET is_sp500 = 0")
        placeholders = ",".join(["%s"] * len(sp500_tickers))
        cursor.execute(
            _adapt_sql(f"UPDATE stocks SET is_sp500 = 1 WHERE ticker IN ({placeholders})", backend),
            tuple(sp500_tickers),
        )
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error bulk updating S&P 500 flags: {err}")
    finally:
        cursor.close()
        conn.close()


def update_stock_enrichment(
    ticker,
    market_cap=None,
    sector=None,
    is_sp500=None,
    company_name=None,
    industry=None,
    pe_ratio=None,
    dividend_yield=None,
    payout_ratio=None,
    last_price=None,
    avg_volume=None,
):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    sql = _adapt_sql(
        """
        UPDATE stocks
        SET
            market_cap = COALESCE(%s, market_cap),
            sector = COALESCE(%s, sector),
            is_sp500 = COALESCE(%s, is_sp500),
            company_name = COALESCE(%s, company_name),
            industry = COALESCE(%s, industry),
            pe_ratio = COALESCE(%s, pe_ratio),
            dividend_yield = COALESCE(%s, dividend_yield),
            payout_ratio = COALESCE(%s, payout_ratio),
            last_price = COALESCE(%s, last_price),
            avg_volume = COALESCE(%s, avg_volume),
            last_enriched_at = %s
        WHERE ticker = %s
        """,
        backend,
    )
    sp500_val = None if is_sp500 is None else (1 if is_sp500 else 0)
    try:
        cursor.execute(
            sql,
            (
                market_cap, sector, sp500_val, company_name, industry,
                pe_ratio, dividend_yield, payout_ratio, last_price, avg_volume,
                now_str, ticker,
            ),
        )
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error updating enrichment for {ticker}: {err}")
    finally:
        cursor.close()
        conn.close()


def replace_tickers_for_category(tickers, category):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    today_str = datetime.now().strftime('%Y-%m-%d')
    source_url = 'manual_update'
    try:
        cursor.execute(_adapt_sql('DELETE FROM stocks WHERE category = %s', backend), (category,))
        sql = _adapt_sql(
            'INSERT INTO stocks (ticker, category, date_added, source_url, last_seen_date) VALUES (%s, %s, %s, %s, %s)',
            backend,
        )
        data = [(ticker.strip().upper(), category, today_str, source_url, today_str) for ticker in tickers if ticker.strip()]
        cursor.executemany(sql, data)
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Database error during ticker replacement: {e}")
    finally:
        cursor.close()
        conn.close()


def update_tickers_from_source(tickers, category, source_url):
    if not tickers:
        return
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    today_str = datetime.now().strftime('%Y-%m-%d')
    if backend == 'sqlite':
        sql = """
            INSERT INTO stocks (ticker, category, date_added, source_url, last_seen_date)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(ticker, category) DO UPDATE SET
                last_seen_date = excluded.last_seen_date,
                source_url = excluded.source_url
        """
    else:
        sql = """
            INSERT INTO stocks (ticker, category, date_added, source_url, last_seen_date)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE last_seen_date = VALUES(last_seen_date), source_url = VALUES(source_url)
        """
    data = [(ticker, category, today_str, source_url, today_str) for ticker in tickers]
    try:
        cursor.executemany(sql, data)
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Database error during batch ticker update: {err}")
    finally:
        cursor.close()
        conn.close()


def prune_old_tickers(days_old=30):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    cutoff_date = (datetime.now() - timedelta(days=days_old)).strftime('%Y-%m-%d')
    try:
        cursor.execute(_adapt_sql("DELETE FROM stocks WHERE last_seen_date < %s", backend), (cutoff_date,))
        conn.commit()
    except Exception as e:
        print(f"Database error during pruning: {e}")
    finally:
        cursor.close()
        conn.close()


def get_portfolio_summary(portfolio_name):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return (0.0, 0.0)
    cursor = conn.cursor()
    cursor.execute(
        _adapt_sql('SELECT cash_balance, total_invested FROM portfolio_summary WHERE portfolio_name = %s', backend),
        (portfolio_name,),
    )
    summary = cursor.fetchone()
    cursor.close()
    conn.close()
    if summary:
        return (float(summary[0]), float(summary[1]))
    return (0.0, 0.0)


def get_portfolio_summary_detailed(portfolio_name):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return {'cash_balance': 0.0, 'total_invested': 0.0, 'realized_pnl': 0.0}
    cursor = conn.cursor()
    cursor.execute(
        _adapt_sql(
            'SELECT cash_balance, total_invested, COALESCE(realized_pnl, 0) FROM portfolio_summary WHERE portfolio_name = %s',
            backend,
        ),
        (portfolio_name,),
    )
    row = cursor.fetchone()
    cursor.close()
    conn.close()
    if row:
        return {
            'cash_balance': float(row[0]),
            'total_invested': float(row[1]),
            'realized_pnl': float(row[2]),
        }
    return {'cash_balance': 0.0, 'total_invested': 0.0, 'realized_pnl': 0.0}


def get_portfolio_holdings(portfolio_name):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    cursor.execute(
        _adapt_sql(
            """
            SELECT id, ticker, shares, purchase_price, purchase_date, sell_flag,
                   COALESCE(tx_type, 'BUY'), stop_loss, take_profit, notes
            FROM portfolio_transactions
            WHERE portfolio_name = %s
            ORDER BY purchase_date DESC, id DESC
            """,
            backend,
        ),
        (portfolio_name,),
    )
    holdings = cursor.fetchall()
    cursor.close()
    conn.close()
    return [
        {
            'id': h[0],
            'ticker': h[1],
            'shares': float(h[2]),
            'purchase_price': float(h[3]),
            'purchase_date': _format_date(h[4]),
            'sell_flag': bool(h[5]),
            'tx_type': h[6],
            'stop_loss': float(h[7]) if h[7] is not None else None,
            'take_profit': float(h[8]) if h[8] is not None else None,
            'notes': h[9],
        }
        for h in holdings
    ]


def get_aggregated_positions(portfolio_name):
    """
    Computes net open positions per ticker using weighted-average cost basis
    from chronological BUY and SELL transactions.
    """
    txs = list(reversed(get_portfolio_holdings(portfolio_name)))
    positions = {}

    for tx in txs:
        ticker = tx['ticker']
        shares = tx['shares']
        price = tx['purchase_price']
        tx_type = (tx.get('tx_type') or 'BUY').upper()

        pos = positions.setdefault(
            ticker,
            {
                'ticker': ticker,
                'shares': 0.0,
                'cost_basis': 0.0,
                'avg_price': 0.0,
                'first_purchase_date': tx['purchase_date'],
                'last_trade_date': tx['purchase_date'],
                'sell_flag': False,
                'stop_loss': None,
                'take_profit': None,
            },
        )
        pos['last_trade_date'] = tx['purchase_date']

        if tx_type == 'BUY':
            pos['cost_basis'] += shares * price
            pos['shares'] += shares
            pos['avg_price'] = pos['cost_basis'] / pos['shares'] if pos['shares'] > 0 else 0.0
            if tx['sell_flag']:
                pos['sell_flag'] = True
            if tx.get('stop_loss') is not None:
                pos['stop_loss'] = tx['stop_loss']
            if tx.get('take_profit') is not None:
                pos['take_profit'] = tx['take_profit']
        elif tx_type == 'SELL':
            if pos['shares'] > 0:
                sell_qty = min(shares, pos['shares'])
                avg_cost = pos['cost_basis'] / pos['shares']
                pos['shares'] -= sell_qty
                pos['cost_basis'] -= sell_qty * avg_cost
                if pos['shares'] < 1e-8:
                    pos['shares'] = 0.0
                    pos['cost_basis'] = 0.0
                    pos['avg_price'] = 0.0
                    pos['sell_flag'] = False
                else:
                    pos['avg_price'] = pos['cost_basis'] / pos['shares']

    open_positions = [p for p in positions.values() if p['shares'] > 1e-8]
    open_positions.sort(key=lambda p: p['cost_basis'], reverse=True)
    return open_positions


def set_sell_flag(ticker, flag_value):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    try:
        sql = _adapt_sql(
            "UPDATE portfolio_transactions SET sell_flag = %s WHERE ticker = %s AND COALESCE(tx_type, 'BUY') = 'BUY'",
            backend,
        )
        cursor.execute(sql, (1 if flag_value else 0, ticker))
        conn.commit()
    except Exception as e:
        conn.rollback()
        print(f"Database error while setting sell_flag for {ticker}: {e}")
    finally:
        cursor.close()
        conn.close()


def deposit_cash(portfolio_name, amount):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        raise ValueError("Database unavailable")
    cursor = conn.cursor()
    try:
        dec_amount = Decimal(str(amount))
        if dec_amount <= 0:
            raise ValueError("Deposit amount must be positive")
        cursor.execute(
            _adapt_sql('SELECT cash_balance, total_invested FROM portfolio_summary WHERE portfolio_name = %s', backend),
            (portfolio_name,),
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Unknown portfolio '{portfolio_name}'")
        new_cash = Decimal(str(row[0])) + dec_amount
        new_invested = Decimal(str(row[1])) + dec_amount
        cursor.execute(
            _adapt_sql(
                'UPDATE portfolio_summary SET cash_balance = %s, total_invested = %s WHERE portfolio_name = %s',
                backend,
            ),
            (float(new_cash), float(new_invested), portfolio_name),
        )
        conn.commit()
        return {'cash_balance': float(new_cash), 'total_invested': float(new_invested)}
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def execute_investment(
    portfolio_name,
    ticker,
    shares,
    price,
    investment_amount,
    deposit_cash_first=True,
    stop_loss=None,
    take_profit=None,
    notes=None,
):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        raise ValueError("Database unavailable")
    cursor = conn.cursor()
    try:
        lock_clause = ' FOR UPDATE' if backend == 'mysql' else ''
        cursor.execute(
            _adapt_sql(
                f'SELECT cash_balance, total_invested FROM portfolio_summary WHERE portfolio_name = %s{lock_clause}',
                backend,
            ),
            (portfolio_name,),
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Unknown portfolio '{portfolio_name}'")

        cash = Decimal(str(row[0]))
        total_invested = Decimal(str(row[1]))
        dec_investment = Decimal(str(investment_amount))
        dec_shares = Decimal(str(shares))
        dec_price = Decimal(str(price))
        cost = dec_shares * dec_price

        if deposit_cash_first:
            new_cash = cash + dec_investment - cost
            new_total_invested = total_invested + dec_investment
        else:
            if cash + Decimal('0.0001') < cost:
                raise ValueError(f"Insufficient cash (${float(cash):.2f} available, ${float(cost):.2f} required)")
            new_cash = max(Decimal('0'), cash - cost)
            new_total_invested = total_invested

        today_str = datetime.now().strftime('%Y-%m-%d')
        cursor.execute(
            _adapt_sql(
                """
                INSERT INTO portfolio_transactions
                    (portfolio_name, ticker, shares, purchase_price, purchase_date, tx_type, stop_loss, take_profit, notes)
                VALUES (%s, %s, %s, %s, %s, 'BUY', %s, %s, %s)
                """,
                backend,
            ),
            (
                portfolio_name,
                ticker.upper(),
                float(dec_shares),
                float(dec_price),
                today_str,
                float(stop_loss) if stop_loss is not None else None,
                float(take_profit) if take_profit is not None else None,
                notes,
            ),
        )
        cursor.execute(
            _adapt_sql(
                'UPDATE portfolio_summary SET cash_balance = %s, total_invested = %s WHERE portfolio_name = %s',
                backend,
            ),
            (float(new_cash), float(new_total_invested), portfolio_name),
        )
        conn.commit()
    except (InvalidOperation, Exception) as e:
        conn.rollback()
        print(f"Database error or invalid decimal operation during investment for '{portfolio_name}': {e}")
        raise
    finally:
        cursor.close()
        conn.close()


def execute_sell(portfolio_name, ticker, shares, price, notes=None):
    """Sells shares of an open position, credits cash_balance, and records realized P&L."""
    ticker = ticker.upper()
    positions = {p['ticker']: p for p in get_aggregated_positions(portfolio_name)}
    pos = positions.get(ticker)
    if not pos or pos['shares'] <= 0:
        raise ValueError(f"No open position in {ticker} for portfolio '{portfolio_name}'")

    sell_shares = float(shares)
    if sell_shares <= 0:
        raise ValueError("Sell shares must be positive")
    if sell_shares > pos['shares'] + 1e-6:
        raise ValueError(f"Cannot sell {sell_shares:.6f} shares; only {pos['shares']:.6f} available")
    sell_shares = min(sell_shares, pos['shares'])

    sell_price = float(price)
    if sell_price <= 0:
        raise ValueError("Sell price must be positive")

    proceeds = Decimal(str(sell_shares)) * Decimal(str(sell_price))
    cost_basis_sold = Decimal(str(sell_shares)) * Decimal(str(pos['avg_price']))
    realized = proceeds - cost_basis_sold

    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        raise ValueError("Database unavailable")
    cursor = conn.cursor()
    try:
        cursor.execute(
            _adapt_sql(
                'SELECT cash_balance, COALESCE(realized_pnl, 0) FROM portfolio_summary WHERE portfolio_name = %s',
                backend,
            ),
            (portfolio_name,),
        )
        row = cursor.fetchone()
        if not row:
            raise ValueError(f"Unknown portfolio '{portfolio_name}'")

        new_cash = Decimal(str(row[0])) + proceeds
        new_realized = Decimal(str(row[1])) + realized
        today_str = datetime.now().strftime('%Y-%m-%d')

        cursor.execute(
            _adapt_sql(
                """
                INSERT INTO portfolio_transactions
                    (portfolio_name, ticker, shares, purchase_price, purchase_date, tx_type, notes)
                VALUES (%s, %s, %s, %s, %s, 'SELL', %s)
                """,
                backend,
            ),
            (portfolio_name, ticker, sell_shares, sell_price, today_str, notes),
        )
        cursor.execute(
            _adapt_sql(
                'UPDATE portfolio_summary SET cash_balance = %s, realized_pnl = %s WHERE portfolio_name = %s',
                backend,
            ),
            (float(new_cash), float(new_realized), portfolio_name),
        )
        if pos['shares'] - sell_shares < 1e-6:
            cursor.execute(
                _adapt_sql(
                    "UPDATE portfolio_transactions SET sell_flag = 0 WHERE portfolio_name = %s AND ticker = %s",
                    backend,
                ),
                (portfolio_name, ticker),
            )
        conn.commit()
        return {
            'ticker': ticker,
            'shares_sold': sell_shares,
            'sell_price': sell_price,
            'proceeds': float(proceeds),
            'realized_pnl': float(realized),
            'cash_balance': float(new_cash),
        }
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def get_untracked_picks():
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    d7 = (datetime.now() - timedelta(days=7)).strftime('%Y-%m-%d')
    d30 = (datetime.now() - timedelta(days=30)).strftime('%Y-%m-%d')
    d90 = (datetime.now() - timedelta(days=90)).strftime('%Y-%m-%d')
    sql = _adapt_sql(
        """
        SELECT p.id, p.ticker, p.pick_date
        FROM daily_picks_history p
        LEFT JOIN pick_performance pp7 ON p.id = pp7.pick_id AND pp7.days_after_pick = 7
        LEFT JOIN pick_performance pp30 ON p.id = pp30.pick_id AND pp30.days_after_pick = 30
        LEFT JOIN pick_performance pp90 ON p.id = pp90.pick_id AND pp90.days_after_pick = 90
        WHERE
            (p.pick_date <= %s AND pp7.id IS NULL) OR
            (p.pick_date <= %s AND pp30.id IS NULL) OR
            (p.pick_date <= %s AND pp90.id IS NULL)
        """,
        backend,
    )
    picks_to_track = []
    try:
        cursor.execute(sql, (d7, d30, d90))
        for row in cursor.fetchall():
            pick_date = row[2]
            if isinstance(pick_date, str):
                pick_date = datetime.strptime(pick_date[:10], '%Y-%m-%d').date()
            elif isinstance(pick_date, datetime):
                pick_date = pick_date.date()
            picks_to_track.append({'id': row[0], 'ticker': row[1], 'pick_date': pick_date})
    except Exception as e:
        print(f"Error getting untracked picks: {e}")
    finally:
        cursor.close()
        conn.close()
    return picks_to_track


def add_performance_record(pick_id, days_after, performance, benchmark_percent=None):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    today_str = datetime.now().strftime('%Y-%m-%d')
    if backend == 'sqlite':
        sql = """
            INSERT INTO pick_performance (pick_id, days_after_pick, performance_percent, date_checked, benchmark_percent)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(pick_id, days_after_pick) DO UPDATE SET
                performance_percent = excluded.performance_percent,
                date_checked = excluded.date_checked,
                benchmark_percent = excluded.benchmark_percent
        """
    else:
        sql = """
            INSERT INTO pick_performance (pick_id, days_after_pick, performance_percent, date_checked, benchmark_percent)
            VALUES (%s, %s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                performance_percent = VALUES(performance_percent),
                date_checked = VALUES(date_checked),
                benchmark_percent = VALUES(benchmark_percent)
        """
    try:
        cursor.execute(sql, (pick_id, days_after, performance, today_str, benchmark_percent))
        conn.commit()
    except Exception as e:
        print(f"Error adding performance record: {e}")
    finally:
        cursor.close()
        conn.close()


def get_strategy_performance_stats():
    """Aggregates win rate, average return, and alpha vs SPY per category and horizon."""
    conn = get_db_connection()
    if not conn:
        return {'by_category': [], 'recent_tracked': []}
    cursor = conn.cursor()
    by_category = []
    recent_tracked = []
    try:
        cursor.execute("""
            SELECT
                p.category,
                pp.days_after_pick,
                COUNT(*) AS sample_size,
                AVG(pp.performance_percent) AS avg_return,
                AVG(pp.benchmark_percent) AS avg_bench,
                SUM(CASE WHEN pp.performance_percent > 0 THEN 1 ELSE 0 END) AS wins,
                SUM(CASE WHEN pp.benchmark_percent IS NOT NULL AND pp.performance_percent > pp.benchmark_percent THEN 1 ELSE 0 END) AS beat_spy
            FROM pick_performance pp
            JOIN daily_picks_history p ON p.id = pp.pick_id
            GROUP BY p.category, pp.days_after_pick
            ORDER BY p.category, pp.days_after_pick
        """)
        for r in cursor.fetchall():
            count = int(r[2] or 0)
            avg_ret = round(float(r[3]), 2) if r[3] is not None else 0.0
            avg_bench = round(float(r[4]), 2) if r[4] is not None else None
            by_category.append({
                'category': r[0],
                'horizon_days': int(r[1]),
                'count': count,
                'avg_return_pct': avg_ret,
                'avg_benchmark_pct': avg_bench,
                'avg_alpha_pct': round(avg_ret - avg_bench, 2) if avg_bench is not None else None,
                'win_rate_pct': round((int(r[5] or 0) / count) * 100, 1) if count else 0.0,
                'beat_spy_pct': round((int(r[6] or 0) / count) * 100, 1) if (count and avg_bench is not None) else None,
            })

        cursor.execute("""
            SELECT
                p.pick_date, p.category, p.ticker, p.composite_score, p.tier,
                pp.days_after_pick, pp.performance_percent, pp.benchmark_percent
            FROM pick_performance pp
            JOIN daily_picks_history p ON p.id = pp.pick_id
            ORDER BY p.pick_date DESC, pp.days_after_pick ASC
            LIMIT 40
        """)
        for r in cursor.fetchall():
            perf = round(float(r[6]), 2)
            bench = round(float(r[7]), 2) if r[7] is not None else None
            recent_tracked.append({
                'pick_date': _format_date(r[0]),
                'category': r[1],
                'ticker': r[2],
                'composite_score': r[3],
                'tier': r[4],
                'days_after_pick': int(r[5]),
                'performance_pct': perf,
                'benchmark_pct': bench,
                'alpha_pct': round(perf - bench, 2) if bench is not None else None,
            })
    except Exception as err:
        print(f"Error computing strategy performance stats: {err}")
    finally:
        cursor.close()
        conn.close()
    return {'by_category': by_category, 'recent_tracked': recent_tracked}


def get_watchlist():
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, ticker, notes, target_price, added_at FROM watchlists ORDER BY added_at DESC")
        return [
            {
                'id': r[0],
                'ticker': r[1],
                'notes': r[2] or '',
                'target_price': float(r[3]) if r[3] is not None else None,
                'added_at': _format_datetime(r[4]),
            }
            for r in cursor.fetchall()
        ]
    except Exception as err:
        print(f"Error fetching watchlist: {err}")
        return []
    finally:
        cursor.close()
        conn.close()


def add_to_watchlist(ticker, notes=None, target_price=None):
    ticker = ticker.strip().upper()
    if not ticker:
        raise ValueError("Ticker is required")
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    if backend == 'sqlite':
        sql = """
            INSERT INTO watchlists (ticker, notes, target_price, added_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(ticker) DO UPDATE SET
                notes = COALESCE(excluded.notes, watchlists.notes),
                target_price = COALESCE(excluded.target_price, watchlists.target_price)
        """
    else:
        sql = """
            INSERT INTO watchlists (ticker, notes, target_price, added_at)
            VALUES (%s, %s, %s, %s)
            ON DUPLICATE KEY UPDATE
                notes = COALESCE(VALUES(notes), notes),
                target_price = COALESCE(VALUES(target_price), target_price)
        """
    try:
        cursor.execute(sql, (ticker, notes, target_price, now_str))
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error adding {ticker} to watchlist: {err}")
        raise
    finally:
        cursor.close()
        conn.close()


def remove_from_watchlist(ticker):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    try:
        cursor.execute(_adapt_sql("DELETE FROM watchlists WHERE ticker = %s", backend), (ticker.strip().upper(),))
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error removing {ticker} from watchlist: {err}")
    finally:
        cursor.close()
        conn.close()


def start_job_run(job_name):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return None
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    try:
        cursor.execute(
            _adapt_sql("INSERT INTO job_runs (job_name, status, started_at) VALUES (%s, 'running', %s)", backend),
            (job_name, now_str),
        )
        conn.commit()
        return cursor.lastrowid
    except Exception as err:
        print(f"Error starting job run '{job_name}': {err}")
        return None
    finally:
        cursor.close()
        conn.close()


def finish_job_run(job_id, status, summary=None, details=None):
    if not job_id:
        return
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    try:
        cursor.execute(
            _adapt_sql(
                "UPDATE job_runs SET status = %s, finished_at = %s, summary = %s, details = %s WHERE id = %s",
                backend,
            ),
            (status, now_str, summary, details, job_id),
        )
        conn.commit()
    except Exception as err:
        print(f"Error finishing job run #{job_id}: {err}")
    finally:
        cursor.close()
        conn.close()


def get_recent_job_runs(limit=25):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    try:
        cursor.execute(
            _adapt_sql(
                "SELECT id, job_name, status, started_at, finished_at, summary, details FROM job_runs ORDER BY id DESC LIMIT %s",
                backend,
            ),
            (limit,),
        )
        return [
            {
                'id': r[0],
                'job_name': r[1],
                'status': r[2],
                'started_at': _format_datetime(r[3]),
                'finished_at': _format_datetime(r[4]),
                'summary': r[5],
                'details': r[6],
            }
            for r in cursor.fetchall()
        ]
    except Exception as err:
        print(f"Error getting job runs: {err}")
        return []
    finally:
        cursor.close()
        conn.close()


def get_alert_channels():
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT id, name, channel_type, target_url, chat_id, events, min_score, enabled, created_at
            FROM alert_channels
            ORDER BY id DESC
            """
        )
        return [
            {
                'id': r[0],
                'name': r[1],
                'channel_type': r[2],
                'target_url': r[3] or '',
                'chat_id': r[4] or '',
                'events': [e.strip() for e in (r[5] or '').split(',') if e.strip()],
                'min_score': float(r[6]) if r[6] is not None else 65.0,
                'enabled': bool(r[7]),
                'created_at': _format_datetime(r[8]),
            }
            for r in cursor.fetchall()
        ]
    except Exception as err:
        print(f"Error fetching alert channels: {err}")
        return []
    finally:
        cursor.close()
        conn.close()


def create_alert_channel(name, channel_type, target_url=None, chat_id=None, events=None, min_score=65.0, enabled=True):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        raise ValueError("Database unavailable")
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    events_str = ",".join(events) if isinstance(events, list) else (events or 'daily_pick,sell_flag,trade')
    try:
        cursor.execute(
            _adapt_sql(
                """
                INSERT INTO alert_channels (name, channel_type, target_url, chat_id, events, min_score, enabled, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                backend,
            ),
            (name.strip(), channel_type.strip().lower(), target_url, chat_id, events_str, float(min_score), 1 if enabled else 0, now_str),
        )
        conn.commit()
        return cursor.lastrowid
    except Exception:
        conn.rollback()
        raise
    finally:
        cursor.close()
        conn.close()


def toggle_alert_channel(channel_id, enabled):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    try:
        cursor.execute(
            _adapt_sql("UPDATE alert_channels SET enabled = %s WHERE id = %s", backend),
            (1 if enabled else 0, int(channel_id)),
        )
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error toggling alert channel {channel_id}: {err}")
    finally:
        cursor.close()
        conn.close()


def delete_alert_channel(channel_id):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    try:
        cursor.execute(_adapt_sql("DELETE FROM alert_channels WHERE id = %s", backend), (int(channel_id),))
        conn.commit()
    except Exception as err:
        conn.rollback()
        print(f"Error deleting alert channel {channel_id}: {err}")
    finally:
        cursor.close()
        conn.close()


def log_alert_delivery(channel_name, channel_type, event_type, ticker, status, message):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return
    cursor = conn.cursor()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    try:
        cursor.execute(
            _adapt_sql(
                """
                INSERT INTO alert_logs (channel_name, channel_type, event_type, ticker, status, message, created_at)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                """,
                backend,
            ),
            (channel_name[:80], channel_type[:24], event_type[:32], (ticker or '')[:20] or None, status[:24], (message or '')[:500], now_str),
        )
        conn.commit()
    except Exception as err:
        print(f"Error logging alert delivery: {err}")
    finally:
        cursor.close()
        conn.close()


def get_recent_alert_logs(limit=40):
    backend = get_db_backend()
    conn = get_db_connection()
    if not conn:
        return []
    cursor = conn.cursor()
    try:
        cursor.execute(
            _adapt_sql(
                "SELECT id, channel_name, channel_type, event_type, ticker, status, message, created_at FROM alert_logs ORDER BY id DESC LIMIT %s",
                backend,
            ),
            (limit,),
        )
        return [
            {
                'id': r[0],
                'channel_name': r[1],
                'channel_type': r[2],
                'event_type': r[3],
                'ticker': r[4],
                'status': r[5],
                'message': r[6],
                'created_at': _format_datetime(r[7]),
            }
            for r in cursor.fetchall()
        ]
    except Exception as err:
        print(f"Error getting alert logs: {err}")
        return []
    finally:
        cursor.close()
        conn.close()
