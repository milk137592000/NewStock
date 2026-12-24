// 全域變數
let activeTab = 'dashboard';
let activeChartSymbol = 'TWII';
let priceChartInstance = null;
let kdChartInstance = null;
let portfolioChartInstance = null;
let pollingInterval = null;
let currentHoldings = [];
let latestEtfInfo = {};
let activeModalCode = '';
let confirmParamHandled = false;
const PORTFOLIO_STORAGE_KEY = 'tw_tracker_portfolio_v1';
const SIGNAL_ACTIONS_KEY = 'tw_tracker_signal_actions_v1';

// 頁面載入完成後初始化
document.addEventListener('DOMContentLoaded', () => {
    initNavigation();
    initEventListeners();
    fetchConfig();
    fetchStatus();
    initSignalModal();
    loadRadar80Plus(false);
    document.getElementById('btn-refresh-radar')?.addEventListener('click', () => loadRadar80Plus(true));
    
    // 每 60 秒輪詢一次最新狀態 (因為後端有 1 分鐘快取，輪詢不會造成效能壓力)
    pollingInterval = setInterval(fetchStatus, 60000);
});

// 1. 初始化頁籤導覽
function initNavigation() {
    const navItems = document.querySelectorAll('.nav-item');
    const tabContents = document.querySelectorAll('.tab-content');
    const pageTitle = document.getElementById('page-title');

    navItems.forEach(item => {
        item.addEventListener('click', (e) => {
            e.preventDefault();
            const tabId = item.getAttribute('data-tab');
            
            // 更新 active 狀態
            navItems.forEach(i => i.classList.remove('active'));
            item.classList.add('active');
            
            // 切換區塊顯示
            tabContents.forEach(content => {
                content.classList.remove('active');
                if (content.id === `tab-${tabId}`) {
                    content.classList.add('active');
                }
            });
            
            activeTab = tabId;
            
            // 更新頁面標題
            if (tabId === 'dashboard') {
                pageTitle.textContent = '即時監控儀表板';
                fetchStatus(); // 切回首頁時順便刷一下
            } else if (tabId === 'portfolio') {
                pageTitle.textContent = '我的持股健檢與建議';
                loadPortfolioData();
            } else if (tabId === 'biweekly') {
                pageTitle.textContent = '長線標的每日精選池';
                loadBiweeklyData();
            } else if (tabId === 'charts') {
                pageTitle.textContent = '技術分析圖表';
                loadChartData(activeChartSymbol);
            } else if (tabId === 'settings') {
                pageTitle.textContent = '系統與警報設定';
                fetchConfig();
            }
        });
    });
}

// 2. 註冊事件監聽
function initEventListeners() {
    // 立即重新整理按鈕
    document.getElementById('btn-sync').addEventListener('click', async () => {
        const btn = document.getElementById('btn-sync');
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 處理中...';
        
        try {
            const res = await fetch('/api/trigger', { method: 'POST' });
            const data = await res.json();
            if (data.success) {
                fetchStatus();
                if (activeTab === 'charts') {
                    loadChartData(activeChartSymbol);
                }
                showNotification('資料重新整理成功！', 'success');
            }
        } catch (err) {
            console.error(err);
            showNotification('重新整理失敗，請檢查後端服務。', 'error');
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-rotate"></i> 立即重新整理';
        }
    });

    // 圖表頁籤切換
    const chartTabBtns = document.querySelectorAll('.chart-selector .btn-tab');
    chartTabBtns.forEach(btn => {
        btn.addEventListener('click', () => {
            chartTabBtns.forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            
            const symbol = btn.getAttribute('data-chart');
            activeChartSymbol = symbol;
            
            document.getElementById('chart-title').textContent = `${btn.textContent} 歷史走勢`;
            loadChartData(symbol);
        });
    });

    // 儲存設定表單提交
    document.getElementById('form-settings').addEventListener('submit', async (e) => {
        e.preventDefault();
        const btn = document.getElementById('btn-save-settings');
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 儲存中...';

        const configPayload = {
            DISCORD_WEBHOOK_URL: document.getElementById('discord-webhook-url').value,
            DISCORD_WEBHOOK_MARKET: document.getElementById('discord-webhook-market').value,
            DISCORD_WEBHOOK_SIGNAL: document.getElementById('discord-webhook-signal').value,
            DISCORD_WEBHOOK_DAILY: document.getElementById('discord-webhook-daily').value,
            DISCORD_PROXY_URL: document.getElementById('discord-proxy-url')?.value || '',
            LINE_CHANNEL_ACCESS_TOKEN: document.getElementById('line-token').value,
            LINE_USER_ID: document.getElementById('line-userid').value,
            DROP_MODE: document.getElementById('drop-mode')?.value || 'pct',
            DROP_PCT_THRESHOLD: parseFloat(document.getElementById('drop-pct-threshold')?.value || '2.5'),
            DROP_PCT_STEP: parseFloat(document.getElementById('drop-pct-step')?.value || '1.0'),
            DROP_THRESHOLD: parseFloat(document.getElementById('drop-threshold').value),
            DROP_STEP: parseFloat(document.getElementById('drop-step').value),
            USE_KD_STRATEGY: document.getElementById('use-kd').checked,
            USE_BOLLINGER_STRATEGY: document.getElementById('use-bollinger').checked,
            KD_LIMIT: parseFloat(document.getElementById('kd-limit').value)
        };

        try {
            const res = await fetch('/api/config', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(configPayload)
            });
            const data = await res.json();
            if (data.success) {
                showNotification('設定更新成功！已立即套用新參數並重新整理數據。', 'success');
                fetchConfig(); // 重新讀取，使 token 顯示為 Mask 格式
            } else {
                showNotification(`儲存失敗: ${data.detail}`, 'error');
            }
        } catch (err) {
            console.error(err);
            showNotification('連線後端 API 異常。', 'error');
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> 儲存設定';
        }
    });

    // 發送 Discord 測試通知按鈕
    const btnTestDiscord = document.getElementById('btn-test-discord');
    if (btnTestDiscord) {
        btnTestDiscord.addEventListener('click', async () => {
            const statusDiv = document.getElementById('test-status');
            const testMsg = document.getElementById('test-message').value;
            const channelTypeEl = document.getElementById('test-discord-channel');
            const channelType = channelTypeEl ? channelTypeEl.value : 'default';

            const inputIdMap = {
                default: 'discord-webhook-url',
                market: 'discord-webhook-market',
                signal: 'discord-webhook-signal',
                daily: 'discord-webhook-daily',
            };
            const targetInput = document.getElementById(inputIdMap[channelType] || 'discord-webhook-url');
            let webhookUrl = targetInput ? targetInput.value : '';
            // 若測試分頻道且該格目前留空，嘗試取預設頻道輸入框（若還沒按儲存時也能測試）
            if (!webhookUrl && channelType !== 'default') {
                const defaultInput = document.getElementById('discord-webhook-url');
                webhookUrl = defaultInput ? defaultInput.value : '';
            }

            const proxyEl = document.getElementById('discord-proxy-url');
            const proxyUrl = proxyEl ? proxyEl.value : '';

            btnTestDiscord.disabled = true;
            btnTestDiscord.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 發送中...';
            statusDiv.className = 'test-status-msg';
            statusDiv.textContent = '正在發送測試卡片至 Discord...';

            try {
                const res = await fetch('/api/test_discord', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        message: testMsg,
                        webhook_url: webhookUrl,
                        proxy_url: proxyUrl,
                        channel_type: channelType
                    })
                });
                const data = await res.json();
                if (res.ok && data.success) {
                    statusDiv.className = 'test-status-msg success';
                    statusDiv.innerHTML = '<i class="fa-solid fa-check"></i> ' + data.message;
                } else {
                    statusDiv.className = 'test-status-msg error';
                    statusDiv.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> ' + (data.detail || data.message || '發送失敗');
                }
            } catch (err) {
                console.error(err);
                statusDiv.className = 'test-status-msg error';
                statusDiv.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> 連線失敗，請檢查後端是否正常運作。';
            } finally {
                btnTestDiscord.disabled = false;
                btnTestDiscord.innerHTML = '<i class="fa-brands fa-discord"></i> 發送 Discord 測試';
            }
        });
    }

    // 發送 LINE 測試通知按鈕
    document.getElementById('btn-test-line').addEventListener('click', async () => {
        const btn = document.getElementById('btn-test-line');
        const statusDiv = document.getElementById('test-status');
        const testMsg = document.getElementById('test-message').value;

        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 發送中...';
        statusDiv.className = 'test-status-msg';
        statusDiv.textContent = '正在發送測試訊息至 LINE...';

        try {
            const res = await fetch('/api/test_line', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ message: testMsg })
            });
            const data = await res.json();
            if (res.ok && data.success) {
                statusDiv.className = 'test-status-msg success';
                statusDiv.innerHTML = '<i class="fa-solid fa-check"></i> ' + data.message;
            } else {
                statusDiv.className = 'test-status-msg error';
                statusDiv.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> ' + (data.detail || data.message || '發送失敗');
            }
        } catch (err) {
            console.error(err);
            statusDiv.className = 'test-status-msg error';
            statusDiv.innerHTML = '<i class="fa-solid fa-triangle-exclamation"></i> 連線失敗，請檢查後端是否正常運作及 .env 設定。';
        } finally {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-brands fa-line"></i> 發送 LINE 測試';
        }
    });

    // 觸發每日精選長線分析推播按鈕
    const btnBiweekly = document.getElementById('btn-trigger-biweekly');
    if (btnBiweekly) {
        btnBiweekly.addEventListener('click', async () => {
            btnBiweekly.disabled = true;
            btnBiweekly.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 正在分析並推播中...';
            try {
                const res = await fetch('/api/analysis/biweekly/trigger', { method: 'POST' });
                const json = await res.json();
                if (json.success) {
                    showNotification('長線標的每日精選分析已成功產出並推播！', 'success');
                    renderBiweeklyContent(json.data);
                } else {
                    showNotification('推播失敗: ' + (json.detail || '未知錯誤'), 'error');
                }
            } catch (err) {
                console.error(err);
                showNotification('連線 API 異常。', 'error');
            } finally {
                btnBiweekly.disabled = false;
                btnBiweekly.innerHTML = '<i class="fa-solid fa-paper-plane"></i> 立即推送每日精選通知';
            }
        });
    }

    // 我的持股事件監聽
    initPortfolioEvents();
}

