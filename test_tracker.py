import json
from datetime import date, timedelta
from unittest.mock import patch, MagicMock
import numpy as np
import pandas as pd
from tracker import (
    check_market_drop,
    check_etf_signals_weekly,
    evaluate_etf_entry,
    calculate_rsi,
    calculate_kd,
    _adjust_unadjusted_splits,
    _clean_ohlc_df,
    _append_or_update_realtime_bar,
    _build_discord_payload,
    _chunk_discord_messages,
    _rewrite_discord_url_with_proxy,
    send_discord_message,
    sanitize_json_data,
    get_env_config,
    get_yahoo_tw_realtime,
    get_yahoo_chart_quote,
    get_merged_realtime,
    record_signal_response,
    is_tw_trading_day,
    get_twse_holidays,
    run_daily_etf_analysis,
    ETF_LIST,
    WATCHLIST_ETF,
    today_taipei,
)


def _make_weekly_sample(**overrides):
    data = {
        "price": 100.0,
        "high_52w": 115.0,
        "drop_from_high_pct": 13.04,
        "weekly_K": 30.0,
        "weekly_D": 35.0,
        "prev_weekly_K": 32.0,
        "prev_weekly_D": 34.0,
        "weekly_RSI": 42.0,
        "weekly_MA": 106.0,
        "weekly_Upper": 114.0,
        "weekly_Lower": 98.0,
        "weekly_pct_b": 0.125,
        "bias_20w": -5.66,
        "daily_K": 35.0,
        "daily_D": 38.0,
        "prev_daily_K": 36.0,
        "prev_daily_D": 37.0,
        "daily_RSI": 42.0,
        "MA5": 101.0,
        "above_ma5": False,
        "MA60": 105.0,
        "MA200": 104.0,
        "vol_ratio_3d": 1.0,
        "kd_limit": 20.0,
        "bb_std": 2.0,
    }
    data.update(overrides)
    return data


def _make_clean_state():
    return {
        "date": today_taipei().isoformat(),
        "yesterday_close": 23000.0,
        "today_notified_drops": [],
        "wave_high": 23000.0,
        "wave_notified_drops": [500, 600, 700, 800, 900, 1000],
        "signals_notified": {},
        "last_biweekly_date": "",
    }


