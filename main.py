import os
import json
import logging
from fastapi import FastAPI, HTTPException, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from datetime import datetime, timedelta

from tracker import (
    run_tracking_cycle, get_env_config, send_line_message, send_discord_message,
    get_historical_and_indicators, now_taipei, ETF_LIST, GROUP_LABELS,
    run_biweekly_etf_analysis, WATCHLIST_ETF, sanitize_json_data,
    record_signal_response, scan_radar_80plus
)
from portfolio import (
    load_portfolio, save_portfolio, analyze_portfolio, parse_batch_holdings_text
)
from scheduler import start_scheduler, shutdown_scheduler

# 設定日誌
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("main")

app = FastAPI(title="台灣大盤與 ETF 追蹤通知 App")

# 解決跨域問題
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 快取機制，避免前端輪詢時過於頻繁請求 API (設為 20 秒，以適應每分鐘自動更新)
CACHE_DURATION = timedelta(seconds=20)
last_fetch_time = None
cached_data = None
RADAR_CACHE_DURATION = timedelta(minutes=20)
radar_last_fetch = None
radar_cached_data = None

# 目錄結構定義
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "static")
TEMPLATES_DIR = os.path.join(BASE_DIR, "templates")

# 確保目錄存在
os.makedirs(STATIC_DIR, exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, "css"), exist_ok=True)
os.makedirs(os.path.join(STATIC_DIR, "js"), exist_ok=True)
os.makedirs(TEMPLATES_DIR, exist_ok=True)

# 掛載靜態檔案 (如果 static 資料夾有檔案的話)
if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

class ConfigUpdate(BaseModel):
    DISCORD_WEBHOOK_URL: str = ""
    DISCORD_WEBHOOK_MARKET: str = ""
    DISCORD_WEBHOOK_SIGNAL: str = ""
    DISCORD_WEBHOOK_DAILY: str = ""
    DISCORD_PROXY_URL: str = ""
    LINE_CHANNEL_ACCESS_TOKEN: str = ""
    LINE_USER_ID: str = ""
    DROP_MODE: str = "pct"
    DROP_PCT_THRESHOLD: float = 2.5
    DROP_PCT_STEP: float = 1.0
    DROP_THRESHOLD: float
    DROP_STEP: float
    USE_KD_STRATEGY: bool
    USE_BOLLINGER_STRATEGY: bool
    KD_LIMIT: float

@app.on_event("startup")
async def startup_event():
    # 啟動排程器
    start_scheduler()
    # 啟動時先跑一次以更新快取
    global last_fetch_time, cached_data
    try:
        # 啟動時先跑一次以更新快取（靜音模式，避免重啟時誤發通知）
        cached_data = run_tracking_cycle(send_notifications=False)
        last_fetch_time = now_taipei()
    except Exception as e:
        logger.error(f"啟動時初始化數據失敗: {e}")

@app.on_event("shutdown")
async def shutdown_event():
    shutdown_scheduler()

@app.get("/", response_class=HTMLResponse)
async def get_index():
    index_path = os.path.join(TEMPLATES_DIR, "index.html")
    if os.path.exists(index_path):
        return FileResponse(index_path)
    return HTMLResponse("<h3>index.html 尚未建立，請確認前端檔案已就緒。</h3>")

@app.get("/health")
async def health_check():
    """健康檢查端點，供 Keep-Alive 防休眠機制與外部 Cron 服務使用"""
    from scheduler import scheduler
    jobs = []
    if scheduler.running:
        jobs = [{"id": job.id, "name": job.name, "next_run": str(job.next_run_time)} for job in scheduler.get_jobs()]
    return {
        "status": "ok",
        "scheduler_running": scheduler.running,
        "jobs_count": len(jobs),
        "jobs": jobs,
        "timestamp": now_taipei().isoformat()
    }

@app.get("/api/status")
async def get_status():
    global last_fetch_time, cached_data
    now = now_taipei()
    
    # 若無快取或快取已過期，則重新獲取最新報價（靜音模式：網頁輪詢不重複發送推播，推播統一由排程器與 /api/trigger 負責）
    if not cached_data or not last_fetch_time or (now - last_fetch_time) > CACHE_DURATION:
        try:
            cached_data = run_tracking_cycle(send_notifications=False)
            last_fetch_time = now
        except Exception as e:
            logger.error(f"重新獲取資料失敗: {e}")
            if not cached_data:
                raise HTTPException(status_code=500, detail=str(e))
                
    return {
        "success": True,
        "last_update": last_fetch_time.isoformat() if last_fetch_time else None,
        "data": cached_data
    }

