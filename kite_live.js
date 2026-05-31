/**
 * kite_live.js - Live Trading Dashboard Module
 * Handles Kite Connect auth flow, bot controls, and real-time P&L display
 */

const LIVE_API = 'http://127.0.0.1:8000/api/kite';

// ─── State ───────────────────────────────────────
let liveChart = null;
let liveCandleSeries = null;
let livePollingInterval = null;
let kiteStatus = {
    connected: false,
    bot_running: false,
    paper_trading: true
};

// ─── Initialize ──────────────────────────────────
function initLiveTrading() {
    initLiveChart();
    setupLiveEventListeners();
    pollLiveStatus();
    // Poll every 5 seconds
    livePollingInterval = setInterval(pollAllLiveData, 5000);
}

// ═══════════════════════════════════════════════
// 1. KITE CHART
// ═══════════════════════════════════════════════
function initLiveChart() {
    const container = document.getElementById('live-chart-viewport');
    if (!container || liveChart) return;

    liveChart = LightweightCharts.createChart(container, {
        width: container.clientWidth,
        height: 320,
        layout: {
            background: { type: 'solid', color: 'transparent' },
            textColor: '#a69bbd',
            fontSize: 12,
            fontFamily: 'Inter',
        },
        grid: {
            vertLines: { color: 'rgba(255,255,255,0.03)' },
            horzLines: { color: 'rgba(255,255,255,0.03)' },
        },
        crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
        rightPriceScale: { borderColor: 'rgba(255,255,255,0.08)' },
        timeScale: { borderColor: 'rgba(255,255,255,0.08)', timeVisible: true },
    });

    liveCandleSeries = liveChart.addSeries(LightweightCharts.CandlestickSeries, {
        upColor: '#00f0a8', downColor: '#ff477e',
        borderUpColor: '#00f0a8', borderDownColor: '#ff477e',
        wickUpColor: '#00f0a8', wickDownColor: '#ff477e',
    });

    window.addEventListener('resize', () => {
        if (liveChart) liveChart.resize(container.clientWidth, 320);
    });
}

// ═══════════════════════════════════════════════
// 2. EVENT LISTENERS
// ═══════════════════════════════════════════════
function setupLiveEventListeners() {
    // Save credentials form
    document.getElementById('save-creds-btn')?.addEventListener('click', saveCredentials);

    // Login with Kite button
    document.getElementById('kite-login-btn')?.addEventListener('click', openKiteLogin);

    // Access token paste
    document.getElementById('set-token-btn')?.addEventListener('click', setAccessToken);

    // Paper trading toggle
    document.getElementById('paper-mode-toggle')?.addEventListener('change', (e) => {
        const badge = document.getElementById('paper-mode-badge');
        if (e.target.checked) {
            badge.textContent = '📄 PAPER MODE';
            badge.className = 'mode-badge paper';
        } else {
            badge.textContent = '🔴 LIVE MODE';
            badge.className = 'mode-badge live';
        }
    });

    // Start bot button
    document.getElementById('start-bot-btn')?.addEventListener('click', startBot);

    // Stop bot button
    document.getElementById('stop-bot-btn')?.addEventListener('click', stopBot);
}

// ═══════════════════════════════════════════════
// 3. CREDENTIALS
// ═══════════════════════════════════════════════
async function saveCredentials() {
    const apiKey    = document.getElementById('live-api-key').value.trim();
    const apiSecret = document.getElementById('live-api-secret').value.trim();
    const paperMode = document.getElementById('paper-mode-toggle').checked;
    const maxLoss   = parseFloat(document.getElementById('max-daily-loss').value) || 5000;
    const lots      = parseInt(document.getElementById('live-lots').value) || 1;

    if (!apiKey || !apiSecret) {
        showLiveAlert('Please enter both API Key and API Secret.', 'error');
        return;
    }

    try {
        const res = await fetch(`${LIVE_API}/save-credentials`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                api_key: apiKey,
                api_secret: apiSecret,
                paper_trading: paperMode,
                max_daily_loss: maxLoss,
                lot_size: lots
            })
        });
        const data = await res.json();
        showLiveAlert('✅ ' + data.message, 'success');
        pollLiveStatus();
    } catch (err) {
        showLiveAlert('❌ Failed to save credentials: ' + err.message, 'error');
    }
}