// 3. 獲取並呈現設定值
async function fetchConfig() {
    try {
        const res = await fetch('/api/config');
        const data = await res.json();
        
        const discordFields = {
            'discord-webhook-url': data.DISCORD_WEBHOOK_URL_MASKED,
            'discord-webhook-market': data.DISCORD_WEBHOOK_MARKET_MASKED,
            'discord-webhook-signal': data.DISCORD_WEBHOOK_SIGNAL_MASKED,
            'discord-webhook-daily': data.DISCORD_WEBHOOK_DAILY_MASKED,
        };
        Object.entries(discordFields).forEach(([elId, val]) => {
            const el = document.getElementById(elId);
            if (el) el.value = val || '';
        });
        const proxyInput = document.getElementById('discord-proxy-url');
        if (proxyInput) proxyInput.value = data.DISCORD_PROXY_URL || '';
        document.getElementById('line-token').value = data.LINE_CHANNEL_ACCESS_TOKEN_MASKED || '';
        document.getElementById('line-userid').value = data.LINE_USER_ID || '';
        const dm = document.getElementById('drop-mode');
        if (dm) dm.value = data.DROP_MODE || 'pct';
        const dpt = document.getElementById('drop-pct-threshold');
        if (dpt) dpt.value = data.DROP_PCT_THRESHOLD ?? 2.5;
        const dps = document.getElementById('drop-pct-step');
        if (dps) dps.value = data.DROP_PCT_STEP ?? 1.0;
        document.getElementById('drop-threshold').value = data.DROP_THRESHOLD || 500;
        document.getElementById('drop-step').value = data.DROP_STEP || 100;
        document.getElementById('use-kd').checked = data.USE_KD_STRATEGY;
        document.getElementById('use-bollinger').checked = data.USE_BOLLINGER_STRATEGY;
        document.getElementById('kd-limit').value = data.KD_LIMIT || 20;
    } catch (err) {
        console.error('讀取設定失敗:', err);
    }
}

// 4. 獲取並渲染主 Dashboard 狀態
async function fetchStatus() {
    try {
        const res = await fetch('/api/status');
        const json = await res.json();
        
        if (!json.success || !json.data) return;
        const result = json.data;
        
        // 渲染更新時間
        const syncText = document.getElementById('last-sync-text');
        if (json.last_update) {
            const dateObj = new Date(json.last_update);
            syncText.textContent = `最後更新時間：${dateObj.toLocaleDateString()} ${dateObj.toLocaleTimeString()}`;
        }
        
        // 渲染大盤卡片
        const twiiPrice = document.getElementById('twii-price');
        const twiiChange = document.getElementById('twii-change');
        const twiiTodayDrop = document.getElementById('twii-today-drop');
        const twiiCumulativeDrop = document.getElementById('twii-cumulative-drop');
        const twiiWaveHigh = document.getElementById('twii-wave-high');
        
        const dropInfo = result.drop_info || {};
        if (dropInfo.current_index) {
            const index = dropInfo.current_index;
            const diff = index - dropInfo.yesterday_close;
            const pct = (diff / dropInfo.yesterday_close) * 100;
            
            twiiPrice.textContent = index.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
            
            const diffSign = diff >= 0 ? '+' : '';
            const staleTag = dropInfo.index_stale ? '（非今日即時資料）' : '';
            twiiChange.textContent = `${diffSign}${diff.toFixed(2)} (${diffSign}${pct.toFixed(2)}%)${staleTag}`;
            twiiChange.className = `price-change ${diff >= 0 ? 'up' : 'down'}`;
            
            // 統一符號規則：+ 代表上漲(台股紅 text-success)，- 代表下跌(台股綠 text-danger)
            const todayChange = dropInfo.today_change !== undefined ? dropInfo.today_change : -dropInfo.today_drop;
            const todaySign = todayChange > 0 ? '+' : '';
            twiiTodayDrop.textContent = `${todaySign}${todayChange.toFixed(2)} 點`;
            twiiTodayDrop.className = todayChange >= 0 ? 'text-success' : 'text-danger';
            
            if (twiiCumulativeDrop && (dropInfo.wave_diff !== undefined || dropInfo.cumulative_drop !== undefined)) {
                const waveDiff = dropInfo.wave_diff !== undefined ? dropInfo.wave_diff : -dropInfo.cumulative_drop;
                const waveSign = waveDiff > 0 ? '+' : '';
                twiiCumulativeDrop.textContent = `${waveSign}${waveDiff.toFixed(2)} 點`;
                twiiCumulativeDrop.className = waveDiff >= 0 ? 'text-success' : 'text-danger';
            }
        }
        
        if (result.state) {
            twiiWaveHigh.textContent = `${result.state.wave_high.toLocaleString(undefined, { maximumFractionDigits: 2 })} 點`;
            const lblDrop = document.getElementById('label-drop-threshold');
            if (lblDrop && dropInfo.drop_mode === 'pct') {
                lblDrop.textContent = `當日大跌警報門檻（-${dropInfo.drop_pct_threshold ?? 2.5}% ≈ -${dropInfo.effective_drop_threshold || 0} 點）`;
            } else if (lblDrop) {
                lblDrop.textContent = `當日大跌警報門檻（固定點數）`;
            }
            
            // 渲染警報 Badge 狀態
            const bDrop500 = document.getElementById('badge-drop-500');
            const todayNotified = result.state.today_notified_drops || [];
            if (todayNotified.length > 0) {
                bDrop500.className = 'badge triggered';
                bDrop500.textContent = '已觸發';
                document.getElementById('list-today-drops').textContent = todayNotified.map(n => `-${n}`).join(', ');
            } else {
                bDrop500.className = 'badge';
                bDrop500.textContent = '未觸發';
                document.getElementById('list-today-drops').textContent = '無';
            }
            
            const bWaveDrop = document.getElementById('badge-wave-drop');
            const waveNotified = result.state.wave_notified_drops || [];
            if (waveNotified.length > 0) {
                bWaveDrop.className = 'badge triggered';
                bWaveDrop.textContent = '已觸發';
                document.getElementById('list-wave-drops').textContent = waveNotified.map(n => `-${n}`).join(', ');
            } else {
                bWaveDrop.className = 'badge';
                bWaveDrop.textContent = '未觸發';
                document.getElementById('list-wave-drops').textContent = '無';
            }
        }
        
        // 渲染所有 ETF 卡片
        const etfInfo = result.etf_info || {};
        latestEtfInfo = etfInfo;
        const etfIds = ['0050', '00646', '00692', '00850', '00662', '00830', '00878', '00713', '00916', '00858', '00933B', '00772B', '00719B'];
        etfIds.forEach(id => {
            updateEtfCard(id, etfInfo[id], result.state?.yesterday_close);
        });

        // 若從 Discord 連結 ?confirm=00878 進來，自動彈出回報視窗
        if (!confirmParamHandled) {
            const urlCode = new URLSearchParams(window.location.search).get('confirm');
            if (urlCode && etfIds.includes(urlCode.toUpperCase())) {
                confirmParamHandled = true;
                openSignalModal(urlCode.toUpperCase());
            }
        }
        
        // 渲染通知紀錄
        updateNotificationsLog(result.notified_messages, result.state?.date);
        
    } catch (err) {
        console.error('獲取狀態失敗:', err);
    }
}