def run_tests():
    print("=== 1. 測試技術指標計算 (RSI / KD / 股票分割還原) ===")
    closes = [100 + i for i in range(20)]
    df_up = pd.DataFrame({
        "Open": closes,
        "High": [c + 1 for c in closes],
        "Low": [c - 1 for c in closes],
        "Close": closes,
    })
    df_rsi = calculate_rsi(df_up, period=14)
    assert df_rsi["RSI"].iloc[-1] == 100.0, f"全漲波段 RSI 應為 100，實際為 {df_rsi['RSI'].iloc[-1]}"

    df_kd = calculate_kd(df_up, period=9)
    assert df_kd["K"].iloc[-1] > 80, "連續上漲波段 K 值應大於 80"

    # 測試 1拆5 未還原股價自動校正
    split_closes = [110.0, 112.0, 113.5, 22.8, 22.6, 22.9]
    df_split = pd.DataFrame({
        "Open": split_closes,
        "High": [c + 0.5 for c in split_closes],
        "Low": [c - 0.5 for c in split_closes],
        "Close": split_closes,
    })
    df_adj = _adjust_unadjusted_splits(df_split, symbol="00662.TW")
    assert 21.0 <= df_adj["Close"].iloc[0] <= 23.0, f"1拆5歷史價應縮放約5倍，實際為 {df_adj['Close'].iloc[0]}"

    print("=== 2. 測試新版 ETF 多週期入場規則 ===")
    config = get_env_config()
    config["USE_KD_STRATEGY"] = True
    config["USE_BOLLINGER_STRATEGY"] = True
    config["KD_LIMIT"] = 20.0

    # 案例 A：低波動組 00646 僅跌幅 4.8% (<7%)，即使跌破布林下軌也只觀察，不可發訊號或鎖冷卻期
    state = _make_clean_state()
    w_tier0 = _make_weekly_sample(
        price=75.9,
        high_52w=79.7,
        drop_from_high_pct=4.77,
        weekly_Lower=76.5,
        weekly_MA=77.1,
    )
    eval0 = evaluate_etf_entry("00646", ETF_LIST["00646"], w_tier0, config)
    assert eval0["tier"] == 0 and eval0["observation_only"] and not eval0["actionable"]
    msgs0 = check_etf_signals_weekly("00646", ETF_LIST["00646"], w_tier0, state, config)
    assert len(msgs0) == 0, "Tier 0 僅觀察，不應發送買進通知"
    assert state["signals_notified"]["00646"]["cooldown_until"] == "", "Tier 0 不得鎖定冷卻期"

    # 案例 B：中波動組 0050 回檔 12.5% (第1層) + 週 KD 低檔金叉 -> 觸發通知（附燈號說明與回覆連結），且尚未回覆前不鎖 28 天冷卻期
    w_0050_t1 = _make_weekly_sample(
        price=102.0,
        high_52w=116.6,
        drop_from_high_pct=12.5,
        weekly_K=22.0,
        weekly_D=20.5,
        prev_weekly_K=18.0,
        prev_weekly_D=21.0,
        weekly_RSI=34.0,
        MA200=105.0,
    )
    msgs_t1 = check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t1, state, config)
    assert len(msgs_t1) == 1, "第 1 層應觸發進場通知"
    assert state["signals_notified"]["0050"]["last_trigger_tier"] == 1
    assert state["signals_notified"]["0050"]["response_status"] == "pending"
    assert state["signals_notified"]["0050"]["cooldown_until"] == "", "未回覆前不可擅自鎖定 28 天冷卻期"
    assert "0.5 倍" in msgs_t1[0]
    assert "燈號說明" in msgs_t1[0] and "?confirm=0050" in msgs_t1[0]

    # 同天再次呼叫應去重
    assert len(check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t1, state, config)) == 0

    # 模擬使用者回覆「已加碼 500 股」→ 鎖定 28 天冷卻期
    yesterday_str = (today_taipei() - timedelta(days=2)).isoformat()
    state["signals_notified"]["0050"]["confirmed_bought"] = True
    state["signals_notified"]["0050"]["response_status"] = "bought"
    state["signals_notified"]["0050"]["cooldown_until"] = (today_taipei() + timedelta(days=26)).isoformat()
    state["signals_notified"]["0050"]["last_notified_date"] = yesterday_str
    state["signals_notified"]["0050"]["last_trigger_date"] = yesterday_str
    # 同層級已確認加碼冷卻中 → 靜音不再催買
    assert len(check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t1, state, config)) == 0

    # 案例 C：冷卻期內若隔天續跌擴大到第 2 層 (-18.0%) -> 階梯升級解鎖
    w_0050_t2 = _make_weekly_sample(
        price=95.6,
        high_52w=116.6,
        drop_from_high_pct=18.0,
        weekly_K=20.0,
        weekly_D=25.0,
        weekly_RSI=31.0,
        weekly_MA=104.0,
        MA200=105.0,
    )
    msgs_t2 = check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t2, state, config)
    assert len(msgs_t2) == 1 and "階梯升級" in msgs_t2[0], "跌入更高加碼層級應解鎖階梯補買通知"
    assert "階梯補買" in msgs_t2[0] and "不建議重複加碼" not in msgs_t2[0]
    assert state["signals_notified"]["0050"]["last_trigger_tier"] == 2
    assert state["signals_notified"]["0050"]["response_status"] == "pending"

    # 若回覆已加碼第 2 層，隔天維持在同層級應靜音
    state["signals_notified"]["0050"]["confirmed_bought"] = True
    state["signals_notified"]["0050"]["cooldown_until"] = (today_taipei() + timedelta(days=26)).isoformat()
    state["signals_notified"]["0050"]["last_notified_date"] = yesterday_str
    state["signals_notified"]["0050"]["last_trigger_date"] = yesterday_str
    msgs_same_tier_cooldown = check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t2, state, config)
    assert len(msgs_same_tier_cooldown) == 0, "已確認加碼冷卻期同層級不應發送矛盾通知"

    # 測試未回覆／未加碼且已滿 3 天 -> 溫和提醒「買點持續提醒」
    state["signals_notified"]["0050"]["confirmed_bought"] = False
    state["signals_notified"]["0050"]["response_status"] = "skipped"
    state["signals_notified"]["0050"]["cooldown_until"] = ""
    state["signals_notified"]["0050"]["last_notified_date"] = (today_taipei() - timedelta(days=4)).isoformat()
    msgs_remind = check_etf_signals_weekly("0050", ETF_LIST["0050"], w_0050_t2, state, config)
    assert len(msgs_remind) == 1 and "買點持續提醒" in msgs_remind[0]

    # 案例 D：高波動組 00830 在 -12% 時屬正常波動 (Tier 0)，必須 >= 15% 才入第 1 層；>= 30% 第 3 層顯示無矛盾 1.0 倍上限
    w_00830_12 = _make_weekly_sample(drop_from_high_pct=12.0, weekly_RSI=31.0)
    assert evaluate_etf_entry("00830", ETF_LIST["00830"], w_00830_12, config)["tier"] == 0
    w_00830_34 = _make_weekly_sample(
        price=67.45,
        high_52w=102.2,
        drop_from_high_pct=34.0,
        weekly_K=17.7,
        weekly_D=26.3,
        weekly_RSI=34.0,
        weekly_MA=81.7,
        weekly_Lower=65.1,
        MA200=85.0,
    )
    eval_830 = evaluate_etf_entry("00830", ETF_LIST["00830"], w_00830_34, config)
    assert eval_830["tier"] == 3 and eval_830["actionable"], "緩跌 -34% 且處於週線下與低 RSI 應被辨識為第 3 層買點"
    assert "1.5 倍" not in eval_830["tier_action"], "高波動組不應出現矛盾的 1.5 倍建議"

    # 案例 E：校準後 0050 第3層深跌＋年線下 (-22.8%, bias_200d -7.8%) 應評分 >= 65 (不再只有 60 分)
    w_0050_t3 = _make_weekly_sample(
        price=90.0,
        high_52w=116.6,
        drop_from_high_pct=22.81,
        weekly_K=25.45,
        weekly_D=29.34,
        weekly_RSI=44.27,
        daily_RSI=44.93,
        weekly_MA=102.6,
        weekly_Lower=88.0,
        weekly_pct_b=0.14,
        bias_20w=-12.27,
        MA200=97.6,
    )
    eval_0050_t3 = evaluate_etf_entry("0050", ETF_LIST["0050"], w_0050_t3, config)
    assert eval_0050_t3["entry_score"] >= 65, f"校準後第3層深跌應達優質加碼點(>=65)，實際={eval_0050_t3['entry_score']}"
    assert eval_0050_t3["entry_style"] == "left_side"

    # 案例 F：週布林 %B <= 8% 貼近下軌 + 爆量洗盤 + 站上 MA5 右側轉強
    w_right_vol = _make_weekly_sample(
        price=98.8,
        high_52w=115.0,
        drop_from_high_pct=14.1,
        weekly_K=21.0,
        weekly_D=19.5,
        prev_weekly_K=17.0,
        prev_weekly_D=20.0,
        weekly_Lower=98.0,
        weekly_Upper=114.0,
        weekly_pct_b=0.05,
        above_ma5=True,
        vol_ratio_3d=2.2,
    )
    eval_rv = evaluate_etf_entry("0050", ETF_LIST["0050"], w_right_vol, config)
    assert eval_rv["entry_style"] == "right_side" and eval_rv["has_volume_capitulation"]
    assert any("%B=" in s for s in eval_rv["triggered_strategies"])
    assert eval_rv["entry_score"] > eval_0050_t3["entry_score"] - 5

    print("=== 3. 測試大盤下跌警報回歸檢查（含百分比模式、舊資料防護與統一 +/- 符號） ===")
    pts_cfg = dict(config, DROP_MODE="points", DROP_THRESHOLD=500.0, DROP_STEP=100.0)
    res = check_market_drop(22700.0, 23000.0, state, pts_cfg)
    assert len(res["messages"]) == 0
    assert res["today_change"] == -300.0

    # 百分比模式：38,000 點跌 500 點 (-1.3%) 不觸發；跌 960 點 (-2.53%) 觸發 -2.5%
    pct_cfg = dict(config, DROP_MODE="pct", DROP_PCT_THRESHOLD=2.5, DROP_PCT_STEP=1.0)
    pct_state = _make_clean_state()
    pct_state["yesterday_close"] = 38000.0
    pct_state["wave_high"] = 38000.0
    pct_state["wave_notified_drops"] = []
    with patch("tracker.is_tw_stock_market_hours", return_value=True):
        assert len(check_market_drop(37500.0, 38000.0, pct_state, pct_cfg, is_fresh=True)["messages"]) == 0
        r_pct = check_market_drop(37040.0, 38000.0, pct_state, pct_cfg, is_fresh=True)
        assert len(r_pct["messages"]) == 1 and "-2.5%" in r_pct["messages"][0]
        assert "2.5%" in pct_state["today_notified_drops"]

    # 3a. 非今日最新資料 (stale fallback)：禁止觸發警報或汙染 state
    stale_state = _make_clean_state()
    stale_state["yesterday_close"] = 37271.13
    res_stale = check_market_drop(38667.49, 39520.69, stale_state, pts_cfg, is_fresh=False)
    assert len(res_stale["messages"]) == 0, "舊資料不得觸發大盤警報"
    assert stale_state["yesterday_close"] == 37271.13, "舊資料不得覆寫 yesterday_close"
    assert stale_state["today_notified_drops"] == [], "舊資料不得寫入 today_notified_drops"

    # 3b. 盤中真實大跌 -853.20：符號統一為負值 (-853.20 點)
    live_state = _make_clean_state()
    live_state["yesterday_close"] = 39520.69
    live_state["wave_high"] = 39520.69
    with patch("tracker.is_tw_stock_market_hours", return_value=True):
        res_down = check_market_drop(38667.49, 39520.69, live_state, pts_cfg, is_fresh=True)
        assert len(res_down["messages"]) == 1
        assert "今日漲跌：-853.20 點" in res_down["messages"][0]
        assert "距波段高點：-853.20 點" in res_down["messages"][0]
        assert "上個交易日收盤指數：39520.69" in res_down["messages"][0]
        assert "昨日收盤指數" not in res_down["messages"][0]

        # 3c. 波段仍低於高點但當日上漲 +500：顯示「今日漲跌：+500.00 點」，不再出現「當日下跌 +500」
        live_state2 = _make_clean_state()
        live_state2["yesterday_close"] = 37000.0
        live_state2["wave_high"] = 39000.0
        res_up_wave = check_market_drop(37500.0, 37000.0, live_state2, pts_cfg, is_fresh=True)
        assert len(res_up_wave["messages"]) == 1
        assert "今日漲跌：+500.00 點" in res_up_wave["messages"][0]
        assert "距波段高點：-1500.00 點" in res_up_wave["messages"][0]
        assert "當日下跌點數" not in res_up_wave["messages"][0]

    print("=== 4. 測試 Yahoo Close=NaN 異常列清理與 JSON 安全消毒 ===")
    idx = pd.date_range("2026-12-01", periods=5, freq="B")
    df_nan = pd.DataFrame({
        "Open": [100.0, 101.0, 102.0, 103.0, np.nan],
        "High": [101.0, 102.0, 103.0, 104.0, 99.0],
        "Low": [99.0, 100.0, 101.0, 102.0, 95.0],
        "Close": [100.5, 101.5, 102.5, 103.5, np.nan],
        "Volume": [1000, 1100, 1200, 1300, 0],
    }, index=idx)
    df_cleaned = _clean_ohlc_df(df_nan)
    assert len(df_cleaned) == 4 and not df_cleaned["Close"].isna().any()
    df_rt = _append_or_update_realtime_bar(df_cleaned, 96.5, trade_date=date(2026, 12, 7))
    assert len(df_rt) == 5 and float(df_rt.iloc[-1]["Close"]) == 96.5
    safe_payload = sanitize_json_data({"price": np.float64(96.5), "bad": float("nan"), "flag": np.bool_(True)})
    assert safe_payload["bad"] is None and safe_payload["flag"] is True
    json.dumps(safe_payload, allow_nan=False)

    print("=== 5. 測試 Discord 批次 Embed 合併與 429 重試處理 ===")
    batch_payload = _build_discord_payload(["📊【0050 — 進場訊號】\nA", "📊【00830 — 進場訊號】\nB"])
    assert len(batch_payload["embeds"]) == 2
    chunks = _chunk_discord_messages(["msg"] * 12, max_embeds=8)
    assert len(chunks) == 2 and len(chunks[0]) == 8 and len(chunks[1]) == 4

    resp_429 = MagicMock(status_code=429, headers={"Retry-After": "0.1"}, text='{"retry_after":0.1}')
    resp_204 = MagicMock(status_code=204, headers={}, text="")
    with patch("tracker.requests.post", side_effect=[resp_429, resp_204]) as mock_post, patch("tracker.time.sleep"):
        ok, _ = send_discord_message(
            "🔔 測試",
            force=True,
            webhook_url="https://discord.com/api/webhooks/123/abc",
        )
        assert ok and mock_post.call_count == 2

    rewritten = _rewrite_discord_url_with_proxy(
        "https://discord.com/api/webhooks/123/abc",
        "https://discord-relay.example.workers.dev/",
    )
    assert rewritten == "https://discord-relay.example.workers.dev/api/webhooks/123/abc"
    with patch("tracker.requests.post", return_value=resp_204) as mock_post_proxy:
        ok, _ = send_discord_message(
            "🔔 代理測試",
            force=True,
            webhook_url="https://discord.com/api/webhooks/123/abc",
            proxy_url="https://discord-relay.example.workers.dev",
        )
        assert ok and mock_post_proxy.call_args.args[0] == "https://discord-relay.example.workers.dev/api/webhooks/123/abc"

    print("=== 6. 測試我的持股健檢與再平衡引擎 ===")
    from portfolio import analyze_portfolio, parse_batch_holdings_text
    batch = parse_batch_holdings_text("0050 1000\n3706 1000\n00713 500\n006208 200\n00933B 1000\n00878 500\n00858 300\n00646 100")
    assert len(batch) == 8
    pf_res = analyze_portfolio(
        batch,
        profile="balanced",
        fetch_market_data=False,
        price_overrides={
            "0050": 90.0, "3706": 70.0, "00713": 58.0, "006208": 200.0,
            "00933B": 16.0, "00878": 28.0, "00858": 35.0, "00646": 75.0,
        },
    )
    assert pf_res["holdings_count"] == 8
    assert pf_res["total_value"] > 0
    assert abs(sum(a["actual_pct"] for a in pf_res["allocation"]) - 100.0) < 0.01
    warn_titles = " ".join(w["title"] for w in pf_res["warnings"])
    assert "0050 + 006208" in warn_titles, "應偵測出 0050 與 006208 指數重疊"
    assert "00858 + 00646" in warn_titles or "00646 + 00858" in warn_titles, "應偵測出 00646 與 00858 S&P500 重疊"
    assert "3706" in warn_titles, "應偵測出單一個股 3706 集中風險超過 10%"
    assert pf_res["tw_exposure_pct"] > 75.0
    assert len(pf_res["buy_plan"]) >= 1, "應依持股缺口與預算產生 buy_plan 建議買進股數"
    assert sum(p["allocated_amount"] for p in pf_res["buy_plan"]) <= 20050
    json.dumps(pf_res, allow_nan=False)

    print("=== 7. 測試 Yahoo 奇摩即時報價解析與推薦標的主儀表板一致性 ===")
    mock_yh_resp = MagicMock(status_code=200)
    mock_yh_resp.json.return_value = [
        {
            "symbol": "^TWII",
            "symbolName": "加權指數",
            "price": {"raw": "37822.84", "fmt": "37,822.84", "sort": 37822.84},
            "regularMarketPreviousClose": {"raw": "37271.13", "fmt": "37,271.13", "sort": 37271.13},
            "regularMarketTime": "2026-12-24T01:39:50Z",
        },
        {
            "symbol": "00933B.TWO",
            "symbolName": "國泰10Y+金融債",
            "price": {"raw": "15.68", "fmt": "15.68", "sort": 15.68},
            "regularMarketPreviousClose": {"raw": "15.66", "fmt": "15.66", "sort": 15.66},
            "regularMarketTime": "2026-12-24T01:34:42Z",
        },
    ]
    with patch("tracker.requests.get", return_value=mock_yh_resp) as mock_get:
        yh_out = get_yahoo_tw_realtime(["^TWII", "00933B.TWO"])
        assert mock_get.called
        assert yh_out["t00"]["price"] == 37822.84
        assert yh_out["t00"]["yesterday_close"] == 37271.13
        assert yh_out["t00"]["trade_date"] == date(2026, 12, 24)
        assert yh_out["00933B"]["price"] == 15.68
        assert yh_out["00933B"]["trade_date"] == date(2026, 12, 24)

    # 測試 get_merged_realtime 在 TWSE 回空時自動補齊 Yahoo 奇摩即時報價（固定日期避免跨日後失效）
    with patch("tracker.today_taipei", return_value=date(2026, 12, 24)), \
         patch("tracker.get_twse_realtime", return_value={}), \
         patch("tracker.get_yahoo_tw_realtime", return_value=yh_out):
        merged = get_merged_realtime()
        assert merged["t00"]["price"] == 37822.84
        assert merged["00933B"]["price"] == 15.68

    # 測試 Yahoo chart/v8 (range=1d) 精準取得 chartPreviousClose（避免歷史日線 12/23 Close=None 抓錯 12/22 收盤）
    mock_chart_resp = MagicMock(status_code=200)
    mock_chart_resp.json.return_value = {
        "chart": {
            "result": [{
                "meta": {
                    "symbol": "^TWII",
                    "regularMarketPrice": 37766.5,
                    "chartPreviousClose": 37271.13,
                    "previousClose": None,
                    "regularMarketTime": 1798075435,
                }
            }]
        }
    }
    with patch("tracker.requests.get", return_value=mock_chart_resp):
        chart_out = get_yahoo_chart_quote("^TWII")
        assert chart_out["price"] == 37766.5
        assert chart_out["yesterday_close"] == 37271.13
        assert chart_out["trade_date"] == date(2026, 12, 24)

    # 測試 get_merged_realtime 在 TWSE 與 Yahoo TW 皆回空時，自動退回 Yahoo chart/v8 取得正確昨收
    with patch("tracker.today_taipei", return_value=date(2026, 12, 24)), \
         patch("tracker.get_twse_realtime", return_value={}), \
         patch("tracker.get_yahoo_tw_realtime", return_value={}), \
         patch("tracker.get_yahoo_chart_quote", return_value=chart_out):
        merged_chart = get_merged_realtime()
        assert merged_chart["t00"]["price"] == 37766.5
        assert merged_chart["t00"]["yesterday_close"] == 37271.13

    # 測試 check_market_drop 遇昨收校正 > 100 點且實際上漲時，自動清除先前誤寫入之 today_notified_drops 與 wave_high
    heal_state = _make_clean_state()
    heal_state["yesterday_close"] = 38667.49
    heal_state["wave_high"] = 38667.49
    heal_state["today_notified_drops"] = [500, 600, 700, 800, 900]
    heal_state["wave_notified_drops"] = [500, 600, 700, 800, 900]
    with patch("tracker.is_tw_stock_market_hours", return_value=True):
        healed = check_market_drop(37766.5, 37271.13, heal_state, config, is_fresh=True)
        assert healed["today_change"] > 490.0
        assert heal_state["yesterday_close"] == 37271.13
        assert heal_state["today_notified_drops"] == []
        assert heal_state["wave_high"] == 37766.5
        assert heal_state["wave_notified_drops"] == []

    # 驗證儀表板 13 檔、無與觀察池重複，且所有投組推薦標的皆位於儀表板 ETF_LIST
    assert len(ETF_LIST) == 13, f"ETF_LIST 應有 13 檔，實際 {len(ETF_LIST)}"
    overlap_codes = set(ETF_LIST.keys()) & set(WATCHLIST_ETF.keys())
    assert not overlap_codes, f"ETF_LIST 與 WATCHLIST_ETF 不可重複：{overlap_codes}"
    from portfolio import PROFILE_TARGETS
    for p_name, p_cfg in PROFILE_TARGETS.items():
        for field in ("suggest_eq", "suggest_bond"):
            for sym in [s.strip() for s in p_cfg[field].split("/")]:
                assert sym in ETF_LIST, f"投組 {p_name}.{field} 推薦標的 {sym} 必須在主儀表板 ETF_LIST 中"

    print("=== 8. 測試債券防禦組獨立評估規則 ===")
    assert ETF_LIST["00933B"]["group"] == "bond"
    assert ETF_LIST["00772B"]["group"] == "bond"
    assert ETF_LIST["00719B"]["group"] == "bond"
    # 00933B 目前在年線上方 +1.5%、離高點 -1.3%：獨立債券評分應落在中性定期定額區 (30~45)，而非股票公式的 3 分
    bond_now = _make_weekly_sample(
        price=15.68, high_52w=15.89, drop_from_high_pct=1.31,
        weekly_K=78.3, weekly_D=79.2, weekly_RSI=55.7, daily_RSI=51.9,
        weekly_MA=15.37, weekly_Lower=15.10, bias_20w=1.99, MA200=15.45,
    )
    ev_bond_now = evaluate_etf_entry("00933B", ETF_LIST["00933B"], bond_now, config)
    assert ev_bond_now["group"] == "bond" and ev_bond_now["group_label"] == "債券防禦組"
    assert 25 <= ev_bond_now["entry_score"] <= 45, f"債券目前合理偏高水位應約 30~40 分，實際 {ev_bond_now['entry_score']}"
    assert not ev_bond_now["actionable"]

    # 債券若回檔 -5.5%、位於年線下 -2.5%：應觸發第 2 層折價加碼且評分 >= 75
    bond_dip = _make_weekly_sample(
        price=15.01, high_52w=15.89, drop_from_high_pct=5.54,
        weekly_K=24.0, weekly_D=28.0, weekly_RSI=39.0, daily_RSI=36.0,
        weekly_MA=15.40, weekly_Lower=15.05, bias_20w=-2.53, MA200=15.40,
    )
    ev_bond_dip = evaluate_etf_entry("00933B", ETF_LIST["00933B"], bond_dip, config)
    assert ev_bond_dip["tier"] == 2 and ev_bond_dip["actionable"]
    assert ev_bond_dip["entry_score"] >= 75, f"債券折價區評分應 >= 75，實際 {ev_bond_dip['entry_score']}"

    # 測試 record_signal_response (使用暫存檔不汙染正式 state.json)
    import tempfile, os, tracker as _tr
    with tempfile.TemporaryDirectory() as td:
        orig_state_file = _tr.STATE_FILE
        try:
            _tr.STATE_FILE = os.path.join(td, "state.json")
            res_b = record_signal_response("00878", "bought", shares=500, price=27.65)
            assert res_b["confirmed_bought"] is True and res_b["last_bought_shares"] == 500.0 and res_b["cooldown_until"] != ""
            res_s = record_signal_response("00878", "skipped")
            assert res_s["confirmed_bought"] is False and res_s["cooldown_until"] == "" and res_s["response_status"] == "skipped"
        finally:
            _tr.STATE_FILE = orig_state_file

    # 測試 portfolio.py 債券防禦組 group 同步
    from portfolio import ASSET_CATALOG, infer_asset_meta
    assert ASSET_CATALOG["00933B"]["group"] == "bond"
    assert infer_asset_meta("00999B")["group"] == "bond"

    print("=== 9. 測試台股休市自動判斷與停發推播防護 ===")
    import tracker as _tr2
    # 週末判斷
    ok_sat, reason_sat = is_tw_trading_day(date(2026, 12, 26))
    assert (not ok_sat) and "週末" in reason_sat
    # 證交所行事曆解析（排除「開始交易日／最後交易日」）
    mock_hol_resp = MagicMock(status_code=200)
    mock_hol_resp.json.return_value = {
        "data": [
            ["2027-01-01", "中華民國開國紀念日", "依規定放假1日。"],
            ["2027-01-04", "國曆新年開始交易日", "國曆新年開始交易。"],
            ["2027-02-01", "農曆春節前最後交易日", "農曆春節前最後交易。"],
            ["2027-02-02", "市場無交易，僅辦理結算交割作業。", ""],
            ["2027-12-24", "行憲紀念日", "補假1日。"],
        ]
    }
    _tr2._HOLIDAY_CACHE.clear()
    with patch("tracker.requests.get", return_value=mock_hol_resp):
        hols = get_twse_holidays(2027)
        assert "2027-01-01" in hols and "2027-02-02" in hols and "2027-12-24" in hols
        assert "2027-01-04" not in hols and "2027-02-01" not in hols
        assert is_tw_trading_day(date(2027, 1, 1))[0] is False
        assert is_tw_trading_day(date(2027, 1, 4))[0] is True

    # 模擬 12/25（證交所行事曆未列但即時 t00 仍停在 12/24）-> 排程每日精選必須略過且不發 Discord
    with patch("tracker.today_taipei", return_value=date(2026, 12, 25)), \
         patch("tracker.is_tw_trading_day", return_value=(True, "")), \
         patch("tracker.get_merged_realtime", return_value={"t00": {"price": 38040.02, "yesterday_close": 37271.13, "trade_date": date(2026, 12, 24)}}), \
         patch("tracker.send_notification") as mock_send:
        dp_res = run_daily_etf_analysis(force=False, send_line=True)
        assert dp_res["status"] == "skipped" and "休市" in dp_res["message"]
        assert mock_send.call_count == 0, "休市日絕對不可發送每日精選 Discord 通知"

    print("\n所有測試皆通過！")


if __name__ == "__main__":
    run_tests()