@app.post("/api/trigger")
async def trigger_monitoring():
    """手動強制觸發一次追蹤循環，並更新快取"""
    global last_fetch_time, cached_data
    try:
        cached_data = run_tracking_cycle()
        last_fetch_time = now_taipei()
        return {"success": True, "message": "已成功強制執行追蹤並更新數據", "data": cached_data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"手動觸發失敗: {e}")

@app.post("/api/test_line")
async def test_line_notification(request: Request):
    """測試 LINE 推播通知"""
    try:
        body = await request.json()
        test_msg = body.get("message", "🔔 這是一條來自台灣大盤指數追蹤系統的測試通知！")
    except:
        test_msg = "🔔 這是一條來自台灣大盤指數追蹤系統的測試通知！"
        
    success = send_line_message(test_msg, force=True)
    if success:
        return {"success": True, "message": "測試通知已發送，請檢查您的 LINE。"}
    else:
        raise HTTPException(status_code=400, detail="發送失敗，請確認 LINE Token/User ID 是否正確，或本月 200 則免費額度是否已用罄。")

@app.post("/api/test_discord")
async def test_discord_notification(request: Request):
    """測試 Discord Webhook 推播通知（支援指定 channel_type、未儲存 webhook_url 與 Cloudflare Worker proxy_url）"""
    webhook_url = ""
    proxy_url = ""
    channel_type = "default"
    test_msg = "🔔【測試通知】台股與 ETF 智慧監控系統\n恭喜！您的 Discord Webhook 已成功連線，未來通知將會即時推播至此頻道！"
    try:
        body = await request.json()
        if body.get("channel_type") in ("default", "market", "signal", "daily"):
            channel_type = body["channel_type"]
        if body.get("message"):
            test_msg = body["message"]
        if body.get("proxy_url"):
            proxy_url = body["proxy_url"].strip().rstrip("/")
        if body.get("webhook_url"):
            candidate = body["webhook_url"].strip()
            # 若不是遮蔽字串才覆蓋測試，否則用系統已儲存對應頻道的 URL
            if "..." not in candidate and candidate != "已設定":
                webhook_url = candidate
    except Exception:
        pass

    success, detail = send_discord_message(
        test_msg, force=True, webhook_url=webhook_url, channel_type=channel_type, proxy_url=proxy_url
    )
    if success:
        return {"success": True, "message": f"測試通知已發送（頻道類型：{channel_type}），請查看您的 Discord 頻道！"}
    else:
        raise HTTPException(status_code=400, detail=detail)

def _mask_discord_url(url: str) -> str:
    """遮蔽 Discord Webhook URL 後半段 token，避免前端洩漏"""
    if not url:
        return ""
    if len(url) > 45:
        return url[:42] + "..." + url[-6:]
    return "已設定"

def _resolve_webhook_to_save(incoming: str, current: str, label: str) -> str:
    """驗證與解析欲儲存的 Discord Webhook URL（保留遮蔽值並檢查格式）"""
    val = (incoming or "").strip()
    if "..." in val or val == "已設定":
        return current
    if val and not (
        val.startswith("https://discord.com/api/webhooks/")
        or val.startswith("https://discordapp.com/api/webhooks/")
        or (val.startswith("https://") and "/api/webhooks/" in val)
    ):
        raise HTTPException(status_code=400, detail=f"{label} 格式不正確，應以 https://discord.com/api/webhooks/ 開頭。")
    return val