// 輔助函數：更新 ETF 卡片
function updateEtfCard(id, etfData, refClose) {
    if (!etfData) return;
    
    const priceEl = document.getElementById(`${id}-price`);
    const changeEl = document.getElementById(`${id}-change`);
    const kdEl = document.getElementById(`${id}-kd`);
    const scoreEl = document.getElementById(`${id}-score`);
    const badgeEl = document.getElementById(`${id}-signal-badge`);
    const dropEl = document.getElementById(`${id}-drop52w`);
    const cooldownEl = document.getElementById(`${id}-cooldown`);
    
    if (priceEl) priceEl.textContent = etfData.price.toFixed(2);
    
    // 顯示日線 KD 與週/日 RSI
    if (kdEl) {
        const weeklyRsi = etfData.weekly_RSI !== undefined ? etfData.weekly_RSI.toFixed(0) : '--';
        const dailyRsi = etfData.RSI !== undefined ? etfData.RSI.toFixed(0) : '--';
        kdEl.textContent = `K:${etfData.K.toFixed(0)}/D:${etfData.D.toFixed(0)} ｜ 週RSI:${weeklyRsi} 日:${dailyRsi}`;
    }

    // 綜合進場評分與年線／爆量狀態
    if (scoreEl && etfData.entry_score !== undefined) {
        const ma200Note = etfData.below_ma200 ? ' (年線下)' : '';
        const volNote = etfData.has_volume_capitulation ? ' 🔥爆量' : '';
        scoreEl.textContent = `${etfData.entry_score}/100 ${etfData.score_label || ''}${ma200Note}${volNote}`;
    }
    
    // 52 週高點跌幅
    if (dropEl && etfData.drop_from_high_pct !== undefined) {
        const drop = etfData.drop_from_high_pct;
        dropEl.textContent = `-${drop.toFixed(1)}%`;
        if (drop >= 20) {
            dropEl.className = 'drop-value drop-severe';
        } else if (drop >= 15) {
            dropEl.className = 'drop-value drop-high';
        } else if (drop >= 10) {
            dropEl.className = 'drop-value drop-mid';
        } else {
            dropEl.className = 'drop-value drop-low';
        }
    }
    
    // 合併本機 localStorage 的使用者回覆狀態（防 Render 免費方案重啟清除 state.json）
    const localReply = getLocalSignalReply(id);
    let effectiveConfirmedBought = Boolean(etfData.confirmed_bought);
    let effectiveCooldownUntil = etfData.cooldown_until || '';
    let effectiveRespStatus = etfData.response_status || '';
    let effectiveBoughtShares = Number(etfData.last_bought_shares || 0);
    const todayIso = new Date(Date.now() + 8 * 3600 * 1000).toISOString().slice(0, 10);
    if (!effectiveRespStatus && localReply) {
        effectiveRespStatus = localReply.action === 'bought' ? 'bought' : 'skipped';
        if (localReply.action === 'bought' && localReply.cooldown_until && todayIso <= localReply.cooldown_until) {
            effectiveConfirmedBought = true;
            effectiveCooldownUntil = localReply.cooldown_until;
            effectiveBoughtShares = Number(localReply.shares || 0);
        }
    }
    const effectiveCoolingHold = Boolean(effectiveConfirmedBought && effectiveCooldownUntil && todayIso <= effectiveCooldownUntil && etfData.entry_tier >= 1 && !etfData.signal);

    // 狀態列：嚴格依據「使用者實際是否回覆已加碼」顯示
    if (cooldownEl) {
        if (effectiveConfirmedBought && effectiveCooldownUntil && todayIso <= effectiveCooldownUntil) {
            const shTxt = effectiveBoughtShares > 0 ? ` ${effectiveBoughtShares} 股` : '';
            cooldownEl.innerHTML = `<i class="fa-solid fa-circle-check"></i> 已確認加碼${shTxt}（冷卻至 ${effectiveCooldownUntil}）`;
            cooldownEl.className = 'cooldown-status ready';
        } else if (effectiveRespStatus === 'skipped' && (etfData.signal || etfData.entry_tier >= 1)) {
            cooldownEl.innerHTML = `<i class="fa-solid fa-pause"></i> 已回報未加碼（不鎖冷卻，買點維持中）`;
            cooldownEl.className = 'cooldown-status cooling';
        } else if (etfData.signal || effectiveRespStatus === 'pending' || etfData.triggered_today) {
            cooldownEl.innerHTML = `<i class="fa-solid fa-question-circle"></i> 尚未回覆是否加碼（不鎖冷卻期）`;
            cooldownEl.className = 'cooldown-status cooling';
        } else {
            cooldownEl.innerHTML = '<i class="fa-solid fa-check-circle"></i> 無通知冷卻';
            cooldownEl.className = 'cooldown-status ready';
        }
    }
    
    // 乖離率
    if (changeEl) {
        const deviation = ((etfData.price - etfData.MA) / etfData.MA) * 100;
        changeEl.textContent = `乖離率: ${deviation >= 0 ? '+' : ''}${deviation.toFixed(2)}% (vs 20MA)`;
        changeEl.className = `price-change ${deviation >= 0 ? 'up' : 'down'}`;
    }
    
    // 進場訊號 Badge
    if (badgeEl) {
        if (effectiveConfirmedBought && effectiveCooldownUntil && todayIso <= effectiveCooldownUntil) {
            const tierTag = etfData.entry_tier ? `・第${etfData.entry_tier}層` : '';
            badgeEl.className = 'signal-badge watch';
            badgeEl.textContent = `已確認加碼${tierTag} (冷卻中)`;
        } else if (etfData.signal && !effectiveCoolingHold) {
            const tierTag = etfData.entry_tier ? `・第${etfData.entry_tier}層` : '';
            const styleTag = etfData.entry_style === 'right_side' ? ' (右側轉強)' : (etfData.entry_style === 'left_side' ? ' (左側分批)' : '');
            badgeEl.className = 'signal-badge buy';
            badgeEl.textContent = `買進訊號${tierTag}${styleTag}`;
        } else if (etfData.observation_only) {
            badgeEl.className = 'signal-badge watch';
            badgeEl.textContent = '偏低觀察 (未達第1層跌幅)';
        } else {
            badgeEl.className = 'signal-badge';
            badgeEl.textContent = '無訊號';
        }
    }

    // 在卡片底部動態附上「回報是否加碼」按鈕
    const footer = badgeEl ? badgeEl.closest('.card-footer') : null;
    if (footer) {
        let replyBtn = footer.querySelector('.btn-reply-signal');
        if (!replyBtn) {
            const row = document.createElement('div');
            row.className = 'card-action-row';
            replyBtn = document.createElement('button');
            replyBtn.type = 'button';
            replyBtn.className = 'btn-reply-signal';
            replyBtn.addEventListener('click', () => openSignalModal(id));
            row.appendChild(replyBtn);
            footer.appendChild(row);
        }
        const needsReply = Boolean(etfData.signal && !effectiveConfirmedBought);
        replyBtn.classList.toggle('needs-reply', needsReply);
        replyBtn.innerHTML = effectiveConfirmedBought
            ? `<i class="fa-solid fa-pen"></i> 修改加碼紀錄`
            : (needsReply ? `<i class="fa-solid fa-reply"></i> 回報是否已加碼` : `<i class="fa-solid fa-plus"></i> 記錄加碼`);
    }
}

