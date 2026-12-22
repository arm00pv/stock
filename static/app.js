(() => {
    const BASE = window.APP_BASE_URL || '';

    const CATEGORY_ENDPOINTS = {
        hot_stock: '/api/hot-stock',
        penny_stock: '/api/penny-stock',
        monthly_dividend: '/api/monthly-dividend',
        high_yield_dividend: '/api/high-yield-dividend',
    };

    const state = {
        activeView: 'picks',
        activeCategory: 'hot_stock',
        activePortfolio: 'main',
        activePortfolioSubView: 'positions',
        orderSide: 'BUY',
        drawerSymbol: null,
        drawerPeriod: '6mo',
        showSma50: true,
        showSma200: true,
        chartInstance: null,
        loadedViews: new Set(),
        screenerSectorsLoaded: false,
    };

    // --- Utilities ---
    function esc(val) {
        if (val === null || val === undefined) return '';
        return String(val)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function fmtMoney(n, decimals = 2) {
        if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
        const num = Number(n);
        const sign = num < 0 ? '-' : '';
        return `${sign}$${Math.abs(num).toLocaleString('en-US', {
            minimumFractionDigits: decimals,
            maximumFractionDigits: decimals,
        })}`;
    }

    function fmtSignedMoney(n) {
        if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
        const num = Number(n);
        const sign = num > 0 ? '+' : num < 0 ? '-' : '';
        return `${sign}$${Math.abs(num).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
    }

    function fmtPct(n, signed = true) {
        if (n === null || n === undefined || Number.isNaN(Number(n))) return '—';
        const num = Number(n);
        const sign = signed && num > 0 ? '+' : '';
        return `${sign}${num.toFixed(2)}%`;
    }

    function fmtCap(n) {
        if (!n) return '—';
        const num = Number(n);
        if (num >= 1e12) return `$${(num / 1e12).toFixed(2)}T`;
        if (num >= 1e9) return `$${(num / 1e9).toFixed(2)}B`;
        if (num >= 1e6) return `$${(num / 1e6).toFixed(1)}M`;
        return fmtMoney(num, 0);
    }

    function gradeClass(grade) {
        if (!grade) return 'grade-B';
        const g = String(grade).charAt(0).toUpperCase();
        if (g === 'A') return 'grade-A';
        if (g === 'B') return 'grade-B';
        if (g === 'C') return 'grade-C';
        return 'grade-D';
    }

    function scoreToGrade(score) {
        if (score === null || score === undefined) return '—';
        if (score >= 85) return 'A+';
        if (score >= 75) return 'A';
        if (score >= 65) return 'B+';
        if (score >= 55) return 'B';
        if (score >= 45) return 'C';
        return 'D';
    }

    function showToast(message, type = 'success') {
        const container = document.getElementById('toast-container');
        const el = document.createElement('div');
        el.className = `toast ${type}`;
        el.textContent = message;
        container.appendChild(el);
        setTimeout(() => {
            el.style.opacity = '0';
            el.style.transition = 'opacity 0.25s ease';
            setTimeout(() => el.remove(), 260);
        }, 3800);
    }

    async function apiFetch(path, options = {}) {
        const resp = await fetch(`${BASE}${path}`, options);
        const data = await resp.json().catch(() => ({}));
        if (!resp.ok) {
            throw new Error(data.message || data.error || `HTTP ${resp.status}`);
        }
        return data;
    }

    // --- Top Bar: Market Tape & Countdown ---
    async function loadMarketOverview() {
        try {
            const data = await apiFetch('/api/market-overview');
            const dot = document.getElementById('market-status-dot');
            const statusText = document.getElementById('market-status-text');
            dot.className = `status-dot ${data.market_open ? 'open' : 'closed'}`;
            statusText.textContent = data.market_open ? 'NYSE OPEN' : 'NYSE CLOSED';

            const dbBadge = document.getElementById('nav-db-badge');
            if (dbBadge && data.db_backend) dbBadge.textContent = data.db_backend.toUpperCase();
            const dbInfo = document.getElementById('pipelines-db-info');
            if (dbInfo && data.db_backend) dbInfo.textContent = `Backend: ${data.db_backend.toUpperCase()}`;

            const tape = document.getElementById('market-tape');
            if (data.benchmarks && data.benchmarks.length > 0) {
                tape.innerHTML = data.benchmarks.map(b => {
                    const cls = b.change_pct > 0 ? 'bull' : b.change_pct < 0 ? 'bear' : 'secondary';
                    const priceStr = b.price !== null && b.price !== undefined ? Number(b.price).toFixed(2) : '—';
                    return `
                        <button class="tape-chip" data-inspect="${esc(b.raw_symbol)}" title="${esc(b.label)} — click to chart">
                            <span class="tape-sym mono">${esc(b.symbol)}</span>
                            <span class="tape-price mono">${priceStr}</span>
                            <span class="tape-chg mono ${cls}">${fmtPct(b.change_pct)}</span>
                        </button>
                    `;
                }).join('');
            }
        } catch (err) {
            console.error('Market overview error:', err);
            document.getElementById('market-tape').innerHTML = `<span class="muted" style="font-size:12px;">Market data temporarily offline</span>`;
        }
    }

    function startCountdown() {
        const span = document.getElementById('countdown');
        if (!span) return;
        function tick() {
            const now = new Date();
            const nyNow = new Date(now.toLocaleString('en-US', { timeZone: 'America/New_York' }));
            const nextPick = new Date(nyNow);
            nextPick.setHours(8, 0, 0, 0);
            if (nyNow >= nextPick) nextPick.setDate(nextPick.getDate() + 1);
            const diff = Math.max(0, nextPick.getTime() - nyNow.getTime());
            const h = String(Math.floor(diff / 3600000)).padStart(2, '0');
            const m = String(Math.floor((diff % 3600000) / 60000)).padStart(2, '0');
            const s = String(Math.floor((diff % 60000) / 1000)).padStart(2, '0');
            span.textContent = `${h}h ${m}m ${s}s`;
        }
        tick();
        setInterval(tick, 1000);
    }

    // --- Watchlist ---
    async function loadWatchlist() {
        const box = document.getElementById('watchlist-items');
        try {
            const data = await apiFetch('/api/watchlist');
            const items = data.items || [];
            if (!items.length) {
                box.innerHTML = `<div class="muted" style="font-size:12px; padding:8px;">No symbols tracked yet.</div>`;
                return;
            }
            box.innerHTML = items.map(item => {
                const cls = item.change_pct > 0 ? 'bull' : item.change_pct < 0 ? 'bear' : 'secondary';
                return `
                    <div class="watchlist-row" data-inspect="${esc(item.ticker)}">
                        <div class="watchlist-left">
                            <span class="watchlist-sym mono">${esc(item.ticker)}</span>
                            <span class="watchlist-note">${esc(item.notes || 'Watchlist')}</span>
                        </div>
                        <div class="watchlist-right">
                            <div class="watchlist-quote mono">
                                <div>${item.price ? fmtMoney(item.price) : '—'}</div>
                                <div class="${cls}" style="font-size:11px;">${fmtPct(item.change_pct)}</div>
                            </div>
                            <button class="watchlist-remove" data-remove-watch="${esc(item.ticker)}" title="Remove">×</button>
                        </div>
                    </div>
                `;
            }).join('');
        } catch (err) {
            box.innerHTML = `<div class="muted" style="font-size:12px;">Could not load watchlist.</div>`;
        }
    }

    async function addToWatchlist(ticker, notes = '') {
        const sym = ticker.trim().toUpperCase();
        if (!sym) return;
        try {
            await apiFetch('/api/watchlist', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ticker: sym, notes }),
            });
            showToast(`Added ${sym} to watchlist.`);
            loadWatchlist();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function removeFromWatchlist(ticker) {
        try {
            await apiFetch(`/api/watchlist/${encodeURIComponent(ticker)}`, { method: 'DELETE' });
            showToast(`Removed ${ticker} from watchlist.`);
            loadWatchlist();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    // --- View 1: Daily Picks ---
    function renderFactorBars(breakdown) {
        if (!breakdown || !Object.keys(breakdown).length) return '';
        const maxMap = {
            trend: 30,
            momentum: 25,
            volume: 20,
            quality: 15,
            sentiment: 10,
            yield_quality: 35,
            stability: 20,
            payout_sentiment: 15,
        };
        const labelMap = {
            trend: 'Trend',
            momentum: 'Momentum',
            volume: 'Volume',
            quality: 'Quality',
            sentiment: 'Sentiment',
            yield_quality: 'Yield Quality',
            stability: 'Stability',
            payout_sentiment: 'Payout & Sent.',
        };
        return `
            <div class="factor-bars">
                ${Object.entries(breakdown).map(([k, val]) => {
                    const max = maxMap[k] || 25;
                    const pct = Math.min(100, Math.max(0, (Number(val) / max) * 100));
                    const fillCls = pct >= 70 ? 'bull' : pct >= 45 ? '' : 'amber';
                    return `
                        <div class="factor-item">
                            <div class="factor-label-row">
                                <span>${esc(labelMap[k] || k)}</span>
                                <span class="mono">${Number(val).toFixed(1)}/${max}</span>
                            </div>
                            <div class="bar-track"><div class="bar-fill ${fillCls}" style="width:${pct}%;"></div></div>
                        </div>
                    `;
                }).join('')}
            </div>
        `;
    }

    function renderPerfPill(obj) {
        if (!obj || obj.return_pct === null || obj.return_pct === undefined) {
            return `<span class="perf-pill flat">—</span>`;
        }
        const cls = obj.return_pct > 0 ? 'pos' : obj.return_pct < 0 ? 'neg' : 'flat';
        const alphaTxt = obj.alpha_pct !== null && obj.alpha_pct !== undefined
            ? ` <span style="opacity:0.75;">(α ${obj.alpha_pct > 0 ? '+' : ''}${obj.alpha_pct.toFixed(1)}%)</span>`
            : '';
        return `<span class="perf-pill ${cls}">${fmtPct(obj.return_pct)}${alphaTxt}</span>`;
    }

    async function loadDailyPick(categoryKey, forceRescan = false) {
        state.activeCategory = categoryKey;
        const hero = document.getElementById('featured-pick-panel');
        const candList = document.getElementById('top-candidates-list');
        const histBody = document.getElementById('picks-history-body');
        const rescanBtn = document.getElementById('rescan-btn');

        hero.innerHTML = `<div class="loading-state"><span class="spinner-inline"></span> Screening ${esc(categoryKey.replace(/_/g, ' '))}...</div>`;
        candList.innerHTML = `<div class="loading-state"><span class="spinner-inline"></span></div>`;
        if (forceRescan) rescanBtn.disabled = true;

        try {
            const data = forceRescan
                ? await apiFetch(`/api/picks/${encodeURIComponent(categoryKey)}/rescan`, { method: 'POST' })
                : await apiFetch(CATEGORY_ENDPOINTS[categoryKey]);

            const pick = data.pick || {};
            const rationale = pick.rationale || {};
            const ticker = data.ticker;
            const score = pick.composite_score;
            const grade = rationale.grade || scoreToGrade(score);
            const signals = rationale.signals || [];

            if (!ticker || ticker.includes('No suitable') || ticker.includes('Error:')) {
                hero.innerHTML = `<div class="muted" style="padding:20px;">${esc(ticker || 'No pick available today.')}</div>`;
            } else {
                const chgCls = (rationale.change_pct || 0) > 0 ? 'bull' : (rationale.change_pct || 0) < 0 ? 'bear' : 'secondary';
                hero.innerHTML = `
                    <div class="pick-hero-top">
                        <div>
                            <div class="secondary" style="font-size:11.5px; text-transform:uppercase; letter-spacing:0.06em; margin-bottom:4px;">
                                ${esc(data.display_name || categoryKey)} · Today's Selection
                            </div>
                            <div class="pick-ticker-row">
                                <button class="pick-ticker-btn" data-inspect="${esc(ticker)}">${esc(ticker)}</button>
                                <span class="pick-price-lg mono">${pick.entry_price ? fmtMoney(pick.entry_price) : ''}</span>
                                ${rationale.change_pct !== undefined && rationale.change_pct !== null ? `<span class="mono ${chgCls}" style="font-size:13px; font-weight:600;">${fmtPct(rationale.change_pct)}</span>` : ''}
                            </div>
                            <div class="secondary" style="font-size:12.5px; margin-top:2px;">
                                ${esc(rationale.company_name || '')}${rationale.sector ? ` · ${esc(rationale.sector)}` : ''}
                            </div>
                        </div>
                        <div class="score-badge-box">
                            <div class="score-circle">
                                <span class="score-num mono">${score !== null && score !== undefined ? Number(score).toFixed(1) : '—'}</span>
                                <span class="grade-pill ${gradeClass(grade)}">${esc(grade)}</span>
                            </div>
                            <span class="tier-tag" style="margin-top:6px;">${esc(pick.tier || 'Screened Pick')}</span>
                        </div>
                    </div>

                    ${signals.length ? `
                        <div class="signal-list">
                            ${signals.map(s => `<span class="signal-chip">${esc(s)}</span>`).join('')}
                            ${rationale.rsi ? `<span class="signal-chip mono">RSI ${rationale.rsi}</span>` : ''}
                            ${rationale.dividend_yield ? `<span class="signal-chip mono">Yield ${rationale.dividend_yield}%</span>` : ''}
                        </div>
                    ` : ''}

                    ${renderFactorBars(rationale.breakdown)}

                    <div class="pick-actions">
                        <button class="btn btn-primary" data-inspect="${esc(ticker)}">Open Chart &amp; Deep Dive</button>
                        <button class="btn btn-bull" data-quick-buy="${esc(ticker)}">Paper Buy</button>
                        <button class="btn" data-add-watch="${esc(ticker)}">+ Watchlist</button>
                    </div>
                `;
            }

            // Runner-up candidates
            const cands = data.top_candidates || [];
            if (cands.length) {
                candList.innerHTML = cands.map((c, idx) => {
                    const chgCls = c.change_pct > 0 ? 'bull' : c.change_pct < 0 ? 'bear' : 'secondary';
                    return `
                        <div class="candidate-row" data-inspect="${esc(c.ticker)}">
                            <span class="cand-rank mono">#${idx + 1}</span>
                            <span class="mono" style="font-weight:700; color:var(--accent-blue);">${esc(c.ticker)}</span>
                            <span class="secondary" style="font-size:12px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">
                                ${esc((c.signals || []).slice(0, 2).join(' · ') || c.tier || '')}
                            </span>
                            <span class="mono ${chgCls}" style="font-size:12px;">${fmtMoney(c.price)}</span>
                            <span class="grade-pill ${gradeClass(c.grade)}">${Number(c.composite_score).toFixed(0)}</span>
                        </div>
                    `;
                }).join('');
            } else {
                candList.innerHTML = `<div class="muted" style="font-size:12.5px; padding:12px 4px;">Click "Rescan Now" to view the full live top-5 candidate leaderboard.</div>`;
            }

            // Historical picks table
            const hist = data.history || [];
            if (!hist.length) {
                histBody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center; padding:20px;">No historical picks recorded yet.</td></tr>`;
            } else {
                histBody.innerHTML = hist.map(h => {
                    const sc = h.composite_score;
                    const g = (h.rationale && h.rationale.grade) || scoreToGrade(sc);
                    const perf = h.performance || {};
                    return `
                        <tr>
                            <td class="mono secondary">${esc(h.date)}</td>
                            <td><button class="ticker-link-btn" data-inspect="${esc(h.ticker)}">${esc(h.ticker)}</button></td>
                            <td><span class="signal-chip">${esc(h.tier || 'Daily Pick')}</span></td>
                            <td class="num mono">${sc !== null && sc !== undefined ? `<span class="grade-pill ${gradeClass(g)}">${Number(sc).toFixed(1)}</span>` : '—'}</td>
                            <td class="num mono">${h.entry_price ? fmtMoney(h.entry_price) : '—'}</td>
                            <td class="num">${renderPerfPill(perf['7d'])}</td>
                            <td class="num">${renderPerfPill(perf['30d'])}</td>
                            <td class="num">${renderPerfPill(perf['90d'])}</td>
                            <td class="num">
                                <button class="btn btn-sm" data-inspect="${esc(h.ticker)}">Chart</button>
                            </td>
                        </tr>
                    `;
                }).join('');
            }

            if (forceRescan) showToast(`Rescanned ${data.display_name}: selected ${ticker}.`);
        } catch (err) {
            hero.innerHTML = `<div class="bear" style="padding:16px;">Failed to load daily pick: ${esc(err.message)}</div>`;
            candList.innerHTML = '';
        } finally {
            rescanBtn.disabled = false;
        }
    }

    // --- View 2: Screener ---
    async function runScreener() {
        const tbody = document.getElementById('screener-tbody');
        const countEl = document.getElementById('screener-count');
        const btn = document.getElementById('scr-run-btn');
        tbody.innerHTML = `<tr><td colspan="10"><div class="loading-state"><span class="spinner-inline"></span> Downloading OHLCV &amp; scoring matches...</div></td></tr>`;
        btn.disabled = true;

        const params = new URLSearchParams({
            category: document.getElementById('scr-category').value,
            mode: document.getElementById('scr-mode').value,
            sector: document.getElementById('scr-sector').value,
            max_price: document.getElementById('scr-max-price').value,
            search: document.getElementById('scr-search').value.trim(),
            sp500_only: document.getElementById('scr-sp500').checked ? 'true' : 'false',
            limit: '30',
        });

        try {
            const data = await apiFetch(`/api/screener?${params.toString()}`);
            if (!state.screenerSectorsLoaded && data.sectors && data.sectors.length) {
                const secSelect = document.getElementById('scr-sector');
                const current = secSelect.value;
                secSelect.innerHTML = `<option value="">All Sectors</option>` + data.sectors.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join('');
                secSelect.value = current;
                state.screenerSectorsLoaded = true;
            }

            const rows = data.results || [];
            countEl.textContent = `Showing ${rows.length} ranked of ${data.total_matched} matched`;

            if (!rows.length) {
                tbody.innerHTML = `<tr><td colspan="10" class="muted" style="text-align:center; padding:24px;">No tickers matched your filters.</td></tr>`;
                return;
            }

            tbody.innerHTML = rows.map(r => {
                const chgCls = r.change_pct > 0 ? 'bull' : r.change_pct < 0 ? 'bear' : 'secondary';
                return `
                    <tr>
                        <td>
                            <button class="ticker-link-btn" data-inspect="${esc(r.ticker)}">${esc(r.ticker)}</button>
                            ${r.sector ? `<div class="muted" style="font-size:11px;">${esc(r.sector)}</div>` : ''}
                        </td>
                        <td>
                            <span class="grade-pill ${gradeClass(r.grade)}">${Number(r.composite_score).toFixed(1)} · ${esc(r.grade)}</span>
                        </td>
                        <td><span class="secondary" style="font-size:12px;">${esc(r.tier)}</span></td>
                        <td class="num mono">${fmtMoney(r.price)}</td>
                        <td class="num mono ${chgCls}">${fmtPct(r.change_pct)}</td>
                        <td class="num mono">${r.rsi !== null && r.rsi !== undefined ? r.rsi : '—'}</td>
                        <td class="num mono">${r.rel_volume ? `${r.rel_volume}x` : '—'}</td>
                        <td class="num mono">${r.dividend_yield ? `${r.dividend_yield}%` : '—'}</td>
                        <td>
                            <div style="display:flex; flex-wrap:wrap; gap:4px;">
                                ${(r.signals || []).slice(0, 2).map(s => `<span class="signal-chip" style="padding:2px 6px; font-size:11px;">${esc(s)}</span>`).join('')}
                            </div>
                        </td>
                        <td class="num" style="white-space:nowrap;">
                            <button class="btn btn-sm" data-inspect="${esc(r.ticker)}">Chart</button>
                            <button class="btn btn-sm btn-bull" data-quick-buy="${esc(r.ticker)}">Buy</button>
                        </td>
                    </tr>
                `;
            }).join('');
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="10" class="bear" style="text-align:center; padding:20px;">Screener error: ${esc(err.message)}</td></tr>`;
        } finally {
            btn.disabled = false;
        }
    }

    // --- View 3: Paper Portfolios ---
    async function loadPortfolio(portfolioName) {
        state.activePortfolio = portfolioName;
        document.getElementById('ticket-portfolio-label').textContent = portfolioName;

        const posBody = document.getElementById('portfolio-positions-body');
        posBody.innerHTML = `<tr><td colspan="9"><div class="loading-state"><span class="spinner-inline"></span> Valuing positions...</div></td></tr>`;

        try {
            const data = await apiFetch(`/api/portfolio/${encodeURIComponent(portfolioName)}`);

            // KPI Strip
            const unrlCls = data.unrealized_pnl > 0 ? 'bull' : data.unrealized_pnl < 0 ? 'bear' : '';
            const realCls = data.realized_pnl > 0 ? 'bull' : data.realized_pnl < 0 ? 'bear' : '';
            const totPnlCls = data.total_pnl > 0 ? 'bull' : data.total_pnl < 0 ? 'bear' : 'secondary';
            document.getElementById('portfolio-kpi-strip').innerHTML = `
                <div class="kpi-card">
                    <div class="kpi-label">Total Assets</div>
                    <div class="kpi-value mono">${fmtMoney(data.total_assets)}</div>
                    <div class="kpi-sub mono ${totPnlCls}">${fmtSignedMoney(data.total_pnl)} (${fmtPct(data.total_pnl_pct)})</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Market Value</div>
                    <div class="kpi-value mono">${fmtMoney(data.current_market_value)}</div>
                    <div class="kpi-sub secondary mono">${(data.positions || []).length} open positions</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Unrealized P&amp;L</div>
                    <div class="kpi-value mono ${unrlCls}">${fmtSignedMoney(data.unrealized_pnl)}</div>
                    <div class="kpi-sub secondary">Open cost basis</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Realized P&amp;L</div>
                    <div class="kpi-value mono ${realCls}">${fmtSignedMoney(data.realized_pnl)}</div>
                    <div class="kpi-sub secondary">Closed trades</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Cash Balance</div>
                    <div class="kpi-value mono">${fmtMoney(data.cash_balance)}</div>
                    <div class="kpi-sub secondary mono">Invested: ${fmtMoney(data.total_invested)}</div>
                </div>
            `;

            // Open Positions
            const positions = data.positions || [];
            if (!positions.length) {
                posBody.innerHTML = `<tr><td colspan="9" class="muted" style="text-align:center; padding:24px;">No open positions yet. Use the Order Ticket to place a paper trade.</td></tr>`;
            } else {
                posBody.innerHTML = positions.map(p => {
                    const pnlCls = p.unrealized_pnl > 0 ? 'bull' : p.unrealized_pnl < 0 ? 'bear' : 'secondary';
                    let flagHtml = '<span class="muted">—</span>';
                    if (p.risk_alert === 'STOP_LOSS_HIT') {
                        flagHtml = `<span class="flag-badge">STOP HIT</span>`;
                    } else if (p.risk_alert === 'TAKE_PROFIT_HIT') {
                        flagHtml = `<span class="flag-badge tp">TARGET HIT</span>`;
                    } else if (p.sell_flag) {
                        flagHtml = `<span class="flag-badge">NEG NEWS</span>`;
                    }
                    return `
                        <tr>
                            <td>
                                <button class="ticker-link-btn" data-inspect="${esc(p.ticker)}">${esc(p.ticker)}</button>
                                <div class="muted" style="font-size:11px;">${esc(p.sector)}</div>
                            </td>
                            <td>${flagHtml}</td>
                            <td class="num mono">${Number(p.shares).toFixed(4)}</td>
                            <td class="num mono">${fmtMoney(p.avg_price)}</td>
                            <td class="num mono">
                                ${fmtMoney(p.current_price)}
                                <div class="${p.day_change_pct >= 0 ? 'bull' : 'bear'}" style="font-size:11px;">${fmtPct(p.day_change_pct)}</div>
                            </td>
                            <td class="num mono">${fmtMoney(p.current_value)}</td>
                            <td class="num mono ${pnlCls}">
                                ${fmtSignedMoney(p.unrealized_pnl)}
                                <div style="font-size:11px;">${fmtPct(p.unrealized_pnl_pct)}</div>
                            </td>
                            <td class="num mono secondary">${Number(p.weight_pct).toFixed(1)}%</td>
                            <td class="num">
                                <button class="btn btn-sm btn-bear" data-prefill-sell="${esc(p.ticker)}" data-sell-shares="${p.shares}">Sell</button>
                            </td>
                        </tr>
                    `;
                }).join('');
            }

            // Sector Allocation
            const sectors = data.sector_allocation || [];
            const secEl = document.getElementById('sector-allocation-list');
            if (!sectors.length) {
                secEl.innerHTML = `<div class="muted" style="font-size:13px;">No open positions yet.</div>`;
            } else {
                secEl.innerHTML = sectors.map(s => `
                    <div class="sector-row">
                        <span class="secondary" style="white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(s.sector)}</span>
                        <div class="bar-track"><div class="bar-fill" style="width:${Math.min(100, s.weight_pct)}%;"></div></div>
                        <span class="mono" style="text-align:right;">${s.weight_pct.toFixed(1)}%</span>
                    </div>
                `).join('');
            }

            // Trade Ledger
            const txs = data.holdings || [];
            const txBody = document.getElementById('portfolio-transactions-body');
            if (!txs.length) {
                txBody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No transactions yet.</td></tr>`;
            } else {
                txBody.innerHTML = txs.map(t => {
                    const side = (t.tx_type || 'BUY').toUpperCase();
                    const sideCls = side === 'SELL' ? 'bear' : 'bull';
                    return `
                        <tr>
                            <td class="mono secondary">${esc(t.purchase_date)}</td>
                            <td class="mono ${sideCls}" style="font-weight:700;">${esc(side)}</td>
                            <td><button class="ticker-link-btn" data-inspect="${esc(t.ticker)}">${esc(t.ticker)}</button></td>
                            <td class="num mono">${Number(t.shares).toFixed(4)}</td>
                            <td class="num mono">${fmtMoney(t.purchase_price)}</td>
                            <td class="num mono">${fmtMoney(t.shares * t.purchase_price)}</td>
                            <td class="secondary" style="font-size:12px;">${esc(t.notes || '')}</td>
                        </tr>
                    `;
                }).join('');
            }
        } catch (err) {
            posBody.innerHTML = `<tr><td colspan="9" class="bear" style="text-align:center; padding:20px;">Error loading portfolio: ${esc(err.message)}</td></tr>`;
        }
    }

    function setOrderSide(side) {
        state.orderSide = side;
        document.querySelectorAll('#order-side-tabs .seg-tab').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.side === side);
        });

        const tickerGroup = document.getElementById('order-ticker-group');
        const amountGroup = document.getElementById('order-amount-group');
        const amountLabel = document.getElementById('order-amount-label');
        const sharesGroup = document.getElementById('order-shares-group');
        const riskGroup = document.getElementById('order-risk-group');
        const useCashRow = document.getElementById('order-use-cash-row');
        const sellAllRow = document.getElementById('order-sell-all-row');
        const notesGroup = document.getElementById('order-notes-group');
        const submitBtn = document.getElementById('order-submit-btn');

        if (side === 'BUY') {
            tickerGroup.style.display = 'flex';
            amountGroup.style.display = 'flex';
            amountLabel.textContent = 'Dollar Amount ($)';
            sharesGroup.style.display = 'none';
            riskGroup.style.display = 'grid';
            useCashRow.style.display = 'flex';
            sellAllRow.style.display = 'none';
            notesGroup.style.display = 'flex';
            submitBtn.className = 'btn btn-bull';
            submitBtn.textContent = 'Execute Paper Buy';
        } else if (side === 'SELL') {
            tickerGroup.style.display = 'flex';
            amountGroup.style.display = 'none';
            sharesGroup.style.display = 'flex';
            riskGroup.style.display = 'none';
            useCashRow.style.display = 'none';
            sellAllRow.style.display = 'flex';
            notesGroup.style.display = 'flex';
            submitBtn.className = 'btn btn-bear';
            submitBtn.textContent = 'Execute Paper Sell';
        } else {
            tickerGroup.style.display = 'none';
            amountGroup.style.display = 'flex';
            amountLabel.textContent = 'Deposit Amount ($)';
            sharesGroup.style.display = 'none';
            riskGroup.style.display = 'none';
            useCashRow.style.display = 'none';
            sellAllRow.style.display = 'none';
            notesGroup.style.display = 'none';
            submitBtn.className = 'btn btn-primary';
            submitBtn.textContent = 'Deposit Paper Cash';
        }
    }

    async function submitOrderTicket(evt) {
        evt.preventDefault();
        const submitBtn = document.getElementById('order-submit-btn');
        submitBtn.disabled = true;

        const payload = { action: state.orderSide };
        if (state.orderSide === 'DEPOSIT') {
            payload.amount = parseFloat(document.getElementById('order-amount').value);
        } else if (state.orderSide === 'BUY') {
            payload.ticker = document.getElementById('order-ticker').value.trim().toUpperCase();
            payload.amount = parseFloat(document.getElementById('order-amount').value);
            payload.use_cash = document.getElementById('order-use-cash').checked;
            const sl = document.getElementById('order-stop-loss').value;
            const tp = document.getElementById('order-take-profit').value;
            if (sl) payload.stop_loss = parseFloat(sl);
            if (tp) payload.take_profit = parseFloat(tp);
            payload.notes = document.getElementById('order-notes').value.trim();
        } else if (state.orderSide === 'SELL') {
            payload.ticker = document.getElementById('order-ticker').value.trim().toUpperCase();
            payload.sell_all = document.getElementById('order-sell-all').checked;
            if (!payload.sell_all) {
                payload.shares = parseFloat(document.getElementById('order-shares').value);
            }
            payload.notes = document.getElementById('order-notes').value.trim();
        }

        try {
            const res = await apiFetch(`/api/portfolio/${encodeURIComponent(state.activePortfolio)}/trade`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            showToast(res.message || 'Order executed.');
            document.getElementById('order-notes').value = '';
            document.getElementById('order-stop-loss').value = '';
            document.getElementById('order-take-profit').value = '';
            document.getElementById('order-sell-all').checked = false;
            loadPortfolio(state.activePortfolio);
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            submitBtn.disabled = false;
        }
    }

    // --- View 4: Analytics ---
    async function loadAnalytics() {
        const grid = document.getElementById('analytics-summary-grid');
        const tbody = document.getElementById('analytics-tracked-body');
        try {
            const data = await apiFetch('/api/analytics/performance');
            const stats = data.by_category || [];
            if (!stats.length) {
                grid.innerHTML = `<div class="panel" style="grid-column:1/-1;"><span class="secondary">No 7/30/90-day performance checkpoints recorded yet. Once daily picks reach 7+ days old and the performance tracker runs, win rates and SPY alpha will appear here.</span></div>`;
            } else {
                grid.innerHTML = stats.map(s => {
                    const retCls = s.avg_return_pct > 0 ? 'bull' : s.avg_return_pct < 0 ? 'bear' : '';
                    const alphaCls = (s.avg_alpha_pct || 0) > 0 ? 'bull' : (s.avg_alpha_pct || 0) < 0 ? 'bear' : 'secondary';
                    return `
                        <div class="kpi-card">
                            <div class="kpi-label">${esc(s.category)} · ${s.horizon_days}D Horizon</div>
                            <div class="kpi-value mono ${retCls}">${fmtPct(s.avg_return_pct)}</div>
                            <div class="kpi-sub mono ${alphaCls}">Alpha vs SPY: ${s.avg_alpha_pct !== null ? fmtPct(s.avg_alpha_pct) : '—'}</div>
                            <div class="kpi-sub secondary mono" style="margin-top:4px;">Win Rate: ${s.win_rate_pct}% · n=${s.count}</div>
                        </div>
                    `;
                }).join('');
            }

            const recent = data.recent_tracked || [];
            if (!recent.length) {
                tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center; padding:24px;">No tracked pick outcomes yet.</td></tr>`;
            } else {
                tbody.innerHTML = recent.map(r => `
                    <tr>
                        <td class="mono secondary">${esc(r.pick_date)}</td>
                        <td>${esc(r.category)}</td>
                        <td><button class="ticker-link-btn" data-inspect="${esc(r.ticker)}">${esc(r.ticker)}</button></td>
                        <td class="num mono">${r.composite_score !== null ? Number(r.composite_score).toFixed(1) : '—'}</td>
                        <td class="num mono">${r.days_after_pick}d</td>
                        <td class="num mono ${r.performance_pct >= 0 ? 'bull' : 'bear'}">${fmtPct(r.performance_pct)}</td>
                        <td class="num mono secondary">${r.benchmark_pct !== null ? fmtPct(r.benchmark_pct) : '—'}</td>
                        <td class="num mono ${(r.alpha_pct || 0) >= 0 ? 'bull' : 'bear'}">${r.alpha_pct !== null ? fmtPct(r.alpha_pct) : '—'}</td>
                    </tr>
                `).join('');
            }
        } catch (err) {
            grid.innerHTML = `<div class="bear">Failed to load analytics: ${esc(err.message)}</div>`;
        }
    }

    // --- View 5: Pipelines ---
    async function loadJobs() {
        const tbody = document.getElementById('jobs-history-body');
        try {
            const data = await apiFetch('/api/jobs');
            document.getElementById('active-jobs-badge').textContent = `Active: ${(data.active_jobs || []).length}`;
            document.getElementById('pipelines-db-info').textContent = `Backend: ${(data.db_backend || 'sqlite').toUpperCase()}`;

            const runs = data.recent_runs || [];
            if (!runs.length) {
                tbody.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center; padding:24px;">No background job runs logged yet.</td></tr>`;
                return;
            }
            tbody.innerHTML = runs.map(r => {
                const stCls = r.status === 'completed' ? 'bull' : r.status === 'failed' ? 'bear' : 'amber';
                return `
                    <tr>
                        <td class="mono muted">#${r.id}</td>
                        <td class="mono">${esc(r.job_name)}</td>
                        <td class="mono ${stCls}" style="font-weight:600;">${esc(r.status.toUpperCase())}</td>
                        <td class="mono secondary">${esc(r.started_at || '—')}</td>
                        <td class="mono secondary">${esc(r.finished_at || '—')}</td>
                        <td class="secondary">${esc(r.summary || '')}</td>
                    </tr>
                `;
            }).join('');
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="6" class="bear">Could not load job status.</td></tr>`;
        }
    }

    // --- Stock Inspector Slide-Over Drawer & Chart ---
    function closeInspector() {
        document.getElementById('inspector-drawer').classList.remove('open');
        document.getElementById('drawer-backdrop').classList.remove('open');
        if (state.chartInstance) {
            state.chartInstance.remove();
            state.chartInstance = null;
        }
    }

    function renderFallbackSvgChart(container, candles) {
        if (!candles || !candles.length) {
            container.innerHTML = `<div class="loading-state">No price history available.</div>`;
            return;
        }
        const width = container.clientWidth || 500;
        const height = 290;
        const pad = 28;
        const closes = candles.map(c => c.close);
        const min = Math.min(...closes);
        const max = Math.max(...closes);
        const range = max - min || 1;
        const pts = candles.map((c, i) => {
            const x = pad + (i / Math.max(1, candles.length - 1)) * (width - pad * 2);
            const y = height - pad - ((c.close - min) / range) * (height - pad * 2);
            return `${x.toFixed(1)},${y.toFixed(1)}`;
        }).join(' ');
        const isUp = closes[closes.length - 1] >= closes[0];
        const stroke = isUp ? '#10b981' : '#ef4444';
        container.innerHTML = `
            <svg width="100%" height="${height}" viewBox="0 0 ${width} ${height}">
                <polyline fill="none" stroke="${stroke}" stroke-width="2" points="${pts}" />
                <text x="${pad}" y="18" fill="#94a3b8" font-size="11" font-family="JetBrains Mono, monospace">High: ${fmtMoney(max)} · Low: ${fmtMoney(min)}</text>
            </svg>
        `;
    }

    function renderInteractiveChart(container, chartData) {
        if (state.chartInstance) {
            state.chartInstance.remove();
            state.chartInstance = null;
        }
        container.innerHTML = '';

        if (!window.LightweightCharts || !chartData.candles || !chartData.candles.length) {
            renderFallbackSvgChart(container, chartData.candles);
            return;
        }

        const chart = window.LightweightCharts.createChart(container, {
            width: container.clientWidth || 500,
            height: 290,
            layout: {
                background: { type: 'solid', color: '#0d131b' },
                textColor: '#94a3b8',
                fontFamily: 'JetBrains Mono, monospace',
                fontSize: 11,
            },
            grid: {
                vertLines: { color: 'rgba(226, 232, 240, 0.05)' },
                horzLines: { color: 'rgba(226, 232, 240, 0.05)' },
            },
            crosshair: { mode: 1 },
            rightPriceScale: { borderColor: 'rgba(226, 232, 240, 0.1)' },
            timeScale: { borderColor: 'rgba(226, 232, 240, 0.1)', timeVisible: false },
        });

        const candleSeries = chart.addCandlestickSeries({
            upColor: '#10b981',
            downColor: '#ef4444',
            borderUpColor: '#10b981',
            borderDownColor: '#ef4444',
            wickUpColor: '#10b981',
            wickDownColor: '#ef4444',
        });
        candleSeries.setData(chartData.candles);

        if (chartData.volumes && chartData.volumes.length) {
            const volSeries = chart.addHistogramSeries({
                priceFormat: { type: 'volume' },
                priceScaleId: '',
            });
            volSeries.priceScale().applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
            volSeries.setData(chartData.volumes);
        }

        if (state.showSma50 && chartData.sma50 && chartData.sma50.length) {
            const s50 = chart.addLineSeries({ color: '#f59e0b', lineWidth: 1.5, title: 'SMA50' });
            s50.setData(chartData.sma50);
        }
        if (state.showSma200 && chartData.sma200 && chartData.sma200.length) {
            const s200 = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1.5, title: 'SMA200' });
            s200.setData(chartData.sma200);
        }

        chart.timeScale().fitContent();
        state.chartInstance = chart;
    }

    async function openInspector(symbol, period = state.drawerPeriod) {
        const clean = symbol.trim().toUpperCase();
        if (!clean) return;
        state.drawerSymbol = clean;
        state.drawerPeriod = period;

        document.getElementById('inspector-drawer').classList.add('open');
        document.getElementById('drawer-backdrop').classList.add('open');
        document.getElementById('drawer-ticker').textContent = clean;
        document.getElementById('drawer-company').textContent = 'Loading security profile...';
        document.getElementById('drawer-grade').textContent = '—';
        document.getElementById('drawer-tier').textContent = 'Loading';

        const body = document.getElementById('drawer-body');
        body.innerHTML = `<div class="loading-state"><span class="spinner-inline"></span> Fetching OHLCV, indicators &amp; news for ${esc(clean)}...</div>`;

        try {
            const data = await apiFetch(`/api/ticker/${encodeURIComponent(clean)}?period=${encodeURIComponent(period)}`);
            const a = data.analysis || {};
            const f = data.fundamentals || {};

            document.getElementById('drawer-company').textContent = `${f.company_name || clean} · ${f.sector || 'Equity'}`;
            const gradeEl = document.getElementById('drawer-grade');
            gradeEl.textContent = a.composite_score !== undefined ? `${Number(a.composite_score).toFixed(1)} · ${a.grade}` : '—';
            gradeEl.className = `grade-pill ${gradeClass(a.grade)}`;
            document.getElementById('drawer-tier').textContent = a.tier || 'Market Quote';

            const chgCls = (a.change_pct || 0) > 0 ? 'bull' : (a.change_pct || 0) < 0 ? 'bear' : 'secondary';

            body.innerHTML = `
                <div style="display:flex; align-items:baseline; justify-content:space-between; gap:12px;">
                    <div style="display:flex; align-items:baseline; gap:10px;">
                        <span class="mono" style="font-size:26px; font-weight:700;">${fmtMoney(a.price)}</span>
                        <span class="mono ${chgCls}" style="font-size:14px; font-weight:600;">${fmtPct(a.change_pct)}</span>
                    </div>
                    <a href="https://finance.yahoo.com/quote/${encodeURIComponent(clean)}" target="_blank" rel="noopener" class="secondary" style="font-size:12px;">Yahoo Finance ↗</a>
                </div>

                <div>
                    <div class="chart-toolbar">
                        <div class="seg-tabs" id="drawer-period-tabs">
                            ${['1mo', '3mo', '6mo', '1y'].map(p => `
                                <button class="seg-tab ${p === period ? 'active' : ''}" data-period="${p}" style="padding:4px 10px; font-size:12px;">${p.toUpperCase()}</button>
                            `).join('')}
                        </div>
                        <div style="display:flex; gap:10px; font-size:12px;">
                            <label style="display:inline-flex; align-items:center; gap:4px; cursor:pointer; color:#f59e0b;">
                                <input type="checkbox" id="toggle-sma50" ${state.showSma50 ? 'checked' : ''}> SMA50
                            </label>
                            <label style="display:inline-flex; align-items:center; gap:4px; cursor:pointer; color:#38bdf8;">
                                <input type="checkbox" id="toggle-sma200" ${state.showSma200 ? 'checked' : ''}> SMA200
                            </label>
                        </div>
                    </div>
                    <div id="inspector-chart-stage" class="chart-stage"></div>
                </div>

                ${(a.signals && a.signals.length) ? `
                    <div class="signal-list" style="margin-bottom:0;">
                        ${a.signals.map(s => `<span class="signal-chip">${esc(s)}</span>`).join('')}
                    </div>
                ` : ''}

                ${renderFactorBars(a.breakdown)}

                <div>
                    <div class="nav-section-label" style="padding:0 0 8px;">Key Metrics</div>
                    <div class="fundamentals-grid">
                        <div class="fund-cell"><div class="fund-label">Market Cap</div><div class="fund-val mono">${fmtCap(f.market_cap)}</div></div>
                        <div class="fund-cell"><div class="fund-label">P/E Ratio</div><div class="fund-val mono">${f.pe_ratio ?? '—'}</div></div>
                        <div class="fund-cell"><div class="fund-label">Div Yield</div><div class="fund-val mono">${f.dividend_yield ? `${f.dividend_yield}%` : '—'}</div></div>
                        <div class="fund-cell"><div class="fund-label">RSI (14)</div><div class="fund-val mono">${a.rsi ?? '—'}</div></div>
                        <div class="fund-cell"><div class="fund-label">52W High</div><div class="fund-val mono">${fmtMoney(f.week_52_high)}</div></div>
                        <div class="fund-cell"><div class="fund-label">52W Low</div><div class="fund-val mono">${fmtMoney(f.week_52_low)}</div></div>
                        <div class="fund-cell"><div class="fund-label">Rel Volume</div><div class="fund-val mono">${a.rel_volume ? `${a.rel_volume}x` : '—'}</div></div>
                        <div class="fund-cell"><div class="fund-label">Ann. Vol</div><div class="fund-val mono">${a.volatility_pct ? `${a.volatility_pct}%` : '—'}</div></div>
                    </div>
                </div>

                <div>
                    <div class="nav-section-label" style="padding:0 0 8px;">Latest Headlines</div>
                    <div class="news-list">
                        ${(data.news && data.news.length) ? data.news.map(n => `
                            <a class="news-item" href="${esc(n.url || '#')}" target="_blank" rel="noopener">
                                <div class="news-title">${esc(n.title)}</div>
                                <div class="news-meta">
                                    <span>${esc(n.source)} · ${esc(n.published_at)}</span>
                                    ${n.sentiment !== null && n.sentiment !== undefined ? `<span class="mono ${n.sentiment >= 0 ? 'bull' : 'bear'}">Sent: ${n.sentiment > 0 ? '+' : ''}${n.sentiment}</span>` : ''}
                                </div>
                            </a>
                        `).join('') : `<div class="muted" style="font-size:12.5px;">No recent headlines found.</div>`}
                    </div>
                </div>
            `;

            const stage = document.getElementById('inspector-chart-stage');
            renderInteractiveChart(stage, data.chart || {});

            // Period & overlay bindings
            document.querySelectorAll('#drawer-period-tabs .seg-tab').forEach(btn => {
                btn.addEventListener('click', () => openInspector(clean, btn.dataset.period));
            });
            document.getElementById('toggle-sma50').addEventListener('change', e => {
                state.showSma50 = e.target.checked;
                renderInteractiveChart(stage, data.chart || {});
            });
            document.getElementById('toggle-sma200').addEventListener('change', e => {
                state.showSma200 = e.target.checked;
                renderInteractiveChart(stage, data.chart || {});
            });
        } catch (err) {
            body.innerHTML = `<div class="bear" style="padding:16px;">${esc(err.message)}</div>`;
        }
    }

    // --- View 6: Historical Strategy Backtester ---
    let btChartInstance = null;

    function renderEquityCurve(container, curve) {
        if (btChartInstance) {
            btChartInstance.remove();
            btChartInstance = null;
        }
        container.innerHTML = '';
        if (!curve || !curve.length) {
            container.innerHTML = `<div class="loading-state">No equity points returned.</div>`;
            return;
        }

        if (!window.LightweightCharts) {
            const w = container.clientWidth || 720;
            const h = 310;
            const pad = 28;
            const allVals = curve.flatMap(p => [p.strategy, p.benchmark]);
            const min = Math.min(...allVals);
            const max = Math.max(...allVals);
            const rng = max - min || 1;
            const mapPts = key => curve.map((p, i) => {
                const x = pad + (i / Math.max(1, curve.length - 1)) * (w - pad * 2);
                const y = h - pad - ((p[key] - min) / rng) * (h - pad * 2);
                return `${x.toFixed(1)},${y.toFixed(1)}`;
            }).join(' ');
            container.innerHTML = `
                <svg width="100%" height="${h}" viewBox="0 0 ${w} ${h}">
                    <polyline fill="none" stroke="#38bdf8" stroke-width="1.6" stroke-dasharray="4 3" points="${mapPts('benchmark')}" />
                    <polyline fill="none" stroke="#10b981" stroke-width="2.2" points="${mapPts('strategy')}" />
                </svg>
            `;
            return;
        }

        const chart = window.LightweightCharts.createChart(container, {
            width: container.clientWidth || 720,
            height: 310,
            layout: {
                background: { type: 'solid', color: '#0d131b' },
                textColor: '#94a3b8',
                fontFamily: 'JetBrains Mono, monospace',
                fontSize: 11,
            },
            grid: {
                vertLines: { color: 'rgba(226, 232, 240, 0.05)' },
                horzLines: { color: 'rgba(226, 232, 240, 0.05)' },
            },
            rightPriceScale: { borderColor: 'rgba(226, 232, 240, 0.1)' },
            timeScale: { borderColor: 'rgba(226, 232, 240, 0.1)' },
        });
        const benchLine = chart.addLineSeries({ color: '#38bdf8', lineWidth: 1.5, title: 'SPY' });
        benchLine.setData(curve.map(p => ({ time: p.time, value: p.benchmark })));
        const stratLine = chart.addLineSeries({ color: '#10b981', lineWidth: 2, title: 'Strategy' });
        stratLine.setData(curve.map(p => ({ time: p.time, value: p.strategy })));
        chart.timeScale().fitContent();
        btChartInstance = chart;
    }

    async function runBacktestForm(evt) {
        if (evt) evt.preventDefault();
        const btn = document.getElementById('bt-run-btn');
        const chartEl = document.getElementById('bt-equity-chart');
        const tbody = document.getElementById('bt-trades-body');
        btn.disabled = true;
        chartEl.innerHTML = `<div class="loading-state"><span class="spinner-inline"></span> Running walk-forward simulation...</div>`;

        const payload = {
            category: document.getElementById('bt-category').value,
            mode: document.getElementById('bt-mode').value,
            lookback_days: parseInt(document.getElementById('bt-lookback').value, 10),
            rebalance_days: parseInt(document.getElementById('bt-rebalance').value, 10),
            top_k: parseInt(document.getElementById('bt-topk').value, 10) || 3,
            min_score: parseFloat(document.getElementById('bt-min-score').value) || 60,
            initial_capital: parseFloat(document.getElementById('bt-capital').value) || 10000,
            stop_loss_pct: document.getElementById('bt-sl').value || null,
            take_profit_pct: document.getElementById('bt-tp').value || null,
            tickers: document.getElementById('bt-tickers').value.trim(),
        };

        try {
            const data = await apiFetch('/api/backtest', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            const m = data.metrics;
            const c = data.config;

            document.getElementById('bt-kpi-strip').innerHTML = `
                <div class="kpi-card">
                    <div class="kpi-label">Strategy Return</div>
                    <div class="kpi-value mono ${m.total_return_pct >= 0 ? 'bull' : 'bear'}">${fmtPct(m.total_return_pct)}</div>
                    <div class="kpi-sub secondary mono">CAGR: ${fmtPct(m.cagr_pct)}</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Alpha vs SPY</div>
                    <div class="kpi-value mono ${m.alpha_pct >= 0 ? 'bull' : 'bear'}">${fmtPct(m.alpha_pct)}</div>
                    <div class="kpi-sub secondary mono">SPY: ${fmtPct(m.benchmark_return_pct)}</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Sharpe Ratio</div>
                    <div class="kpi-value mono">${Number(m.sharpe_ratio).toFixed(2)}</div>
                    <div class="kpi-sub secondary mono">PF: ${m.profit_factor}x</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Max Drawdown</div>
                    <div class="kpi-value mono bear">${fmtPct(m.max_drawdown_pct)}</div>
                    <div class="kpi-sub secondary mono">${c.lookback_days} trading days</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Win Rate</div>
                    <div class="kpi-value mono">${m.win_rate_pct}%</div>
                    <div class="kpi-sub secondary mono">${m.total_trades} trades</div>
                </div>
                <div class="kpi-card">
                    <div class="kpi-label">Final Equity</div>
                    <div class="kpi-value mono">${fmtMoney(m.final_equity)}</div>
                    <div class="kpi-sub secondary mono">${c.universe_size} tickers</div>
                </div>
            `;

            renderEquityCurve(chartEl, data.equity_curve);
            document.getElementById('bt-trade-count').textContent = `${m.total_trades} trades (${c.start_date} → ${c.end_date})`;

            const trades = data.trades || [];
            if (!trades.length) {
                tbody.innerHTML = `<tr><td colspan="8" class="muted" style="text-align:center; padding:20px;">No trades triggered under these thresholds (try lowering Min Score).</td></tr>`;
            } else {
                tbody.innerHTML = trades.map(t => `
                    <tr>
                        <td class="mono secondary">${esc(t.entry_date)}</td>
                        <td class="mono secondary">${esc(t.exit_date)}</td>
                        <td><button class="ticker-link-btn" data-inspect="${esc(t.ticker)}">${esc(t.ticker)}</button></td>
                        <td class="num mono">${Number(t.entry_score).toFixed(1)}</td>
                        <td class="num mono">${fmtMoney(t.entry_price)}</td>
                        <td class="num mono">${fmtMoney(t.exit_price)}</td>
                        <td class="num mono ${t.return_pct >= 0 ? 'bull' : 'bear'}">${fmtPct(t.return_pct)}</td>
                        <td><span class="signal-chip">${esc(t.exit_reason)}</span></td>
                    </tr>
                `).join('');
            }
            showToast(`Backtest complete: ${fmtPct(m.total_return_pct)} vs SPY ${fmtPct(m.benchmark_return_pct)}.`);
        } catch (err) {
            chartEl.innerHTML = `<div class="bear" style="padding:20px;">Backtest error: ${esc(err.message)}</div>`;
            showToast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    }

    // --- View 7: Signal Alerts ---
    async function loadAlerts() {
        const chBody = document.getElementById('alerts-channels-body');
        const logBody = document.getElementById('alerts-logs-body');
        try {
            const data = await apiFetch('/api/alerts');
            const channels = data.channels || [];
            if (!channels.length) {
                chBody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No alert channels configured yet. Add Discord, Telegram, or a Webhook on the right.</td></tr>`;
            } else {
                chBody.innerHTML = channels.map(ch => {
                    const isEnv = ch.source === 'env';
                    return `
                        <tr>
                            <td><strong>${esc(ch.name)}</strong> ${isEnv ? '<span class="signal-chip" style="font-size:10px;">ENV</span>' : ''}</td>
                            <td class="mono">${esc(ch.channel_type.toUpperCase())}</td>
                            <td class="mono secondary" style="font-size:11.5px;">${esc(ch.target_preview || '—')}</td>
                            <td class="secondary" style="font-size:11.5px;">${esc((ch.events || []).join(', '))}</td>
                            <td class="num mono">${ch.min_score}</td>
                            <td class="mono ${ch.enabled ? 'bull' : 'muted'}">${ch.enabled ? 'ACTIVE' : 'PAUSED'}</td>
                            <td class="num" style="white-space:nowrap;">
                                <button class="btn btn-sm" data-test-alert="${esc(ch.id)}">Test</button>
                                ${!isEnv ? `
                                    <button class="btn btn-sm" data-toggle-alert="${ch.id}" data-next-enabled="${ch.enabled ? 'false' : 'true'}">${ch.enabled ? 'Pause' : 'Enable'}</button>
                                    <button class="btn btn-sm btn-bear" data-delete-alert="${ch.id}">Del</button>
                                ` : ''}
                            </td>
                        </tr>
                    `;
                }).join('');
            }

            const logs = data.logs || [];
            if (!logs.length) {
                logBody.innerHTML = `<tr><td colspan="6" class="muted" style="text-align:center; padding:20px;">No alerts dispatched yet.</td></tr>`;
            } else {
                logBody.innerHTML = logs.map(l => {
                    const stCls = l.status === 'sent' ? 'bull' : l.status === 'failed' ? 'bear' : 'amber';
                    return `
                        <tr>
                            <td class="mono secondary" style="font-size:11.5px;">${esc(l.created_at)}</td>
                            <td>${esc(l.channel_name)}</td>
                            <td class="mono secondary">${esc(l.event_type)}</td>
                            <td class="mono">${esc(l.ticker || '—')}</td>
                            <td class="mono ${stCls}" style="font-weight:600;">${esc(l.status.toUpperCase())}</td>
                            <td class="secondary" style="font-size:12px;">${esc(l.message || '')}</td>
                        </tr>
                    `;
                }).join('');
            }
        } catch (err) {
            chBody.innerHTML = `<tr><td colspan="7" class="bear">Failed to load alerts: ${esc(err.message)}</td></tr>`;
        }
    }

    async function submitAlertChannel(evt) {
        evt.preventDefault();
        const events = Array.from(document.querySelectorAll('input[name="al-event"]:checked')).map(cb => cb.value);
        const payload = {
            name: document.getElementById('al-name').value.trim(),
            channel_type: document.getElementById('al-type').value,
            target_url: document.getElementById('al-target').value.trim(),
            chat_id: document.getElementById('al-chat-id').value.trim(),
            min_score: parseFloat(document.getElementById('al-min-score').value) || 65,
            events,
        };
        try {
            const res = await apiFetch('/api/alerts/channels', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            showToast(res.message || 'Alert channel saved.');
            document.getElementById('alert-channel-form').reset();
            loadAlerts();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function triggerTestAlert(channelId = null) {
        try {
            const res = await apiFetch('/api/alerts/test', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(channelId ? { channel_id: channelId } : {}),
            });
            const count = (res.results || []).length;
            showToast(count ? `Dispatched test signal to ${count} channel(s).` : 'No active channels configured — logged in audit table.');
            loadAlerts();
        } catch (err) {
            showToast(err.message, 'error');
        }
    }

    async function triggerDailyDigest() {
        const btn = document.getElementById('alerts-digest-btn');
        btn.disabled = true;
        try {
            const res = await apiFetch('/api/alerts/digest', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ compute_missing: false }),
            });
            showToast(res.summary || 'Daily digest sent.');
            loadAlerts();
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    }

    async function submitCustomAlertMessage(evt) {
        evt.preventDefault();
        const btn = document.getElementById('al-msg-send-btn');
        btn.disabled = true;
        const payload = {
            title: document.getElementById('al-msg-title').value.trim(),
            ticker: document.getElementById('al-msg-ticker').value.trim().toUpperCase(),
            message: document.getElementById('al-msg-body').value.trim(),
            severity: document.getElementById('al-msg-severity').value,
        };
        try {
            const res = await apiFetch('/api/alerts/send', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            showToast(res.message || 'Custom message sent.');
            document.getElementById('alert-custom-form').reset();
            loadAlerts();
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    }

    // --- View 8: Alpaca Paper Broker ---
    async function loadBroker() {
        const unconf = document.getElementById('broker-unconfigured-panel');
        const connWrap = document.getElementById('broker-connected-wrap');
        const modeBadge = document.getElementById('broker-mode-badge');
        const posBody = document.getElementById('broker-positions-body');
        const ordBody = document.getElementById('broker-orders-body');

        try {
            const data = await apiFetch('/api/broker/alpaca');
            modeBadge.textContent = (data.mode || 'paper').toUpperCase();

            if (!data.configured) {
                unconf.style.display = 'block';
                connWrap.style.opacity = '0.55';
                posBody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">Configure ALPACA_API_KEY &amp; ALPACA_SECRET_KEY in .env to sync live Alpaca positions.</td></tr>`;
                ordBody.innerHTML = `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No Alpaca orders yet.</td></tr>`;
                return;
            }

            unconf.style.display = 'none';
            connWrap.style.opacity = '1';
            const a = data.account || {};
            const dayCls = (a.day_pnl || 0) >= 0 ? 'bull' : 'bear';

            document.getElementById('broker-kpi-strip').innerHTML = `
                <div class="kpi-card"><div class="kpi-label">Equity</div><div class="kpi-value mono">${fmtMoney(a.equity)}</div><div class="kpi-sub secondary mono">${esc(a.account_number || '')}</div></div>
                <div class="kpi-card"><div class="kpi-label">Buying Power</div><div class="kpi-value mono">${fmtMoney(a.buying_power)}</div><div class="kpi-sub secondary mono">${esc(a.currency || 'USD')}</div></div>
                <div class="kpi-card"><div class="kpi-label">Cash</div><div class="kpi-value mono">${fmtMoney(a.cash)}</div><div class="kpi-sub secondary mono">Available</div></div>
                <div class="kpi-card"><div class="kpi-label">Day P&amp;L</div><div class="kpi-value mono ${dayCls}">${fmtSignedMoney(a.day_pnl)}</div><div class="kpi-sub mono ${dayCls}">${fmtPct(a.day_pnl_pct)}</div></div>
                <div class="kpi-card"><div class="kpi-label">Status</div><div class="kpi-value mono bull">${esc(a.status || 'ACTIVE')}</div><div class="kpi-sub secondary mono">${esc((data.mode || 'paper').toUpperCase())}</div></div>
            `;

            const positions = data.positions || [];
            posBody.innerHTML = positions.length ? positions.map(p => `
                <tr>
                    <td><button class="ticker-link-btn" data-inspect="${esc(p.symbol)}">${esc(p.symbol)}</button></td>
                    <td class="num mono">${Number(p.qty).toFixed(4)}</td>
                    <td class="num mono">${fmtMoney(p.avg_entry_price)}</td>
                    <td class="num mono">${fmtMoney(p.current_price)}</td>
                    <td class="num mono">${fmtMoney(p.market_value)}</td>
                    <td class="num mono ${p.unrealized_pl >= 0 ? 'bull' : 'bear'}">${fmtSignedMoney(p.unrealized_pl)} (${fmtPct(p.unrealized_plpc)})</td>
                    <td class="num"><button class="btn btn-sm btn-bear" data-alpaca-close="${esc(p.symbol)}">Close</button></td>
                </tr>
            `).join('') : `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No open Alpaca positions.</td></tr>`;

            const orders = data.orders || [];
            ordBody.innerHTML = orders.length ? orders.map(o => {
                const openStatuses = ['NEW', 'ACCEPTED', 'PENDING_NEW', 'PARTIALLY_FILLED'];
                const canCancel = openStatuses.includes(o.status);
                const sizeTxt = o.qty ? `${o.qty} sh` : (o.notional ? fmtMoney(o.notional) : '—');
                return `
                    <tr>
                        <td class="mono secondary" style="font-size:11.5px;">${esc(o.submitted_at)}</td>
                        <td class="mono ${o.side === 'BUY' ? 'bull' : 'bear'}" style="font-weight:700;">${esc(o.side)}</td>
                        <td><button class="ticker-link-btn" data-inspect="${esc(o.symbol)}">${esc(o.symbol)}</button></td>
                        <td class="mono secondary">${esc(o.type)}</td>
                        <td class="num mono">${esc(sizeTxt)}</td>
                        <td class="mono secondary">${esc(o.status)}</td>
                        <td class="num">${canCancel ? `<button class="btn btn-sm btn-bear" data-alpaca-cancel="${esc(o.id)}">Cancel</button>` : '<span class="muted">—</span>'}</td>
                    </tr>
                `;
            }).join('') : `<tr><td colspan="7" class="muted" style="text-align:center; padding:20px;">No recent Alpaca orders.</td></tr>`;
        } catch (err) {
            unconf.style.display = 'none';
            posBody.innerHTML = `<tr><td colspan="7" class="bear" style="text-align:center; padding:20px;">Alpaca sync error: ${esc(err.message)}</td></tr>`;
        }
    }

    async function submitAlpacaOrder(evt) {
        evt.preventDefault();
        const btn = document.getElementById('alp-submit-btn');
        btn.disabled = true;
        const payload = {
            symbol: document.getElementById('alp-symbol').value.trim().toUpperCase(),
            side: document.getElementById('alp-side').value,
            order_type: document.getElementById('alp-type').value,
            notional: document.getElementById('alp-notional').value || null,
            qty: document.getElementById('alp-qty').value || null,
            limit_price: document.getElementById('alp-limit').value || null,
            stop_loss: document.getElementById('alp-sl').value || null,
            take_profit: document.getElementById('alp-tp').value || null,
        };
        try {
            const res = await apiFetch('/api/broker/alpaca/order', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(payload),
            });
            showToast(res.message || 'Alpaca order submitted.');
            document.getElementById('alpaca-order-form').reset();
            loadBroker();
        } catch (err) {
            showToast(err.message, 'error');
        } finally {
            btn.disabled = false;
        }
    }

    // --- Navigation & Lazy Loading ---
    function switchView(viewName) {
        state.activeView = viewName;
        document.querySelectorAll('.nav-btn').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.view === viewName);
        });
        document.querySelectorAll('.view-section').forEach(sec => {
            sec.classList.toggle('active', sec.id === `view-${viewName}`);
        });

        if (!state.loadedViews.has(viewName)) {
            state.loadedViews.add(viewName);
            if (viewName === 'picks') loadDailyPick(state.activeCategory);
            if (viewName === 'screener') runScreener();
            if (viewName === 'portfolios') loadPortfolio(state.activePortfolio);
            if (viewName === 'analytics') loadAnalytics();
            if (viewName === 'pipelines') loadJobs();
            if (viewName === 'alerts') loadAlerts();
            if (viewName === 'broker') loadBroker();
        }
    }

    function jumpToQuickBuy(ticker) {
        closeInspector();
        switchView('portfolios');
        setOrderSide('BUY');
        document.getElementById('order-ticker').value = ticker;
        document.getElementById('order-amount').focus();
    }

    // --- Event Listeners ---
    function bindEvents() {
        // Sidebar nav
        document.querySelectorAll('.nav-btn').forEach(btn => {
            btn.addEventListener('click', () => switchView(btn.dataset.view));
        });

        // Quick search
        document.getElementById('quick-search-form').addEventListener('submit', evt => {
            evt.preventDefault();
            const input = document.getElementById('quick-search-input');
            const sym = input.value.trim().toUpperCase();
            if (sym) {
                openInspector(sym);
                input.value = '';
            }
        });

        // Watchlist add
        document.getElementById('watchlist-add-form').addEventListener('submit', evt => {
            evt.preventDefault();
            const input = document.getElementById('watchlist-ticker-input');
            if (input.value.trim()) {
                addToWatchlist(input.value.trim());
                input.value = '';
            }
        });

        // Category tabs & rescan
        document.querySelectorAll('#pick-category-tabs .seg-tab').forEach(btn => {
            btn.addEventListener('click', () => {
                document.querySelectorAll('#pick-category-tabs .seg-tab').forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
                loadDailyPick(btn.dataset.category);
            });
        });
        document.getElementById('rescan-btn').addEventListener('click', () => loadDailyPick(state.activeCategory, true));

        // Screener form
        document.getElementById('screener-filter-form').addEventListener('submit', evt => {
            evt.preventDefault();
            runScreener();
        });

        // Backtester form
        document.getElementById('backtest-form').addEventListener('submit', runBacktestForm);

        // Alerts form & provider toggle
        document.getElementById('alert-channel-form').addEventListener('submit', submitAlertChannel);
        document.getElementById('alert-custom-form').addEventListener('submit', submitCustomAlertMessage);
        document.getElementById('alerts-digest-btn').addEventListener('click', triggerDailyDigest);
        document.getElementById('alerts-test-all-btn').addEventListener('click', () => triggerTestAlert());
        document.getElementById('al-type').addEventListener('change', e => {
            const t = e.target.value;
            const chatGroup = document.getElementById('al-chat-group');
            const label = document.getElementById('al-target-label');
            const input = document.getElementById('al-target');
            if (t === 'telegram') {
                chatGroup.style.display = 'flex';
                label.textContent = 'Telegram Bot Token';
                input.placeholder = '123456:ABC-DEF...';
            } else if (t === 'discord') {
                chatGroup.style.display = 'none';
                label.textContent = 'Discord Webhook URL';
                input.placeholder = 'https://discord.com/api/webhooks/...';
            } else {
                chatGroup.style.display = 'none';
                label.textContent = 'Webhook Endpoint URL';
                input.placeholder = 'https://hooks.slack.com/...';
            }
        });

        // Alpaca Broker controls
        document.getElementById('refresh-broker-btn').addEventListener('click', loadBroker);
        document.getElementById('alpaca-order-form').addEventListener('submit', submitAlpacaOrder);
        document.getElementById('alp-type').addEventListener('change', e => {
            document.getElementById('alp-limit-group').style.display = e.target.value === 'limit' ? 'flex' : 'none';
        });

        // Portfolio selector tabs
        document.querySelectorAll('#portfolio-tabs .seg-tab').forEach(btn => {
            btn.addEventListener('click', () => {
                document.querySelectorAll('#portfolio-tabs .seg-tab').forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
                loadPortfolio(btn.dataset.portfolio);
            });
        });

        // Portfolio positions vs ledger sub-tabs
        document.querySelectorAll('#portfolio-subview-tabs .seg-tab').forEach(btn => {
            btn.addEventListener('click', () => {
                document.querySelectorAll('#portfolio-subview-tabs .seg-tab').forEach(b => b.classList.remove('active'));
                btn.classList.add('active');
                const sub = btn.dataset.subview;
                document.getElementById('portfolio-positions-wrap').style.display = sub === 'positions' ? 'block' : 'none';
                document.getElementById('portfolio-transactions-wrap').style.display = sub === 'transactions' ? 'block' : 'none';
            });
        });

        // Order side tabs & submit
        document.querySelectorAll('#order-side-tabs .seg-tab').forEach(btn => {
            btn.addEventListener('click', () => setOrderSide(btn.dataset.side));
        });
        document.getElementById('order-ticket-form').addEventListener('submit', submitOrderTicket);

        // Analytics & Jobs refresh
        document.getElementById('refresh-analytics-btn').addEventListener('click', loadAnalytics);
        document.getElementById('refresh-jobs-btn').addEventListener('click', loadJobs);

        // Drawer controls
        document.getElementById('drawer-close-btn').addEventListener('click', closeInspector);
        document.getElementById('drawer-backdrop').addEventListener('click', closeInspector);
        document.getElementById('drawer-buy-btn').addEventListener('click', () => {
            if (state.drawerSymbol) jumpToQuickBuy(state.drawerSymbol);
        });
        document.getElementById('drawer-watch-btn').addEventListener('click', () => {
            if (state.drawerSymbol) addToWatchlist(state.drawerSymbol);
        });
        document.addEventListener('keydown', evt => {
            if (evt.key === 'Escape') closeInspector();
        });

        // Delegated clicks across dynamic tables/cards/watchlist
        document.addEventListener('click', async evt => {
            const removeBtn = evt.target.closest('[data-remove-watch]');
            if (removeBtn) {
                evt.stopPropagation();
                removeFromWatchlist(removeBtn.dataset.removeWatch);
                return;
            }
            const quickBuy = evt.target.closest('[data-quick-buy]');
            if (quickBuy) {
                evt.stopPropagation();
                jumpToQuickBuy(quickBuy.dataset.quickBuy);
                return;
            }
            const addWatch = evt.target.closest('[data-add-watch]');
            if (addWatch) {
                evt.stopPropagation();
                addToWatchlist(addWatch.dataset.addWatch);
                return;
            }
            const prefillSell = evt.target.closest('[data-prefill-sell]');
            if (prefillSell) {
                evt.stopPropagation();
                setOrderSide('SELL');
                document.getElementById('order-ticker').value = prefillSell.dataset.prefillSell;
                document.getElementById('order-shares').value = Number(prefillSell.dataset.sellShares).toFixed(4);
                document.getElementById('order-shares').focus();
                return;
            }
            const testAlertBtn = evt.target.closest('[data-test-alert]');
            if (testAlertBtn) {
                evt.stopPropagation();
                triggerTestAlert(testAlertBtn.dataset.testAlert);
                return;
            }
            const toggleAlertBtn = evt.target.closest('[data-toggle-alert]');
            if (toggleAlertBtn) {
                evt.stopPropagation();
                try {
                    await apiFetch(`/api/alerts/channels/${toggleAlertBtn.dataset.toggleAlert}`, {
                        method: 'PATCH',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ enabled: toggleAlertBtn.dataset.nextEnabled === 'true' }),
                    });
                    loadAlerts();
                } catch (err) { showToast(err.message, 'error'); }
                return;
            }
            const delAlertBtn = evt.target.closest('[data-delete-alert]');
            if (delAlertBtn) {
                evt.stopPropagation();
                try {
                    await apiFetch(`/api/alerts/channels/${delAlertBtn.dataset.deleteAlert}`, { method: 'DELETE' });
                    showToast('Deleted alert channel.');
                    loadAlerts();
                } catch (err) { showToast(err.message, 'error'); }
                return;
            }
            const alpClose = evt.target.closest('[data-alpaca-close]');
            if (alpClose) {
                evt.stopPropagation();
                try {
                    const res = await apiFetch(`/api/broker/alpaca/position/${encodeURIComponent(alpClose.dataset.alpacaClose)}`, { method: 'DELETE' });
                    showToast(res.message || 'Closing Alpaca position.');
                    loadBroker();
                } catch (err) { showToast(err.message, 'error'); }
                return;
            }
            const alpCancel = evt.target.closest('[data-alpaca-cancel]');
            if (alpCancel) {
                evt.stopPropagation();
                try {
                    await apiFetch(`/api/broker/alpaca/order/${encodeURIComponent(alpCancel.dataset.alpacaCancel)}`, { method: 'DELETE' });
                    showToast('Order cancelled.');
                    loadBroker();
                } catch (err) { showToast(err.message, 'error'); }
                return;
            }
            const inspectEl = evt.target.closest('[data-inspect]');
            if (inspectEl) {
                openInspector(inspectEl.dataset.inspect);
            }
        });
    }

    document.addEventListener('DOMContentLoaded', () => {
        bindEvents();
        startCountdown();
        loadMarketOverview();
        loadWatchlist();
        // Lazy-load only the active view on startup (eliminates 8-request stampede)
        state.loadedViews.add('picks');
        loadDailyPick('hot_stock');
    });
})();
