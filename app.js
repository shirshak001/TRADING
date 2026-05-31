// API Endpoint Base
const API_URL = 'http://127.0.0.1:8000/api';

// Global chart objects
let priceChart = null;
let candleSeries = null;
let fastEmaSeries = null;
let slowEmaSeries = null;
let orbHighSeries = null;
let orbLowSeries = null;

let equityChart = null;
let equitySeries = null;
let markersPrimitive = null;

// Initialize components when DOM loads
document.addEventListener('DOMContentLoaded', () => {
    initCharts();
    setupEventListeners();
    checkDataStatus();
    
    // Run initial backtest with default values on load
    runBacktest();
});

// ==========================================
// 1. CHART INITIALIZATION
// ==========================================
function initCharts() {
    const chartContainer = document.getElementById('chart-viewport');
    
    // Reset markers primitive
    markersPrimitive = null;
    
    // Clear any previous chart inside
    chartContainer.innerHTML = '';
    
    // Price Chart Configuration
    priceChart = LightweightCharts.createChart(chartContainer, {
        width: chartContainer.clientWidth,
        height: 400,
        layout: {
            background: { type: 'solid', color: 'transparent' },
            textColor: '#a69bbd',
            fontSize: 12,
            fontFamily: 'Inter',
        },
        grid: {
            vertLines: { color: 'rgba(255, 255, 255, 0.03)' },
            horzLines: { color: 'rgba(255, 255, 255, 0.03)' },
        },
        crosshair: {
            mode: LightweightCharts.CrosshairMode.Normal,
            vertLine: { color: '#7952e9', width: 1, style: 2 },
            horzLine: { color: '#7952e9', width: 1, style: 2 },
        },
        rightPriceScale: {
            borderColor: 'rgba(255, 255, 255, 0.08)',
        },
        timeScale: {
            borderColor: 'rgba(255, 255, 255, 0.08)',
            timeVisible: true,
            secondsVisible: false,
        },
    });

    // Create primary Candlestick Series
    candleSeries = priceChart.addSeries(LightweightCharts.CandlestickSeries, {
        upColor: '#00f0a8',
        downColor: '#ff477e',
        borderUpColor: '#00f0a8',
        borderDownColor: '#ff477e',
        wickUpColor: '#00f0a8',
        wickDownColor: '#ff477e',
    });

    // Create EMA line series
    fastEmaSeries = priceChart.addSeries(LightweightCharts.LineSeries, {
        color: '#00d2ff',
        lineWidth: 1.5,
        title: 'Fast EMA',
    });

    slowEmaSeries = priceChart.addSeries(LightweightCharts.LineSeries, {
        color: '#ffaa00',
        lineWidth: 1.5,
        title: 'Slow EMA',
    });

    // Create ORB indicator series
    orbHighSeries = priceChart.addSeries(LightweightCharts.LineSeries, {
        color: 'rgba(138, 92, 245, 0.8)',
        lineWidth: 1.5,
        lineStyle: 2, // dashed
        title: 'ORB High',
    });

    orbLowSeries = priceChart.addSeries(LightweightCharts.LineSeries, {
        color: 'rgba(138, 92, 245, 0.8)',
        lineWidth: 1.5,
        lineStyle: 2, // dashed
        title: 'ORB Low',
    });

    // Initialize Equity Chart
    const equityContainer = document.getElementById('equity-viewport');
    equityContainer.innerHTML = '';
    
    equityChart = LightweightCharts.createChart(equityContainer, {
        width: equityContainer.clientWidth,
        height: 300,
        layout: {
            background: { type: 'solid', color: 'transparent' },
            textColor: '#a69bbd',
            fontSize: 12,
            fontFamily: 'Inter',
        },
        grid: {
            vertLines: { color: 'rgba(255, 255, 255, 0.03)' },
            horzLines: { color: 'rgba(255, 255, 255, 0.03)' },
        },
        rightPriceScale: {
            borderColor: 'rgba(255, 255, 255, 0.08)',
        },
        timeScale: {
            borderColor: 'rgba(255, 255, 255, 0.08)',
        },
    });

    equitySeries = equityChart.addSeries(LightweightCharts.AreaSeries, {
        topColor: 'rgba(121, 82, 233, 0.4)',
        bottomColor: 'rgba(121, 82, 233, 0.0)',
        lineColor: '#7952e9',
        lineWidth: 2.5,
    });

    // Handle Window Resizing
    window.addEventListener('resize', () => {
        priceChart.resize(chartContainer.clientWidth, 400);
        equityChart.resize(equityContainer.clientWidth, 300);
    });
}