function getLocalSignalReply(code) {
    try {
        const all = JSON.parse(localStorage.getItem(SIGNAL_ACTIONS_KEY) || '{}');
        return all[code] || null;
    } catch {
        return null;
    }
}

function saveLocalSignalReply(code, data) {
    try {
        const all = JSON.parse(localStorage.getItem(SIGNAL_ACTIONS_KEY) || '{}');
        all[code] = data;
        localStorage.setItem(SIGNAL_ACTIONS_KEY, JSON.stringify(all));
    } catch {
        // ignore storage quota errors
    }
}

function initSignalModal() {
    const modal = document.getElementById('signal-modal');
    if (!modal) return;
    document.getElementById('sig-modal-close')?.addEventListener('click', () => {
        modal.style.display = 'none';
    });
    modal.addEventListener('click', (e) => {
        if (e.target === modal) modal.style.display = 'none';
    });
    document.getElementById('sig-modal-skip')?.addEventListener('click', () => submitSignalResponse('skipped'));
    document.getElementById('sig-modal-bought')?.addEventListener('click', () => submitSignalResponse('bought'));
}

function openSignalModal(code) {
    const modal = document.getElementById('signal-modal');
    if (!modal) return;
    activeModalCode = code;
    const d = latestEtfInfo[code] || {};
    const titleEl = document.getElementById('sig-modal-title');
    const summaryEl = document.getElementById('sig-modal-summary');
    const sharesEl = document.getElementById('sig-modal-shares');
    const priceEl = document.getElementById('sig-modal-price');
    const nameEl = document.querySelector(`#card-${code} .symbol-name`);
    const labelName = nameEl ? nameEl.textContent : code;

    if (titleEl) titleEl.textContent = `回報 ${code} 加碼狀態`;
    if (summaryEl) {
        const tierTxt = d.entry_tier ? `第 ${d.entry_tier} 層` : '目前未達加碼層級';
        const scoreTxt = d.entry_score !== undefined ? `${d.entry_score}/100（${d.score_label || ''}）` : '--';
        const statusTxt = d.confirmed_bought
            ? `已確認加碼 ${d.last_bought_shares || 0} 股（冷卻至 ${d.cooldown_until || '?'}）`
            : (d.response_status === 'skipped' ? '先前已回報未加碼（買點維持中）' : '尚未回覆（系統不鎖定冷卻期）');
        summaryEl.innerHTML = `
            <div><b>標的：</b>${labelName}</div>
            <div><b>目前市價：</b>$${d.price ? d.price.toFixed(2) : '--'}｜<b>層級：</b>${tierTxt}</div>
            <div><b>進場評分：</b>${scoreTxt}</div>
            <div><b>目前狀態：</b>${statusTxt}</div>
        `;
    }
    if (sharesEl) sharesEl.value = '';
    if (priceEl) priceEl.value = d.price ? d.price.toFixed(2) : '';
    modal.style.display = 'flex';
}

async function submitSignalResponse(action) {
    if (!activeModalCode) return;
    const sharesVal = parseFloat(document.getElementById('sig-modal-shares')?.value || '0');
    const priceVal = parseFloat(document.getElementById('sig-modal-price')?.value || '0');
    const addPf = Boolean(document.getElementById('sig-modal-add-portfolio')?.checked);

    if (action === 'bought' && (!sharesVal || sharesVal <= 0)) {
        showNotification('請輸入本次加碼的股數（大於 0）。', 'error');
        return;
    }

    try {
        const res = await fetch('/api/signal/respond', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                code: activeModalCode,
                action,
                shares: action === 'bought' ? sharesVal : 0,
                price: priceVal > 0 ? priceVal : null,
                add_to_portfolio: addPf,
            }),
        });
        const json = await res.json();
        if (!res.ok || !json.success) {
            showNotification(json.detail || '回報失敗，請稍後再試。', 'error');
            return;
        }
        saveLocalSignalReply(activeModalCode, {
            action,
            shares: action === 'bought' ? sharesVal : 0,
            price: priceVal > 0 ? priceVal : null,
            cooldown_until: json.signal_state?.cooldown_until || '',
            updated_at: new Date().toISOString(),
        });
        // 若同時新增進持股，同步更新瀏覽器 localStorage 的持股清單
        if (action === 'bought' && addPf && sharesVal > 0) {
            try {
                const rawPf = localStorage.getItem(PORTFOLIO_STORAGE_KEY);
                const parsedPf = rawPf ? JSON.parse(rawPf) : { holdings: [], profile: 'balanced' };
                const list = Array.isArray(parsedPf.holdings) ? parsedPf.holdings : [];
                const idx = list.findIndex(x => (x.code || '').toUpperCase() === activeModalCode);
                if (idx >= 0) {
                    const oldSh = Number(list[idx].shares || 0);
                    const newSh = oldSh + sharesVal;
                    if (list[idx].avg_cost && priceVal > 0) {
                        list[idx].avg_cost = Number(((oldSh * Number(list[idx].avg_cost) + sharesVal * priceVal) / newSh).toFixed(4));
                    } else if (!list[idx].avg_cost && priceVal > 0) {
                        list[idx].avg_cost = priceVal;
                    }
                    list[idx].shares = newSh;
                } else {
                    list.push({ code: activeModalCode, shares: sharesVal, avg_cost: priceVal > 0 ? priceVal : null });
                }
                parsedPf.holdings = list;
                localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify(parsedPf));
            } catch {
                // ignore
            }
        }
        document.getElementById('signal-modal').style.display = 'none';
        showNotification(json.message || '已更新狀態！', 'success');
        // 移除網址上的 ?confirm=... 避免重新整理重複跳出
        if (window.location.search.includes('confirm=')) {
            window.history.replaceState({}, document.title, window.location.pathname);
        }
        fetchStatus();
    } catch (err) {
        console.error(err);
        showNotification('連線失敗，無法送出回覆。', 'error');
    }
}