@app.get("/api/config")
async def get_config():
    """取得當前配置 (部分敏感資訊會遮蔽)"""
    config = get_env_config()
    
    # 遮蔽 LINE Token
    token = config["LINE_CHANNEL_ACCESS_TOKEN"]
    masked_token = ""
    if token:
        masked_token = token[:6] + "..." + token[-6:] if len(token) > 12 else "已設定"
        
    discord_url = config["DISCORD_WEBHOOK_URL"]
    discord_market = config["DISCORD_WEBHOOK_MARKET"]
    discord_signal = config["DISCORD_WEBHOOK_SIGNAL"]
    discord_daily = config["DISCORD_WEBHOOK_DAILY"]
    return {
        "DISCORD_WEBHOOK_URL_MASKED": _mask_discord_url(discord_url),
        "DISCORD_WEBHOOK_MARKET_MASKED": _mask_discord_url(discord_market),
        "DISCORD_WEBHOOK_SIGNAL_MASKED": _mask_discord_url(discord_signal),
        "DISCORD_WEBHOOK_DAILY_MASKED": _mask_discord_url(discord_daily),
        "DISCORD_PROXY_URL": config["DISCORD_PROXY_URL"],
        "DISCORD_CONFIGURED": bool(discord_url or discord_market or discord_signal or discord_daily),
        "LINE_CHANNEL_ACCESS_TOKEN_MASKED": masked_token,
        "LINE_USER_ID": config["LINE_USER_ID"],
        "DROP_MODE": config["DROP_MODE"],
        "DROP_PCT_THRESHOLD": config["DROP_PCT_THRESHOLD"],
        "DROP_PCT_STEP": config["DROP_PCT_STEP"],
        "DROP_THRESHOLD": config["DROP_THRESHOLD"],
        "DROP_STEP": config["DROP_STEP"],
        "USE_KD_STRATEGY": config["USE_KD_STRATEGY"],
        "USE_BOLLINGER_STRATEGY": config["USE_BOLLINGER_STRATEGY"],
        "KD_LIMIT": config["KD_LIMIT"]
    }

@app.post("/api/config")
async def update_config(update_data: ConfigUpdate):
    """更新環境變數設定"""
    env_path = os.path.join(BASE_DIR, ".env")
    current_config = get_env_config()
    
    # 如果使用者傳入的 LINE Token 為遮蔽格式，保留現有 Token
    token_to_save = update_data.LINE_CHANNEL_ACCESS_TOKEN.strip()
    if "..." in token_to_save or token_to_save == "已設定":
        token_to_save = current_config["LINE_CHANNEL_ACCESS_TOKEN"]

    discord_to_save = _resolve_webhook_to_save(
        update_data.DISCORD_WEBHOOK_URL, current_config["DISCORD_WEBHOOK_URL"], "預設 Discord Webhook URL"
    )
    discord_market_to_save = _resolve_webhook_to_save(
        update_data.DISCORD_WEBHOOK_MARKET, current_config["DISCORD_WEBHOOK_MARKET"], "大盤暴跌警報 Webhook URL"
    )
    discord_signal_to_save = _resolve_webhook_to_save(
        update_data.DISCORD_WEBHOOK_SIGNAL, current_config["DISCORD_WEBHOOK_SIGNAL"], "ETF 進場訊號 Webhook URL"
    )
    discord_daily_to_save = _resolve_webhook_to_save(
        update_data.DISCORD_WEBHOOK_DAILY, current_config["DISCORD_WEBHOOK_DAILY"], "每日精選 Webhook URL"
    )
    proxy_to_save = (update_data.DISCORD_PROXY_URL or "").strip().rstrip("/")
    if proxy_to_save and not proxy_to_save.startswith("https://"):
        raise HTTPException(status_code=400, detail="Cloudflare Worker 轉發代理網址必須以 https:// 開頭。")
        
    env_lines = [
        f"DISCORD_WEBHOOK_URL={discord_to_save}",
        f"DISCORD_WEBHOOK_MARKET={discord_market_to_save}",
        f"DISCORD_WEBHOOK_SIGNAL={discord_signal_to_save}",
        f"DISCORD_WEBHOOK_DAILY={discord_daily_to_save}",
        f"DISCORD_PROXY_URL={proxy_to_save}",
        f"LINE_CHANNEL_ACCESS_TOKEN={token_to_save}",
        f"LINE_USER_ID={update_data.LINE_USER_ID.strip()}",
        f"DROP_MODE={update_data.DROP_MODE if update_data.DROP_MODE in ('pct', 'points') else 'pct'}",
        f"DROP_PCT_THRESHOLD={update_data.DROP_PCT_THRESHOLD}",
        f"DROP_PCT_STEP={update_data.DROP_PCT_STEP}",
        f"DROP_THRESHOLD={update_data.DROP_THRESHOLD}",
        f"DROP_STEP={update_data.DROP_STEP}",
        f"USE_KD_STRATEGY={1 if update_data.USE_KD_STRATEGY else 0}",
        f"USE_BOLLINGER_STRATEGY={1 if update_data.USE_BOLLINGER_STRATEGY else 0}",
        f"KD_PERIOD=9",
        f"KD_LIMIT={update_data.KD_LIMIT}",
        f"BOLLINGER_PERIOD=20",
        f"BOLLINGER_STD_DEV=2.0"
    ]
    
    try:
        with open(env_path, "w", encoding="utf-8") as f:
            f.write("\n".join(env_lines) + "\n")
            
        # 重新載入環境變數並同步更新 os.environ
        from dotenv import load_dotenv
        load_dotenv(env_path, override=True)
        
        # 更新數據快取（靜音模式，避免儲存設定瞬間重複發送通知）
        global last_fetch_time, cached_data
        cached_data = run_tracking_cycle(send_notifications=False)
        last_fetch_time = now_taipei()
        
        return {"success": True, "message": "設定已成功儲存並生效"}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"儲存設定檔失敗: {e}")