// ==========================================
// 2. UI EVENT LISTENERS
// ==========================================
function setupEventListeners() {
    // Strategy selection dropdown logic
    const strategySelect = document.getElementById('strategy');
    const emaPanel = document.getElementById('ema-params');
    const orbPanel = document.getElementById('orb-params');
    const chartStrategyLabel = document.getElementById('chart-strategy-label');

    strategySelect.addEventListener('change', (e) => {
        if (e.target.value === 'EMA_Crossover') {
            emaPanel.style.display = 'block';
            orbPanel.style.display = 'none';
            chartStrategyLabel.textContent = `Strategy: EMA (${document.getElementById('fast-ema').value}, ${document.getElementById('slow-ema').value})`;
        } else {
            emaPanel.style.display = 'none';
            orbPanel.style.display = 'block';
            chartStrategyLabel.textContent = `Strategy: ${document.getElementById('orb-minutes').value}m ORB`;
        }
    });

    // Strategy parameter changes should reflect in labels
    document.getElementById('fast-ema').addEventListener('change', updateStrategyLabels);
    document.getElementById('slow-ema').addEventListener('change', updateStrategyLabels);
    document.getElementById('orb-minutes').addEventListener('change', updateStrategyLabels);

    function updateStrategyLabels() {
        if (strategySelect.value === 'EMA_Crossover') {
            chartStrategyLabel.textContent = `Strategy: EMA (${document.getElementById('fast-ema').value}, ${document.getElementById('slow-ema').value})`;
        } else {
            chartStrategyLabel.textContent = `Strategy: ${document.getElementById('orb-minutes').value}m ORB`;
        }
    }

    // Tab buttons control
    const tabButtons = document.querySelectorAll('.tab-btn');
    tabButtons.forEach(btn => {
        btn.addEventListener('click', (e) => {
            tabButtons.forEach(b => b.classList.remove('active'));
            e.target.classList.add('active');
            
            const activeTab = e.target.getAttribute('data-tab');
            document.querySelectorAll('.tab-content').forEach(c => c.classList.remove('active'));
            document.getElementById(activeTab).classList.add('active');
            
            // Force redraw of equity chart scale when tab is clicked
            if (activeTab === 'tab-equity') {
                setTimeout(() => {
                    const container = document.getElementById('equity-viewport');
                    equityChart.resize(container.clientWidth, 300);
                    equityChart.timeScale().fitContent();
                }, 50);
            }
        });
    });

    // Form submission
    const form = document.getElementById('backtest-form');
    form.addEventListener('submit', (e) => {
        e.preventDefault();
        runBacktest();
    });

    // Sync button click
    const syncBtn = document.getElementById('sync-btn');
    syncBtn.addEventListener('click', () => {
        syncBtn.disabled = true;
        syncBtn.innerHTML = `
            <svg class="status-dot loading" style="width: 14px; height: 14px; margin: 0; box-shadow: none;" viewBox="0 0 24 24"></svg>
            Syncing...
        `;
        
        fetch(`${API_URL}/trigger-reload`, { method: 'POST' })
            .then(res => res.json())
            .then(data => {
                alert(data.message);
                checkDataStatus();
                // Re-run backtest to use new dataset if loaded
                runBacktest();
            })
            .catch(err => {
                console.error("Error reloading:", err);
                alert("Failed to connect to backend server.");
            })
            .finally(() => {
                syncBtn.disabled = false;
                syncBtn.innerHTML = `
                    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21.5 2v6h-6M21.34 15.57a10 10 0 1 1-.57-8.38l5.67-5.67"/></svg>
                    Sync Kaggle Data
                `;
            });
    });
}

// ==========================================
// 3. API CALLS & DATA INTEGRATION
// ==========================================
function checkDataStatus() {
    const statusDot = document.getElementById('status-dot');
    const statusText = document.getElementById('status-text');

    fetch(`${API_URL}/status`)
        .then(res => res.json())
        .then(data => {
            statusText.textContent = `${data.data_source} (${data.loaded_records} bars)`;
            statusDot.className = 'status-dot'; // Reset
            
            if (data.data_source.includes('Kaggle')) {
                statusDot.classList.add('active'); // green
            } else {
                statusDot.classList.add('simulated'); // orange
            }
        })
        .catch(err => {
            console.error("Error loading status:", err);
            statusText.textContent = "Server Disconnected";
            statusDot.className = 'status-dot simulated';
        });
}