// 自動掃描並渲染「進場評分 80+」雷達區塊
async function loadRadar80Plus(force = false) {
    const badge = document.getElementById('radar-count-badge');
    const metaText = document.getElementById('radar-meta-text');
    const hitsEl = document.getElementById('radar-hits-container');
    const nearEl = document.getElementById('radar-near-container');
    const btn = document.getElementById('btn-refresh-radar');
    if (!hitsEl) return;

    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 掃描中...';
    }
    try {
        const res = await fetch(`/api/radar/80plus?force=${force ? 1 : 0}`);
        const json = await res.json();
        if (!res.ok || !json.success || !json.data) {
            hitsEl.innerHTML = '<div class="log-empty">雷達掃描失敗，請稍後重試。</div>';
            return;
        }
        const d = json.data;
        const hits = d.hits || [];
        const near = d.near_hits || [];
        if (badge) {
            badge.textContent = hits.length > 0 ? `發現 ${hits.length} 檔 ≥ 80 分` : '目前無 ≥ 80 分';
            badge.className = hits.length > 0 ? 'badge triggered' : 'badge';
        }
        if (metaText && d.scanned_at) {
            const dt = new Date(d.scanned_at);
            metaText.textContent = `已掃描 ${d.total_scanned || 0} 檔主流 ETF｜更新：${dt.toLocaleTimeString()}`;
        }

        if (hits.length === 0) {
            hitsEl.innerHTML = '<div class="log-empty">目前市場暫無進場評分 ≥ 80 的標的，可參考下方 70~79 分候選名單。</div>';
        } else {
            hitsEl.innerHTML = hits.map(item => {
                const grpClass = item.group === 'bond' ? 'group-bond' : (item.group === 'high_vol' ? 'group-high' : (item.group === 'low_vol' ? 'group-low' : 'group-mid'));
                const strat = (item.triggered_strategies || []).slice(0, 2).join(' ／ ') || '深度回檔價值區';
                const riskHtml = item.risk_note ? `<div class="radar-risk-note">${item.risk_note}</div>` : '';
                const sourceTag = item.in_dashboard ? '<span class="card-tag group-mid">儀表板監控</span>' : `<span class="card-tag group-low">${item.source}</span>`;
                return `
                    <div class="radar-card">
                        <div class="radar-card-top">
                            <div style="display:flex;gap:0.35rem;flex-wrap:wrap;">
                                <span class="card-tag ${grpClass}">${item.group_label}</span>
                                ${sourceTag}
                            </div>
                            <span class="radar-score-pill">🔥 ${item.score} / 100</span>
                        </div>
                        <div class="radar-card-name">${item.name} (${item.code})</div>
                        <div class="radar-card-metrics">
                            <span>市價 <b>$${item.price.toFixed(2)}</b></span>
                            <span>距52週高 <b class="drop-value drop-severe">-${item.drop_pct.toFixed(1)}%</b></span>
                            <span>週RSI <b>${item.weekly_rsi.toFixed(1)}</b></span>
                            <span>第 <b>${item.tier}</b> 層</span>
                        </div>
                        <div class="radar-card-strat">${strat}</div>
                        ${riskHtml}
                    </div>
                `;
            }).join('');
        }

        if (nearEl) {
            if (near.length > 0) {
                nearEl.style.display = 'flex';
                nearEl.innerHTML = `<span class="radar-near-label">接近 80 分候選 (70~79)：</span>` + near.map(item => {
                    const mark = item.in_dashboard ? '★' : '';
                    return `<span class="radar-near-chip">${mark}${item.code} ${item.name} <b>${item.score}</b> (-${item.drop_pct.toFixed(1)}%)</span>`;
                }).join('');
            } else {
                nearEl.style.display = 'none';
            }
        }
    } catch (err) {
        console.error('雷達掃描異常:', err);
        hitsEl.innerHTML = '<div class="log-empty">連線雷達 API 失敗。</div>';
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-radar"></i> 重新掃描';
        }
    }
}

// 輔助函數：更新通知紀錄 Log
function updateNotificationsLog(messages, dateStr) {
    const container = document.getElementById('log-list');
    if (!messages || messages.length === 0) {
        container.innerHTML = '<div class="log-empty">尚無今日通知紀錄。</div>';
        return;
    }
    
    let html = '';
    messages.forEach((msg) => {
        let typeClass = 'info';
        let icon = '<i class="fa-solid fa-circle-info"></i>';
        
        if (msg.includes('暴跌') || msg.includes('累積下跌')) {
            typeClass = 'drop';
            icon = '<i class="fa-solid fa-triangle-exclamation text-danger"></i>';
        } else if (msg.includes('進場訊號')) {
            typeClass = 'signal';
            icon = '<i class="fa-solid fa-circle-up text-success"></i>';
        }
        
        // 簡單提取時間，或用當前時間
        const timeStr = new Date().toLocaleTimeString();
        
        // 清洗換行符
        const formattedMsg = msg.replace(/\n/g, '<br>');
        
        html += `
            <div class="log-item ${typeClass}">
                <span class="log-time">${icon} ${dateStr || ''} ${timeStr}</span>
                <div>${formattedMsg}</div>
            </div>
        `;
    });
    
    container.innerHTML = html;
}

// 5. 載入圖表數據並渲染 Chart.js
async function loadChartData(symbol) {
    try {
        const res = await fetch(`/api/chart/${symbol}`);
        const json = await res.json();
        
        if (!json.success || !json.data) return;
        const chartData = json.data;
        
        renderStockChart(symbol, chartData);
    } catch (err) {
        console.error('圖表載入失敗:', err);
    }
}

// 6. 渲染 Chart.js 圖表
function renderStockChart(symbol, chartData) {
    const priceCtx = document.getElementById('stock-chart').getContext('2d');
    const kdContainer = document.getElementById('kd-chart-container');
    
    // 銷毀舊圖表
    if (priceChartInstance) priceChartInstance.destroy();
    if (kdChartInstance) kdChartInstance.destroy();
    
    // 常規圖表設定
    const commonOptions = {
        responsive: true,
        maintainAspectRatio: false,
        plugins: {
            legend: {
                labels: { color: '#94a3b8', font: { family: 'Outfit' } }
            },
            tooltip: {
                mode: 'index',
                intersect: false,
                backgroundColor: 'rgba(15, 23, 42, 0.9)',
                titleColor: '#fff',
                bodyColor: '#cbd5e1',
                borderColor: 'rgba(255,255,255,0.1)',
                borderWidth: 1
            }
        },
        scales: {
            x: {
                grid: { color: 'rgba(255, 255, 255, 0.03)' },
                ticks: { color: '#64748b', font: { family: 'Outfit' } }
            },
            y: {
                grid: { color: 'rgba(255, 255, 255, 0.03)' },
                ticks: { color: '#64748b', font: { family: 'Outfit' } }
            }
        }
    };
    
    // 準備 datasets
    const datasets = [
        {
            label: `${symbol} 收盤價`,
            data: chartData.prices,
            borderColor: '#6366f1',
            backgroundColor: 'rgba(99, 102, 241, 0.05)',
            borderWidth: 2.5,
            fill: true,
            tension: 0.15
        }
    ];
    
    // 如果是 ETF，加入布林通道
    if (symbol !== 'TWII' && chartData.MA) {
        datasets.push({
            label: '20MA',
            data: chartData.MA,
            borderColor: '#94a3b8',
            borderWidth: 1.5,
            borderDash: [5, 5],
            fill: false,
            pointStyle: 'none',
            pointRadius: 0
        });
        datasets.push({
            label: '布林上軌',
            data: chartData.Upper,
            borderColor: 'rgba(14, 165, 233, 0.4)',
            borderWidth: 1,
            fill: false,
            pointStyle: 'none',
            pointRadius: 0
        });
        datasets.push({
            label: '布林下軌',
            data: chartData.Lower,
            borderColor: 'rgba(245, 158, 11, 0.4)',
            borderWidth: 1,
            fill: false,
            pointStyle: 'none',
            pointRadius: 0
        });
        
        // 顯示 KD 圖表容器
        kdContainer.style.display = 'block';
        
        // 建立價格圖表
        priceChartInstance = new Chart(priceCtx, {
            type: 'line',
            data: { labels: chartData.labels, datasets: datasets },
            options: commonOptions
        });
        
        // 建立 KD 圖表
        const kdCtx = document.getElementById('kd-chart').getContext('2d');
        kdChartInstance = new Chart(kdCtx, {
            type: 'line',
            data: {
                labels: chartData.labels,
                datasets: [
                    {
                        label: 'K 值 (9)',
                        data: chartData.K,
                        borderColor: '#ef4444', // 紅色 K 線
                        borderWidth: 2,
                        pointRadius: 1,
                        tension: 0.15,
                        fill: false
                    },
                    {
                        label: 'D 值 (3)',
                        data: chartData.D,
                        borderColor: '#3b82f6', // 藍色 D 線
                        borderWidth: 2,
                        pointRadius: 1,
                        tension: 0.15,
                        fill: false
                    }
                ]
            },
            options: {
                ...commonOptions,
                scales: {
                    x: commonOptions.scales.x,
                    y: {
                        min: 0,
                        max: 100,
                        grid: { color: 'rgba(255, 255, 255, 0.03)' },
                        ticks: { color: '#64748b', stepSize: 20 }
                    }
                }
            }
        });
    } else {
        // 大盤，隱藏 KD 圖表
        kdContainer.style.display = 'none';
        
        priceChartInstance = new Chart(priceCtx, {
            type: 'line',
            data: { labels: chartData.labels, datasets: datasets },
            options: commonOptions
        });
    }
}