// ═══════════════════════════════════════════════
// 4. KITE AUTH FLOW
// ═══════════════════════════════════════════════
async function openKiteLogin() {
    try {
        const res  = await fetch(`${LIVE_API}/login-url`);
        const data = await res.json();
        if (data.login_url) {
            // Open Kite login in new popup window
            const popup = window.open(data.login_url, 'kite_login', 'width=520,height=680,scrollbars=yes');
            showLiveAlert('🔐 Kite login opened. After authenticating, paste the access token below.', 'info');

            // Poll for token callback
            const checkClosed = setInterval(() => {
                if (popup && popup.closed) {
                    clearInterval(checkClosed);
                    pollLiveStatus();
                }
            }, 1000);
        } else {
            showLiveAlert('❌ Could not get login URL. Check your API Key.', 'error');
        }
    } catch (err) {
        showLiveAlert('❌ Backend error: ' + err.message + ' — Is backend.py running?', 'error');
    }
}

async function setAccessToken() {
    const token = document.getElementById('access-token-input')?.value.trim();
    if (!token) {
        showLiveAlert('Please paste your access token.', 'error');
        return;
    }
    try {
        const res  = await fetch(`${LIVE_API}/set-access-token`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ access_token: token })
        });
        const data = await res.json();
        if (data.status === 'connected') {
            showLiveAlert('✅ Connected to Kite!', 'success');
            pollLiveStatus();
        }
    } catch (err) {
        showLiveAlert('❌ ' + err.message, 'error');
    }
}

// ═══════════════════════════════════════════════
// 5. BOT CONTROLS
// ═══════════════════════════════════════════════
async function startBot() {
    const strategy   = document.getElementById('live-strategy').value;
    const fastEma    = parseInt(document.getElementById('live-fast-ema').value);
    const slowEma    = parseInt(document.getElementById('live-slow-ema').value);
    const orbMins    = parseInt(document.getElementById('live-orb-minutes').value);
    const sl         = parseFloat(document.getElementById('live-stop-loss').value);
    const tp         = parseFloat(document.getElementById('live-take-profit').value);
    const strike     = document.getElementById('live-strike-type').value;
    const optType    = document.getElementById('live-option-type').value;
    const iv         = parseFloat(document.getElementById('live-iv').value);
    const rfr        = parseFloat(document.getElementById('live-rfr').value);
    const lots       = parseInt(document.getElementById('live-lots').value);

    const btn = document.getElementById('start-bot-btn');
    btn.disabled = true;
    btn.textContent = 'Starting...';

    try {
        const res = await fetch(`${LIVE_API}/live/start`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                strategy, fast_ema: fastEma, slow_ema: slowEma,
                orb_minutes: orbMins, stop_loss_pct: sl, take_profit_pct: tp,
                strike_type: strike, option_type: optType, iv_pct: iv,
                risk_free_rate: rfr, lots
            })
        });
        const data = await res.json();

        if (data.status === 'started') {
            const mode = data.mode === 'PAPER' ? '📄 Paper' : '🔴 Live';
            showLiveAlert(`✅ Bot STARTED (${mode} | ${strategy})`, 'success');
            updateBotRunningUI(true);
        } else {
            showLiveAlert('❌ ' + (data.detail || 'Failed to start'), 'error');
        }
    } catch (err) {
        showLiveAlert('❌ ' + err.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = '▶ Start Bot';
    }
}