function runBacktest() {
    const requestData = {
        data_source: document.getElementById('data-source').value,
        strategy: document.getElementById('strategy').value,
        fast_ema: parseInt(document.getElementById('fast-ema').value),
        slow_ema: parseInt(document.getElementById('slow-ema').value),
        orb_minutes: parseInt(document.getElementById('orb-minutes').value),
        stop_loss_pct: parseFloat(document.getElementById('stop-loss').value),
        take_profit_pct: parseFloat(document.getElementById('take-profit').value),
        strike_type: document.getElementById('strike-type').value,
        option_type: document.getElementById('option-type').value,
        iv_pct: parseFloat(document.getElementById('iv').value),
        risk_free_rate: parseFloat(document.getElementById('risk-free').value)
    };

    const submitBtn = document.querySelector('.btn-primary');
    submitBtn.disabled = true;
    submitBtn.textContent = 'RUNNING BACKTEST...';

    fetch(`${API_URL}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestData)
    })
        .then(res => {
            if (!res.ok) throw new Error("Backtest request failed");
            return res.json();
        })
        .then(data => {
            updateMetrics(data.summary);
            renderTradeLog(data.trades);
            renderCharts(data.chart_data, requestData.strategy, data.equity_curve);
        })
        .catch(err => {
            console.error("Backtest Error:", err);
            alert("Error running backtest. Make sure backend.py is running!");
        })
        .finally(() => {
            submitBtn.disabled = false;
            submitBtn.textContent = 'RUN COMPLETED';
            setTimeout(() => {
                submitBtn.textContent = 'RUN BACKTEST';
            }, 1000);
        });
}

// ==========================================
// 4. METRICS & LOG RENDERING
// ==========================================
function updateMetrics(summary) {
    const valPnl = document.getElementById('val-pnl');
    const valWinrate = document.getElementById('val-winrate');
    const valPf = document.getElementById('val-pf');
    const valDd = document.getElementById('val-dd');
    
    const cardPnl = document.getElementById('card-pnl');

    // Net Profit format
    const formattedPnl = (summary.net_profit >= 0 ? '+' : '') + '₹' + summary.net_profit.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    valPnl.textContent = formattedPnl;
    
    // Update colors
    if (summary.net_profit >= 0) {
        cardPnl.className = 'glass-panel metric-card positive';
    } else {
        cardPnl.className = 'glass-panel metric-card negative';
    }

    // Other values
    valWinrate.textContent = `${summary.win_rate}%`;
    valPf.textContent = summary.profit_factor.toFixed(2);
    valDd.textContent = `${summary.max_drawdown}%`;
}

function renderTradeLog(trades) {
    const tbody = document.getElementById('trades-table-body');
    tbody.innerHTML = '';
    
    if (!trades || trades.length === 0) {
        tbody.innerHTML = `
            <tr>
                <td colspan="9" style="text-align: center; color: var(--text-muted); padding: 24px;">
                    No trades executed for these parameters.
                </td>
            </tr>
        `;
        return;
    }

    trades.forEach(tr => {
        const trClass = tr.pnl >= 0 ? 'pnl-positive' : 'pnl-negative';
        const formattedPnl = (tr.pnl >= 0 ? '+' : '') + '₹' + tr.pnl.toLocaleString('en-IN');
        const badgeClass = tr.type === 'Buy Call' ? 'badge-call' : 'badge-put';
        
        const row = document.createElement('tr');
        row.innerHTML = `
            <td>#${tr.id}</td>
            <td><span class="badge ${badgeClass}">${tr.type} (${tr.strike})</span></td>
            <td>₹${tr.entry_spot}</td>
            <td>₹${tr.entry_premium} <span style="font-size: 11px; color: var(--text-muted);">${tr.entry_time.split(' ')[1]}</span></td>
            <td>₹${tr.exit_spot}</td>
            <td>₹${tr.exit_premium} <span style="font-size: 11px; color: var(--text-muted);">${tr.exit_time.split(' ')[1]}</span></td>
            <td><span style="font-size:12px; color: var(--text-muted);">${tr.exit_reason}</span></td>
            <td class="${trClass}">${formattedPnl}</td>
            <td class="${trClass}">${tr.pnl_pct}%</td>
        `;
        tbody.appendChild(row);
    });
}

// ==========================================
// 5. CHART DATA UPDATES
// ==========================================
function renderCharts(candles, strategy, equityCurve) {
    if (!candles || candles.length === 0) return;

    // 1. Render Price Chart Candles
    candleSeries.setData(candles);

    // 2. Clear strategy lines first
    fastEmaSeries.setData([]);
    slowEmaSeries.setData([]);
    orbHighSeries.setData([]);
    orbLowSeries.setData([]);

    // 3. Render Technical overlays based on Strategy
    const markers = [];
    
    if (strategy === 'EMA_Crossover') {
        const fastEmaData = [];
        const slowEmaData = [];
        
        candles.forEach(c => {
            if (c.fast_ema !== undefined) {
                fastEmaData.push({ time: c.time, value: c.fast_ema });
            }
            if (c.slow_ema !== undefined) {
                slowEmaData.push({ time: c.time, value: c.slow_ema });
            }
            
            // Markers
            if (c.signal) {
                markers.push({
                    time: c.time,
                    position: c.signal === 'Buy' ? 'belowBar' : 'aboveBar',
                    color: c.signal === 'Buy' ? '#00f0a8' : '#ff477e',
                    shape: c.signal === 'Buy' ? 'arrowUp' : 'arrowDown',
                    text: c.signal === 'Buy' ? 'Buy CE' : 'Buy PE',
                    size: 1.5
                });
            }
        });
        
        fastEmaSeries.setData(fastEmaData);
        slowEmaSeries.setData(slowEmaData);
        
    } else if (strategy === 'ORB') {
        const orbHighData = [];
        const orbLowData = [];
        
        candles.forEach(c => {
            if (c.orb_high !== undefined && c.orb_high !== null) {
                orbHighData.push({ time: c.time, value: c.orb_high });
            }
            if (c.orb_low !== undefined && c.orb_low !== null) {
                orbLowData.push({ time: c.time, value: c.orb_low });
            }
            
            // Markers
            if (c.signal) {
                markers.push({
                    time: c.time,
                    position: c.signal === 'Buy' ? 'belowBar' : 'aboveBar',
                    color: c.signal === 'Buy' ? '#00f0a8' : '#ff477e',
                    shape: c.signal === 'Buy' ? 'arrowUp' : 'arrowDown',
                    text: c.signal === 'Buy' ? 'Breakout Buy CE' : 'Breakout Buy PE',
                    size: 1.5
                });
            }
        });
        
        orbHighSeries.setData(orbHighData);
        orbLowSeries.setData(orbLowData);
    }
    
    // Attach signals markers (Lightweight Charts v5 API)
    if (!markersPrimitive) {
        markersPrimitive = LightweightCharts.createSeriesMarkers(candleSeries, markers);
    } else {
        markersPrimitive.setMarkers(markers);
    }
    
    // Fit content
    priceChart.timeScale().fitContent();

    // 4. Render Equity Curve area chart
    if (equityCurve && equityCurve.length > 0) {
        // Map string time labels "YYYY-MM-DD" or similar
        const mappedEquity = equityCurve.map(eq => {
            // Check if string contains datetime or date
            const dateStr = eq.time.includes(' ') ? eq.time.split(' ')[0] : eq.time;
            return {
                time: dateStr,
                value: eq.value
            };
        });
        
        // Remove duplicate dates to avoid rendering warnings in lightweight charts
        const uniqueEquity = [];
        const seenDates = new Set();
        
        mappedEquity.forEach(eq => {
            if (!seenDates.has(eq.time)) {
                seenDates.add(eq.time);
                uniqueEquity.push(eq);
            } else {
                // Keep the latest value for the date
                const idx = uniqueEquity.findIndex(u => u.time === eq.time);
                if (idx !== -1) {
                    uniqueEquity[idx].value = eq.value;
                }
            }
        });

        // Ensure chronological sorting
        uniqueEquity.sort((a,b) => a.time.localeCompare(b.time));
        
        equitySeries.setData(uniqueEquity);
        equityChart.timeScale().fitContent();
    }
}