// 輔助工具：顯示 Alert 通知
function showNotification(msg, type = 'success') {
    // 簡易建立 Toast 元素
    const toast = document.createElement('div');
    toast.className = `toast-notification ${type}`;
    toast.innerHTML = `
        <div class="toast-content">
            <i class="fa-solid ${type === 'success' ? 'fa-circle-check text-success' : 'fa-circle-xmark text-danger'}"></i>
            <span>${msg}</span>
        </div>
    `;
    
    // 設置 Toast 樣式 (臨時加入 body，以 inline 方式提供避免修改 css)
    Object.assign(toast.style, {
        position: 'fixed',
        bottom: '20px',
        right: '20px',
        background: 'rgba(15, 23, 42, 0.95)',
        border: '1px solid rgba(255,255,255,0.1)',
        padding: '1rem 1.5rem',
        borderRadius: '12px',
        boxShadow: '0 10px 25px rgba(0,0,0,0.5)',
        zIndex: '9999',
        backdropFilter: 'blur(8px)',
        transform: 'translateY(100px)',
        opacity: '0',
        transition: 'all 0.4s cubic-bezier(0.175, 0.885, 0.32, 1.275)'
    });
    
    document.body.appendChild(toast);
    
    // 觸發動畫
    setTimeout(() => {
        toast.style.transform = 'translateY(0)';
        toast.style.opacity = '1';
    }, 100);
    
    // 3 秒後銷毀
    setTimeout(() => {
        toast.style.transform = 'translateY(100px)';
        toast.style.opacity = '0';
        setTimeout(() => toast.remove(), 400);
    }, 3000);
}

// 7. 長線標的雙週分析資料獲取與渲染
async function loadBiweeklyData() {
    const container = document.getElementById('biweekly-content');
    if (!container) return;
    
    container.innerHTML = '<div class="loading-state"><i class="fa-solid fa-spinner fa-spin"></i> 載入長線雙週分析數據中...</div>';
    
    try {
        const res = await fetch('/api/analysis/biweekly');
        const json = await res.json();
        if (json.success && json.data) {
            renderBiweeklyContent(json.data);
        } else {
            container.innerHTML = `<div class="error-state">載入失敗: ${json.detail || '無法取得分析數據'}</div>`;
        }
    } catch (err) {
        console.error('載入雙週分析失敗:', err);
        container.innerHTML = '<div class="error-state">連線異常，請稍後重試。</div>';
    }
}

function renderBiweeklyContent(data) {
    const container = document.getElementById('biweekly-content');
    if (!container) return;
    
    const results = data.results || [];
    const top3 = data.top3 || [];
    
    // Top 3 推薦卡片 HTML
    let top3Html = '';
    top3.forEach((item, idx) => {
        const rank = idx + 1;
        const dropClass = item.drop_pct >= 20 ? 'drop-severe' : (item.drop_pct >= 15 ? 'drop-high' : (item.drop_pct >= 10 ? 'drop-mid' : 'drop-low'));
        const wRsi = item.weekly_rsi !== undefined ? item.weekly_rsi.toFixed(1) : '--';
        top3Html += `
            <div class="top3-card rank-${rank}">
                <div class="top3-rank-badge">NO.${rank} 首選｜評分 ${item.score}</div>
                <div class="top3-name">${item.name} (${item.code})</div>
                <div class="top3-theme"><i class="fa-solid fa-tag"></i> ${item.theme}</div>
                <div class="top3-tier">${item.tier_label}</div>
                <div class="top3-metrics">
                    <span>市價: <b>${item.price.toFixed(2)}</b></span>
                    <span>距52週高: <b class="${dropClass}">-${item.drop_pct.toFixed(1)}%</b></span>
                    <span>週RSI/KD: <b>${wRsi} / ${item.weekly_k.toFixed(0)}</b></span>
                </div>
            </div>
        `;
    });
    
    // 全清單表格 HTML
    let tableRows = '';
    results.forEach(item => {
        const dropClass = item.drop_pct >= 20 ? 'drop-severe' : (item.drop_pct >= 15 ? 'drop-high' : (item.drop_pct >= 10 ? 'drop-mid' : 'drop-low'));
        const typeBadge = item.type === '觀察候選' 
            ? '<span class="card-tag group-low">觀察候選</span>' 
            : '<span class="card-tag group-mid">現有核心</span>';
        const wRsi = item.weekly_rsi !== undefined ? item.weekly_rsi.toFixed(1) : '--';
        
        tableRows += `
            <tr>
                <td><b>${item.code}</b></td>
                <td>${item.name}</td>
                <td>${typeBadge}</td>
                <td>${item.group_label}</td>
                <td>$${item.price.toFixed(2)}</td>
                <td>$${item.high_52w.toFixed(2)}</td>
                <td class="${dropClass}"><b>-${item.drop_pct.toFixed(1)}%</b></td>
                <td>${wRsi} / ${item.weekly_k.toFixed(0)}</td>
                <td><b>${item.score}</b>・${item.tier_label}</td>
            </tr>
        `;
    });
    
    container.innerHTML = `
        <h3 class="biweekly-section-title"><i class="fa-solid fa-fire text-danger"></i> 今日逢低加碼重點推薦 Top 3</h3>
        <div class="biweekly-top3-grid">
            ${top3Html}
        </div>
        
        <h3 class="biweekly-section-title"><i class="fa-solid fa-list-check text-info"></i> 全部長期持有與候選標的健康度概覽 (${results.length} 檔)</h3>
        <div class="biweekly-table-container">
            <table class="biweekly-table">
                <thead>
                    <tr>
                        <th>代號</th>
                        <th>標的名稱</th>
                        <th>屬性</th>
                        <th>配置分組</th>
                        <th>目前市價</th>
                        <th>52週高點</th>
                        <th>距高點跌幅</th>
                        <th>週 RSI / K</th>
                        <th>評分與加碼建議位階</th>
                    </tr>
                </thead>
                <tbody>
                    ${tableRows}
                </tbody>
            </table>
        </div>
    `;
}