async function stopBot() {
    const btn = document.getElementById('stop-bot-btn');
    btn.disabled = true;
    btn.textContent = 'Stopping...';
    try {
        await fetch(`${LIVE_API}/live/stop`, { method: 'POST' });
        showLiveAlert('⏹ Bot STOPPED. All positions closed.', 'info');
        updateBotRunningUI(false);
    } catch (err) {
        showLiveAlert('❌ ' + err.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = '⏹ Stop Bot';
    }
}

// ═══════════════════════════════════════════════
// 6. POLLING — STATUS, POSITIONS, CANDLES
// ═══════════════════════════════════════════════
async function pollLiveStatus() {
    try {
        const res  = await fetch(`${LIVE_API}/status`);
        const data = await res.json();
        kiteStatus = data;
        updateStatusPanel(data);
    } catch (err) {
        updateStatusPanel({ connected: false, bot_running: false, paper_trading: true });
    }
}

async function pollAllLiveData() {
    await pollLiveStatus();

    if (kiteStatus.bot_running || kiteStatus.connected) {
        await Promise.all([
            fetchLivePositions(),
            fetchLiveOrders(),
            fetchLiveCandles()
        ]);
    }
}

async function fetchLivePositions() {
    try {
        const res  = await fetch(`${LIVE_API}/live/positions`);
        const data = await res.json();
        renderLivePosition(data);
    } catch (err) { /* silent */ }
}

async function fetchLiveOrders() {
    try {
        const res  = await fetch(`${LIVE_API}/live/orders`);
        const data = await res.json();
        renderLiveOrderLog(data.orders || []);
    } catch (err) { /* silent */ }
}

async function fetchLiveCandles() {
    try {
        const res  = await fetch(`${LIVE_API}/live/candles`);
        const data = await res.json();
        if (data.candles && data.candles.length > 0 && liveCandleSeries) {
            const chartData = data.candles.map(c => ({
                time: c.time,
                open: c.open, high: c.high, low: c.low, close: c.close
            }));
            liveCandleSeries.setData(chartData);
            liveChart.timeScale().fitContent();
        }
        if (data.ltp) {
            document.getElementById('live-nifty-ltp').textContent = '₹' + data.ltp.toLocaleString('en-IN');
        }
    } catch (err) { /* silent */ }
}

// ═══════════════════════════════════════════════
// 7. UI RENDERERS
// ═══════════════════════════════════════════════
function updateStatusPanel(data) {
    const dot    = document.getElementById('kite-status-dot');
    const label  = document.getElementById('kite-status-label');
    const botDot = document.getElementById('bot-status-dot');
    const botLbl = document.getElementById('bot-status-label');
    const modeBadge = document.getElementById('kite-mode-badge');

    if (!dot) return;

    if (data.connected) {
        dot.className = 'live-dot connected';
        label.textContent = `Connected — ${data.user_name || 'Zerodha'}`;
    } else {
        dot.className = 'live-dot disconnected';
        label.textContent = 'Not connected';
    }

    if (data.bot_running) {
        botDot.className = 'live-dot running';
        botLbl.textContent = 'Bot Running';
        updateBotRunningUI(true);
    } else {
        botDot.className = 'live-dot idle';
        botLbl.textContent = 'Bot Idle';
        updateBotRunningUI(false);
    }

    if (modeBadge) {
        if (data.paper_trading) {
            modeBadge.textContent = '📄 Paper Trading';
            modeBadge.className = 'mode-badge paper';
        } else {
            modeBadge.textContent = '🔴 Live Trading';
            modeBadge.className = 'mode-badge live';
        }
    }

    // Update P&L tickers
    setPnlValue('live-daily-pnl', data.daily_pnl || 0);
    setPnlValue('live-realized-pnl', data.realized_pnl || 0);
    setPnlValue('live-unrealized-pnl', data.unrealized_pnl || 0);

    if (data.available_margin) {
        const el = document.getElementById('live-margin');
        if (el) el.textContent = '₹' + Number(data.available_margin).toLocaleString('en-IN');
    }
}

function renderLivePosition(data) {
    const panel = document.getElementById('live-position-panel');
    if (!panel) return;

    const pos = data.position;

    if (!pos) {
        panel.innerHTML = `
            <div class="no-position">
                <svg width="32" height="32" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="12" cy="12" r="10"/><path d="M12 8v4M12 16h.01"/></svg>
                <p>No open position</p>
            </div>`;
        return;
    }

    const typeClass = pos.option_type === 'CE' ? 'badge-call' : 'badge-put';
    const pnlClass  = pos.unrealized_pnl >= 0 ? 'pnl-positive' : 'pnl-negative';
    const pnlStr    = (pos.unrealized_pnl >= 0 ? '+' : '') + '₹' + Math.abs(pos.unrealized_pnl).toLocaleString('en-IN');

    panel.innerHTML = `
        <div class="position-card">
            <div class="position-header">
                <span class="badge ${typeClass}">${pos.type} · ${pos.tradingsymbol}</span>
                <span class="${pnlClass} pnl-live">${pnlStr}</span>
            </div>
            <div class="position-details">
                <div class="pos-detail"><span>Strike</span><b>₹${pos.strike}</b></div>
                <div class="pos-detail"><span>Entry Spot</span><b>₹${pos.entry_spot}</b></div>
                <div class="pos-detail"><span>Entry Premium</span><b>₹${pos.entry_premium?.toFixed(2)}</b></div>
                <div class="pos-detail"><span>SL</span><b class="pnl-negative">₹${pos.sl_price?.toFixed(2)}</b></div>
                <div class="pos-detail"><span>Target</span><b class="pnl-positive">₹${pos.tp_price?.toFixed(2)}</b></div>
                <div class="pos-detail"><span>Qty</span><b>${pos.quantity}</b></div>
            </div>
        </div>`;
}

function renderLiveOrderLog(orders) {
    const tbody = document.getElementById('live-orders-body');
    if (!tbody) return;

    if (!orders.length) {
        tbody.innerHTML = `<tr><td colspan="8" class="empty-row">No orders today</td></tr>`;
        return;
    }

    tbody.innerHTML = orders.map(o => {
        const isEntry = o.action === 'ENTRY';
        const pnlCell = o.pnl !== undefined
            ? `<span class="${o.pnl >= 0 ? 'pnl-positive' : 'pnl-negative'}">${o.pnl >= 0 ? '+' : ''}₹${o.pnl?.toLocaleString('en-IN')}</span>`
            : '—';
        return `<tr>
            <td>${o.time?.split('T').join(' ').split('.')[0]}</td>
            <td><span class="badge ${isEntry ? 'badge-call' : 'badge-put'}">${o.action}</span></td>
            <td>${o.type || ''}</td>
            <td>${o.symbol || ''}</td>
            <td>₹${o.spot || ''}</td>
            <td>₹${o.premium || ''}</td>
            <td>${o.reason || '—'}</td>
            <td>${pnlCell}</td>
        </tr>`;
    }).join('');
}

function updateBotRunningUI(running) {
    const startBtn = document.getElementById('start-bot-btn');
    const stopBtn  = document.getElementById('stop-bot-btn');
    const botBanner = document.getElementById('bot-running-banner');

    if (startBtn) startBtn.disabled = running;
    if (stopBtn)  stopBtn.disabled  = !running;
    if (botBanner) botBanner.style.display = running ? 'flex' : 'none';
}

function setPnlValue(id, value) {
    const el = document.getElementById(id);
    if (!el) return;
    const fmt = (value >= 0 ? '+' : '') + '₹' + Math.abs(value).toLocaleString('en-IN', { minimumFractionDigits: 2 });
    el.textContent = fmt;
    el.className = value >= 0 ? 'pnl-positive' : 'pnl-negative';
}

function showLiveAlert(message, type = 'info') {
    const container = document.getElementById('live-alert-container');
    if (!container) return;

    const colors = { success: '#00f0a8', error: '#ff477e', info: '#7952e9', warning: '#ffaa00' };
    const div = document.createElement('div');
    div.className = 'live-alert';
    div.style.borderLeftColor = colors[type] || colors.info;
    div.textContent = message;
    container.appendChild(div);

    setTimeout(() => { div.style.opacity = '0'; setTimeout(() => div.remove(), 400); }, 4000);
}

// ─── Export to global scope ───────────────────
window.initLiveTrading = initLiveTrading;