@app.get("/api/chart/{symbol}")
async def get_chart_data(symbol: str):
    """取得歷史日K線與指標數據以繪製圖表"""
    config = get_env_config()
    # 將 symbol 格式化
    yf_symbol = symbol
    if symbol == "TWII":
        yf_symbol = "^TWII"
    elif symbol in ETF_LIST:
        yf_symbol = ETF_LIST[symbol]["yf"]
        
    try:
        info = get_historical_and_indicators(yf_symbol, config)
        if not info or "df" not in info:
            raise HTTPException(status_code=404, detail="找不到對應的標的數據")
            
        df = info["df"].tail(40) # 只取最近 40 天畫圖，維持介面清晰度
        
        # 整理成 Chart.js 相容格式
        labels = [d.strftime("%m/%d") for d in df.index]
        close_prices = df["Close"].tolist()
        
        chart_data = {
            "labels": labels,
            "prices": close_prices,
        }
        
        if yf_symbol != "^TWII":
            chart_data.update({
                "K": df["K"].tolist(),
                "D": df["D"].tolist(),
                "MA": df["MA"].tolist(),
                "Upper": df["Upper"].tolist(),
                "Lower": df["Lower"].tolist(),
            })
            
        return {"success": True, "symbol": symbol, "data": sanitize_json_data(chart_data)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"讀取圖表數據失敗: {e}")

@app.get("/api/radar/80plus")
def get_radar_80plus(force: int = 0, min_score: int = 80):
    """自動掃描台股主流 ETF 並回傳進場評分 >= min_score 的標的（含 20 分鐘快取避免頻繁打 Yahoo）"""
    global radar_last_fetch, radar_cached_data
    now = now_taipei()
    if (
        force != 1
        and radar_cached_data
        and radar_last_fetch
        and radar_cached_data.get("min_score") == min_score
        and (now - radar_last_fetch) < RADAR_CACHE_DURATION
    ):
        return {"success": True, "cached": True, "data": radar_cached_data}
    try:
        radar_cached_data = scan_radar_80plus(min_score=min_score)
        radar_last_fetch = now
        return {"success": True, "cached": False, "data": radar_cached_data}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"掃描 80+ 雷達失敗: {e}")

@app.get("/api/analysis/biweekly")
def get_biweekly_analysis():
    """獲取長線 ETF 雙週分析資料（不發送 LINE）"""
    try:
        res = run_biweekly_etf_analysis(force=True, send_line=False)
        return {"success": True, "data": sanitize_json_data(res)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"執行雙週分析失敗: {e}")

@app.post("/api/analysis/biweekly/trigger")
def trigger_biweekly_analysis():
    """手動觸發長線 ETF 雙週分析並發送 LINE 推播"""
    try:
        res = run_biweekly_etf_analysis(force=True, send_line=True)
        return {"success": True, "data": sanitize_json_data(res)}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"觸發雙週分析失敗: {e}")

class PortfolioPayload(BaseModel):
    holdings: list[dict] = []
    profile: str = "balanced"
    batch_text: str = ""
    budget: float = 20000.0

class SignalResponsePayload(BaseModel):
    code: str
    action: str  # "bought" | "skipped" | "reset"
    shares: float = 0.0
    price: float | None = None
    add_to_portfolio: bool = True