// 8. 我的持股健檢與再平衡模組（localStorage 自動同步 + 後端即時分析）
function initPortfolioEvents() {
    const profileEl = document.getElementById('portfolio-profile');
    if (profileEl) {
        profileEl.addEventListener('change', () => saveAndAnalyzePortfolio(currentHoldings));
    }

    const btnAnalyze = document.getElementById('btn-portfolio-analyze');
    if (btnAnalyze) {
        btnAnalyze.addEventListener('click', () => {
            syncHoldingsFromTableInputs();
            saveAndAnalyzePortfolio(currentHoldings);
        });
    }

    const btnAdd = document.getElementById('btn-pf-add');
    if (btnAdd) {
        btnAdd.addEventListener('click', () => {
            const codeEl = document.getElementById('pf-input-code');
            const sharesEl = document.getElementById('pf-input-shares');
            const costEl = document.getElementById('pf-input-cost');
            const code = (codeEl.value || '').trim().toUpperCase().replace(/\.(TW|TWO)$/i, '');
            const shares = parseFloat(sharesEl.value);
            const cost = costEl.value ? parseFloat(costEl.value) : null;
            if (!code || isNaN(shares) || shares <= 0) {
                showNotification('請輸入有效的股票代號與大於 0 的股數', 'error');
                return;
            }
            const existing = currentHoldings.find(h => h.code === code);
            if (existing) {
                existing.shares = shares;
                if (cost && cost > 0) existing.avg_cost = cost;
            } else {
                currentHoldings.push({ code, shares, avg_cost: cost && cost > 0 ? cost : null });
            }
            codeEl.value = '';
            sharesEl.value = '';
            costEl.value = '';
            saveAndAnalyzePortfolio(currentHoldings);
        });
    }

    const btnCalc = document.getElementById('btn-pf-calc-budget');
    if (btnCalc) {
        btnCalc.addEventListener('click', () => {
            const b = parseFloat(document.getElementById('pf-budget-input')?.value || '20000') || 20000;
            try { localStorage.setItem('tw_tracker_budget_v1', String(b)); } catch {}
            syncHoldingsFromTableInputs();
            saveAndAnalyzePortfolio(currentHoldings);
        });
    }

    const savedBudget = localStorage.getItem('tw_tracker_budget_v1');
    const budgetEl = document.getElementById('pf-budget-input');
    if (budgetEl && savedBudget && Number(savedBudget) > 0) {
        budgetEl.value = savedBudget;
    }

    const btnExport = document.getElementById('btn-portfolio-export');
    if (btnExport) {
        btnExport.addEventListener('click', async () => {
            const profile = document.getElementById('portfolio-profile')?.value || 'balanced';
            const exportObj = {
                profile,
                holdings: currentHoldings.map(h => ({
                    code: h.code,
                    shares: h.shares,
                    avg_cost: h.avg_cost || null,
                })),
            };
            const jsonStr = JSON.stringify(exportObj);
            try {
                await navigator.clipboard.writeText(jsonStr);
                showNotification('已複製 JSON（可貼至 Render 環境變數 PORTFOLIO_JSON 永久備份）', 'success');
            } catch {
                prompt('請手動複製以下 JSON（可設為 Render 環境變數 PORTFOLIO_JSON）：', jsonStr);
            }
        });
    }
}

function getLocalPortfolio() {
    try {
        const raw = localStorage.getItem(PORTFOLIO_STORAGE_KEY);
        return raw ? JSON.parse(raw) : null;
    } catch {
        return null;
    }
}

function setLocalPortfolio(holdings, profile, updatedAt) {
    try {
        localStorage.setItem(PORTFOLIO_STORAGE_KEY, JSON.stringify({
            holdings,
            profile,
            updated_at: updatedAt || new Date().toISOString(),
        }));
    } catch {
        // ignore storage quota errors
    }
}

function syncHoldingsFromTableInputs() {
    const tbody = document.getElementById('portfolio-table-body');
    if (!tbody) return;
    const rows = tbody.querySelectorAll('tr[data-code]');
    if (rows.length === 0) return;
    const next = [];
    rows.forEach(tr => {
        const code = tr.getAttribute('data-code');
        const sharesVal = parseFloat(tr.querySelector('.pf-edit-shares')?.value || '0');
        const costRaw = tr.querySelector('.pf-edit-cost')?.value || '';
        const costVal = costRaw ? parseFloat(costRaw) : null;
        if (code && sharesVal > 0) {
            next.push({ code, shares: sharesVal, avg_cost: costVal && costVal > 0 ? costVal : null });
        }
    });
    currentHoldings = next;
}

async function loadPortfolioData() {
    const localPf = getLocalPortfolio();
    const budget = parseFloat(document.getElementById('pf-budget-input')?.value || '20000') || 20000;
    try {
        const res = await fetch(`/api/portfolio?budget=${encodeURIComponent(budget)}`);
        const json = await res.json();
        const serverHoldings = json?.data?.holdings || [];
        const serverUpdated = json?.updated_at || '';

        // 若後端尚未有資料（例如 Render 重部署後）但瀏覽器本機有保存，自動同步回後端分析
        if (serverHoldings.length === 0 && localPf && Array.isArray(localPf.holdings) && localPf.holdings.length > 0) {
            const profEl = document.getElementById('portfolio-profile');
            if (profEl && localPf.profile) profEl.value = localPf.profile;
            const syncRes = await fetch('/api/portfolio', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ holdings: localPf.holdings, profile: localPf.profile || 'balanced', budget }),
            });
            const syncJson = await syncRes.json();
            if (syncJson.success && syncJson.data) {
                renderPortfolio(syncJson.data, syncJson.updated_at || localPf.updated_at);
                return;
            }
        }

        if (json.success && json.data) {
            const profEl = document.getElementById('portfolio-profile');
            if (profEl && json.data.profile) profEl.value = json.data.profile;
            renderPortfolio(json.data, serverUpdated);
        }
    } catch (err) {
        console.error('載入持股失敗:', err);
        showNotification('載入持股分析失敗，請稍後重試。', 'error');
    }
}

async function saveAndAnalyzePortfolio(holdings, batchText = '') {
    const profile = document.getElementById('portfolio-profile')?.value || 'balanced';
    const budget = parseFloat(document.getElementById('pf-budget-input')?.value || '20000') || 20000;
    const btn = document.getElementById('btn-portfolio-analyze');
    if (btn) {
        btn.disabled = true;
        btn.innerHTML = '<i class="fa-solid fa-spinner fa-spin"></i> 分析中...';
    }
    try {
        const res = await fetch('/api/portfolio', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ holdings, profile, batch_text: batchText, budget }),
        });
        const json = await res.json();
        if (res.ok && json.success && json.data) {
            const savedHoldings = (json.data.holdings || []).map(h => ({
                code: h.code,
                shares: h.shares,
                avg_cost: h.avg_cost || null,
            }));
            setLocalPortfolio(savedHoldings, profile, json.updated_at);
            renderPortfolio(json.data, json.updated_at);
            showNotification(json.message || '持股已更新並完成健檢分析', 'success');
        } else {
            showNotification(`分析失敗：${json.detail || '未知錯誤'}`, 'error');
        }
    } catch (err) {
        console.error(err);
        showNotification('連線後端 API 異常。', 'error');
    } finally {
        if (btn) {
            btn.disabled = false;
            btn.innerHTML = '<i class="fa-solid fa-floppy-disk"></i> 儲存並重新分析';
        }
    }
}

function renderPortfolio(data, updatedAt) {
    currentHoldings = (data.holdings || []).map(h => ({
        code: h.code,
        shares: h.shares,
        avg_cost: h.avg_cost || null,
    }));

    const fmtMoney = n => `$${Math.round(n || 0).toLocaleString()}`;
    document.getElementById('pf-total-value').textContent = fmtMoney(data.total_value);
    const pnlEl = document.getElementById('pf-total-pnl');
    if (data.total_pnl !== null && data.total_pnl !== undefined) {
        const sign = data.total_pnl >= 0 ? '+' : '';
        pnlEl.textContent = `未實現損益：${sign}${fmtMoney(data.total_pnl)} (${sign}${data.total_pnl_pct.toFixed(1)}%)`;
        pnlEl.className = data.total_pnl >= 0 ? 'text-success' : 'text-danger';
    } else {
        pnlEl.textContent = '未填買進均價（選填）';
        pnlEl.className = 'text-muted';
    }

    document.getElementById('pf-health-score').textContent = data.holdings_count > 0 ? `${data.health_score} / 100` : '-- / 100';
    document.getElementById('pf-health-label').textContent = data.holdings_count > 0 ? data.health_label : '新增持股後自動評估';
    document.getElementById('pf-tw-pct').textContent = `${(data.tw_exposure_pct || 0).toFixed(1)}%`;
    document.getElementById('pf-count').textContent = `${data.holdings_count || 0} 檔`;
    document.getElementById('pf-updated-at').textContent = updatedAt ? `更新：${new Date(updatedAt).toLocaleString()}` : '尚未儲存';

    // 圓餅圖
    const canvas = document.getElementById('portfolio-chart');
    if (canvas) {
        if (portfolioChartInstance) portfolioChartInstance.destroy();
        const nonZero = (data.allocation || []).filter(a => a.value > 0);
        if (nonZero.length > 0) {
            portfolioChartInstance = new Chart(canvas.getContext('2d'), {
                type: 'doughnut',
                data: {
                    labels: nonZero.map(a => `${a.label} (${a.actual_pct.toFixed(1)}%)`),
                    datasets: [{
                        data: nonZero.map(a => Math.round(a.value)),
                        backgroundColor: nonZero.map(a => a.color),
                        borderWidth: 1,
                        borderColor: 'rgba(15, 23, 42, 0.8)',
                    }],
                },
                options: {
                    responsive: true,
                    maintainAspectRatio: false,
                    plugins: {
                        legend: { position: 'bottom', labels: { color: '#cbd5e1', font: { size: 12 } } },
                    },
                },
            });
        }
    }

    // 實際 vs 目標配置進度條
    const allocWrap = document.getElementById('portfolio-allocation-bars');
    if (allocWrap) {
        if (!data.holdings_count) {
            allocWrap.innerHTML = '<div class="log-empty">尚無持股資料。</div>';
        } else {
            allocWrap.innerHTML = (data.allocation || []).map(a => {
                const gapSign = a.gap_pct > 0 ? '+' : '';
                const gapText = a.target_pct > 0
                    ? `${gapSign}${a.gap_pct.toFixed(1)}%`
                    : (a.actual_pct > 0 ? `建議控管 ≤10%` : '0%');
                const barWidth = Math.min(100, Math.max(0, a.actual_pct));
                const markLeft = Math.min(100, Math.max(0, a.target_pct));
                return `
                    <div class="alloc-row">
                        <div class="alloc-header">
                            <span>${a.label}</span>
                            <span><b>${a.actual_pct.toFixed(1)}%</b> / 目標 ${a.target_pct.toFixed(0)}%（${gapText}）</span>
                        </div>
                        <div class="alloc-track">
                            <div class="alloc-fill" style="width:${barWidth}%;background:${a.color};"></div>
                            ${a.target_pct > 0 ? `<div class="alloc-target-mark" style="left:${markLeft}%;"></div>` : ''}
                        </div>
                    </div>
                `;
            }).join('');
        }
    }

    // 診斷警示
    const warnWrap = document.getElementById('portfolio-warnings');
    if (warnWrap) {
        warnWrap.innerHTML = (data.warnings || []).length > 0
            ? data.warnings.map(w => `<div class="advice-item ${w.level}"><strong>${w.title}</strong><span>${w.detail}</span></div>`).join('')
            : '<div class="log-empty">新增持股後將自動偵測重疊與集中風險。</div>';
    }

    // 再平衡建議
    const actWrap = document.getElementById('portfolio-actions');
    if (actWrap) {
        actWrap.innerHTML = (data.actions || []).length > 0
            ? data.actions.map(a => `<div class="advice-item ${a.priority}"><strong>${a.title}</strong><span>${a.detail}</span></div>`).join('')
            : '<div class="log-empty">新增持股後將產生客製化調整方向。</div>';
    }

    // 本次預算建議買進量
    const buyPlanWrap = document.getElementById('portfolio-buy-plan');
    if (buyPlanWrap) {
        const plan = data.buy_plan || [];
        if (plan.length === 0) {
            buyPlanWrap.innerHTML = '<div class="log-empty">目前各類別已達標或尚未輸入持股，暫無明顯低配缺口需補強。</div>';
        } else {
            buyPlanWrap.innerHTML = plan.map(p => `
                <div class="buyplan-card">
                    <div class="buyplan-top">
                        <span class="card-tag" style="color:${p.category_color};border-color:${p.category_color}55;">${p.category_label}</span>
                        <span class="text-muted" style="font-size:0.78rem;">佔預算 ${p.weight_share_pct}%</span>
                    </div>
                    <div><b>${p.code} ${p.name}</b></div>
                    <div class="buyplan-amt">建議投入 ${fmtMoney(p.allocated_amount)}</div>
                    <div class="buyplan-shares">約 <b>${p.estimated_shares.toLocaleString()} 股</b>（現價 $${(p.price || 0).toFixed(2)}）</div>
                    <div class="buyplan-reason">${p.reason}</div>
                </div>
            `).join('');
        }
    }

    // 持股明細表
    const tbody = document.getElementById('portfolio-table-body');
    if (tbody) {
        const rows = data.holdings || [];
        if (rows.length === 0) {
            tbody.innerHTML = '<tr><td colspan="12" class="log-empty">尚無持股，請於上方輸入代號與股數新增。</td></tr>';
        } else {
            tbody.innerHTML = rows.map(r => {
                const pnlText = r.pnl !== null && r.pnl !== undefined
                    ? `<span class="${r.pnl >= 0 ? 'text-success' : 'text-danger'}">${r.pnl >= 0 ? '+' : ''}${Math.round(r.pnl).toLocaleString()} (${r.pnl_pct >= 0 ? '+' : ''}${r.pnl_pct.toFixed(1)}%)</span>`
                    : '--';
                const techText = r.drop_from_high_pct !== null && r.drop_from_high_pct !== undefined
                    ? `-${r.drop_from_high_pct.toFixed(1)}% / ${r.entry_score ?? '--'}`
                    : '--';
                return `
                    <tr data-code="${r.code}">
                        <td><b>${r.code}</b></td>
                        <td>${r.name}</td>
                        <td><span class="card-tag" style="color:${r.category_color};border-color:${r.category_color}55;">${r.category_label}</span></td>
                        <td>
                            <div class="pf-step-wrap">
                                <button type="button" class="pf-step-btn" data-step="-100" data-code="${r.code}">-100</button>
                                <input type="number" class="pf-edit-shares" value="${r.shares}" step="any" min="0" style="width:76px;">
                                <button type="button" class="pf-step-btn" data-step="100" data-code="${r.code}">+100</button>
                            </div>
                        </td>
                        <td><input type="number" class="pf-edit-cost" value="${r.avg_cost ?? ''}" placeholder="選填" step="any" min="0"></td>
                        <td>$${(r.price || 0).toFixed(2)}</td>
                        <td>${fmtMoney(r.market_value)}</td>
                        <td><b>${r.weight_pct.toFixed(1)}%</b></td>
                        <td>${pnlText}</td>
                        <td>${techText}</td>
                        <td><small>${r.holding_advice}</small></td>
                        <td><button type="button" class="btn btn-secondary pf-btn-del" data-del="${r.code}" style="padding:0.3rem 0.55rem;font-size:0.78rem;"><i class="fa-solid fa-trash"></i></button></td>
                    </tr>
                `;
            }).join('');

            tbody.querySelectorAll('.pf-step-btn').forEach(btn => {
                btn.addEventListener('click', () => {
                    const code = btn.getAttribute('data-code');
                    const delta = Number(btn.getAttribute('data-step') || 0);
                    const tr = tbody.querySelector(`tr[data-code="${code}"]`);
                    const inp = tr?.querySelector('.pf-edit-shares');
                    if (inp) {
                        const nextVal = Math.max(0, (parseFloat(inp.value || '0') + delta));
                        inp.value = nextVal;
                    }
                });
            });

            tbody.querySelectorAll('.pf-btn-del').forEach(btn => {
                btn.addEventListener('click', () => {
                    const delCode = btn.getAttribute('data-del');
                    syncHoldingsFromTableInputs();
                    currentHoldings = currentHoldings.filter(h => h.code !== delCode);
                    saveAndAnalyzePortfolio(currentHoldings);
                });
            });
        }
    }
}