@app.post("/api/signal/respond")
def respond_to_signal(payload: SignalResponsePayload):
    """記錄使用者對進場訊號的實際回覆（是否已加碼與股數），同步更新冷卻期與我的持股"""
    global last_fetch_time, cached_data
    code = (payload.code or "").strip().upper()
    if not code:
        raise HTTPException(status_code=400, detail="請提供有效的 ETF 代號")
    action = (payload.action or "").strip().lower()
    if action not in ("bought", "skipped", "not_bought", "reset"):
        raise HTTPException(status_code=400, detail="action 必須為 bought / skipped / reset")

    sig_state = record_signal_response(
        code=code,
        action=action,
        shares=payload.shares,
        price=payload.price,
    )

    updated_holdings = None
    if action == "bought" and payload.add_to_portfolio and payload.shares > 0:
        pf = load_portfolio()
        holdings = list(pf.get("holdings", []))
        found = False
        for h in holdings:
            if (h.get("code") or "").strip().upper() == code:
                old_shares = float(h.get("shares") or 0.0)
                new_shares = old_shares + float(payload.shares)
                old_cost = h.get("avg_cost")
                if old_cost and payload.price and float(payload.price) > 0:
                    h["avg_cost"] = round(
                        (old_shares * float(old_cost) + float(payload.shares) * float(payload.price)) / new_shares,
                        4,
                    )
                elif not old_cost and payload.price and float(payload.price) > 0:
                    h["avg_cost"] = round(float(payload.price), 4)
                h["shares"] = round(new_shares, 4) if new_shares % 1 else int(new_shares)
                found = True
                break
        if not found:
            holdings.append({
                "code": code,
                "name": ETF_LIST.get(code, {}).get("name", code),
                "shares": round(float(payload.shares), 4) if float(payload.shares) % 1 else int(payload.shares),
                "avg_cost": round(float(payload.price), 4) if payload.price and float(payload.price) > 0 else None,
            })
        saved_pf = save_portfolio(holdings, profile=pf.get("profile", "balanced"))
        updated_holdings = saved_pf.get("holdings", [])

    # 立即靜音刷新快取讓儀表板反映最新回覆狀態
    try:
        cached_data = run_tracking_cycle(send_notifications=False)
        last_fetch_time = now_taipei()
    except Exception as e:
        logger.warning(f"回覆訊號後刷新快取失敗: {e}")

    if action == "bought":
        msg = f"已記錄 {code} 加碼 {payload.shares:g} 股，鎖定 20 交易日冷卻保護（至 {sig_state.get('cooldown_until')}）"
        if updated_holdings is not None:
            msg += "，並已同步更新至「我的持股」"
    elif action in ("skipped", "not_bought"):
        msg = f"已記錄 {code} 尚未加碼，解除冷卻期並維持買點狀態"
    else:
        msg = f"已重設 {code} 的回覆狀態"

    return {
        "success": True,
        "message": msg,
        "code": code,
        "signal_state": sig_state,
        "holdings": updated_holdings,
    }

@app.get("/api/portfolio")
def get_portfolio_status(budget: float = 20000.0):
    """讀取已儲存持股並執行即時分析建議"""
    try:
        saved = load_portfolio()
        analysis = analyze_portfolio(
            saved.get("holdings", []),
            profile=saved.get("profile", "balanced"),
            budget=budget,
        )
        return {
            "success": True,
            "updated_at": saved.get("updated_at", ""),
            "data": analysis,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"讀取持股分析失敗: {e}")

@app.post("/api/portfolio")
def update_portfolio(payload: PortfolioPayload):
    """手動儲存最新持股（支援表格陣列或批次貼上文字）並回傳分析建議"""
    try:
        holdings = payload.holdings
        if payload.batch_text and payload.batch_text.strip():
            holdings = parse_batch_holdings_text(payload.batch_text)
        saved = save_portfolio(holdings, profile=payload.profile)
        analysis = analyze_portfolio(
            saved.get("holdings", []),
            profile=saved.get("profile", "balanced"),
            budget=payload.budget,
        )
        return {
            "success": True,
            "updated_at": saved.get("updated_at", ""),
            "message": f"已儲存 {len(saved.get('holdings', []))} 檔持股並完成健檢分析",
            "data": analysis,
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"儲存持股失敗: {e}")

@app.post("/api/portfolio/analyze")
def analyze_portfolio_ephemeral(payload: PortfolioPayload):
    """直接分析前端送來的最新持股（用於跨部署後自動與瀏覽器 localStorage 同步）"""
    try:
        holdings = payload.holdings
        if payload.batch_text and payload.batch_text.strip():
            holdings = parse_batch_holdings_text(payload.batch_text)
        analysis = analyze_portfolio(holdings, profile=payload.profile, budget=payload.budget)
        return {"success": True, "data": analysis}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"分析持股失敗: {e}")

if __name__ == "__main__":
    import uvicorn
    import os
    # 讀取雲端環境變數 PORT，若無則預設本地 8000 port
    port = int(os.environ.get("PORT", 8000))
    uvicorn.run("main:app", host="0.0.0.0", port=port, reload=True)
