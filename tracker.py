import os
import json
import math
import time
import threading
import requests
import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, date, timezone, timedelta
from urllib.parse import quote
from dotenv import load_dotenv

# 防止排程器與 HTTP 請求同時執行造成重複通知的鎖
_TRACKING_LOCK = threading.Lock()

# 台北時區 (UTC+8)
TZ_TAIPEI = timezone(timedelta(hours=8))

def now_taipei():
    """取得台北時間的 datetime"""
    return datetime.now(TZ_TAIPEI)

def today_taipei():
    """取得台北時間的 date"""
    return datetime.now(TZ_TAIPEI).date()

# 載入環境變數
load_dotenv()

STATE_FILE = os.path.join(os.path.dirname(__file__), "state.json")

def get_env_config():
    return {
        "DISCORD_WEBHOOK_URL": os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
        "DISCORD_WEBHOOK_MARKET": os.getenv("DISCORD_WEBHOOK_MARKET", "").strip(),
        "DISCORD_WEBHOOK_SIGNAL": os.getenv("DISCORD_WEBHOOK_SIGNAL", "").strip(),
        "DISCORD_WEBHOOK_DAILY": os.getenv("DISCORD_WEBHOOK_DAILY", "").strip(),
        "DISCORD_PROXY_URL": os.getenv("DISCORD_PROXY_URL", "").strip().rstrip("/"),
        "LINE_CHANNEL_ACCESS_TOKEN": os.getenv("LINE_CHANNEL_ACCESS_TOKEN", "").strip(),
        "LINE_USER_ID": os.getenv("LINE_USER_ID", "").strip(),
        "APP_BASE_URL": os.getenv("APP_BASE_URL", "https://newstock-kmju.onrender.com").strip().rstrip("/"),
        "DROP_MODE": os.getenv("DROP_MODE", "pct").strip().lower(),
        "DROP_PCT_THRESHOLD": float(os.getenv("DROP_PCT_THRESHOLD", 2.5)),
        "DROP_PCT_STEP": float(os.getenv("DROP_PCT_STEP", 1.0)),
        "DROP_THRESHOLD": float(os.getenv("DROP_THRESHOLD", 500)),
        "DROP_STEP": float(os.getenv("DROP_STEP", 100)),
        "USE_KD_STRATEGY": int(os.getenv("USE_KD_STRATEGY", 1)) == 1,
        "USE_BOLLINGER_STRATEGY": int(os.getenv("USE_BOLLINGER_STRATEGY", 1)) == 1,
        "KD_PERIOD": int(os.getenv("KD_PERIOD", 9)),
        "KD_LIMIT": float(os.getenv("KD_LIMIT", 20)),
        "BOLLINGER_PERIOD": int(os.getenv("BOLLINGER_PERIOD", 20)),
        "BOLLINGER_STD_DEV": float(os.getenv("BOLLINGER_STD_DEV", 2.0))
    }

def is_tw_stock_market_hours() -> bool:
    """判斷目前台北時間是否為台股交易時段（週一至週五 09:00 ~ 13:35，以及 14:00 盤後收盤確認）"""
    now = now_taipei()
    # 週六(5)、週日(6)休市
    if now.weekday() >= 5:
        return False
    t = (now.hour, now.minute)
    # 盤中交易：09:00 ~ 13:35
    if (9, 0) <= t <= (13, 35):
        return True
    # 盤後收盤確認：14:00 ~ 14:05
    if (14, 0) <= t <= (14, 5):
        return True
    return False

def is_night_quiet_hours() -> bool:
    """判斷目前是否為夜間免打擾時段（22:30 ~ 隔日 08:30），保障使用者睡眠品質"""
    now = now_taipei()
    t = (now.hour, now.minute)
    # 22:30 之後 或 08:30 之前
    if t >= (22, 30) or t < (8, 30):
        return True
    return False

def send_line_message(message: str, force: bool = False) -> bool:
    """透過 LINE Messaging API 發送 Push Message（含夜間免打擾保護）"""
    # 若在夜間免打擾時段且非強制（非手動發送），自動靜音
    if is_night_quiet_hours() and not force:
        print(f"[LINE QUIET] 目前為夜間免打擾時段 ({now_taipei().strftime('%H:%M')})，靜音略過發送: {message[:30]}...")
        return False

    config = get_env_config()
    token = config["LINE_CHANNEL_ACCESS_TOKEN"]
    user_id = config["LINE_USER_ID"]
    
    print(f"[LINE LOG] 發送訊息: {message}")
    
    if not token or not user_id:
        print("[LINE WARNING] 未設定 LINE_CHANNEL_ACCESS_TOKEN 或 LINE_USER_ID，僅在日誌中輸出。")
        return False
        
    url = "https://api.line.me/v2/bot/message/push"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {token}"
    }
    payload = {
        "to": user_id,
        "messages": [
            {
                "type": "text",
                "text": message
            }
        ]
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload, timeout=10)
        if response.status_code == 200:
            print("[LINE SUCCESS] LINE 訊息發送成功。")
            return True
        else:
            print(f"[LINE ERROR] 發送失敗，HTTP 狀態碼: {response.status_code}, 回傳內容: {response.text}")
            return False
    except Exception as e:
        print(f"[LINE ERROR] 連線 LINE API 時發生異常: {e}")
        return False

def _build_discord_embed(message: str) -> dict:
    """將單則文字通知轉換為 Discord Embed 物件"""
    lines = [line for line in message.strip().split("\n")]
    title = lines[0][:250] if lines else "台股與 ETF 追蹤通知"
    body = "\n".join(lines[1:]).strip() if len(lines) > 1 else message
    # 保護 Discord Embed description 上限 (4096 字元)
    if len(body) > 4000:
        body = body[:3997] + "..."

    # 依通知類型自動搭配顏色
    if any(k in title for k in ("暴跌", "重大警報", "累積下跌", "下跌警報")):
        color = 0xEF4444  # 紅色警示
    elif "進場訊號" in title:
        color = 0x22C55E  # 綠色買進訊號
    elif "每日精選" in title or "雙週報" in title:
        color = 0xF59E0B  # 金色日報
    else:
        color = 0x3B82F6  # 藍色一般資訊

    return {
        "title": title,
        "description": body or title,
        "color": color,
        "footer": {
            "text": f"台北時間 {now_taipei().strftime('%Y-%m-%d %H:%M:%S')}"
        }
    }

def _build_discord_payload(messages) -> dict:
    """將單則或多則通知包裝為 Discord Embed Payload（單次最多 10 張卡片）"""
    if isinstance(messages, str):
        messages = [messages]
    embeds = [_build_discord_embed(m) for m in messages[:10]]
    return {
        "username": "台股與 ETF 智慧監控",
        "embeds": embeds,
    }

def _chunk_discord_messages(messages: list[str], max_embeds: int = 8, max_chars: int = 5200) -> list[list[str]]:
    """依 Discord API 上限（每則最多 10 張 Embed 且總字元 <= 6000）安全分批"""
    batches = []
    cur_batch = []
    cur_chars = 0
    for msg in messages:
        msg_len = min(len(msg), 4000) + 120
        if cur_batch and (len(cur_batch) >= max_embeds or cur_chars + msg_len > max_chars):
            batches.append(cur_batch)
            cur_batch = []
            cur_chars = 0
        cur_batch.append(msg)
        cur_chars += msg_len
    if cur_batch:
        batches.append(cur_batch)
    return batches

DISCORD_CHANNEL_ENV_KEYS = {
    "market": "DISCORD_WEBHOOK_MARKET",
    "signal": "DISCORD_WEBHOOK_SIGNAL",
    "daily": "DISCORD_WEBHOOK_DAILY",
    "default": "DISCORD_WEBHOOK_URL",
}

def _resolve_discord_webhook(config: dict, channel_type: str = "default", webhook_url: str = "") -> str:
    """依通知類型解析目標 Discord Webhook URL，若分頻道未設定則退回預設 URL"""
    if webhook_url and webhook_url.strip():
        return webhook_url.strip()
    env_key = DISCORD_CHANNEL_ENV_KEYS.get(channel_type, "DISCORD_WEBHOOK_URL")
    return (config.get(env_key) or config.get("DISCORD_WEBHOOK_URL") or "").strip()

def _extract_retry_after(response) -> float:
    """從 Discord HTTP 429 回應標頭或 JSON 取出建議等待秒數"""
    header_val = response.headers.get("Retry-After") or response.headers.get("X-RateLimit-Reset-After")
    if header_val:
        try:
            return float(header_val)
        except ValueError:
            pass
    try:
        data = response.json()
        if isinstance(data, dict) and data.get("retry_after") is not None:
            return float(data["retry_after"])
    except Exception:
        pass
    return 0.0

def _is_valid_discord_webhook_url(url: str) -> bool:
    """檢查是否為合法的 Discord Webhook 或 Cloudflare Worker 轉發網址"""
    if not url:
        return False
    if url.startswith("https://discord.com/api/webhooks/") or url.startswith("https://discordapp.com/api/webhooks/"):
        return True
    return url.startswith("https://") and "/api/webhooks/" in url

def _rewrite_discord_url_with_proxy(target_url: str, proxy_url: str = "") -> str:
    """若有設定 DISCORD_PROXY_URL（如 Cloudflare Worker），將 discord.com 網域替換為專屬代理網域"""
    proxy = (proxy_url or "").strip().rstrip("/")
    if not proxy:
        return target_url
    if proxy.endswith("/api/webhooks"):
        proxy = proxy[: -len("/api/webhooks")].rstrip("/")
    for prefix in ("https://discord.com", "https://discordapp.com"):
        if target_url.startswith(prefix):
            return proxy + target_url[len(prefix):]
    return target_url

def send_discord_message(
    message,
    force: bool = False,
    webhook_url: str = "",
    channel_type: str = "default",
    proxy_url: str = "",
) -> tuple[bool, str]:
    """透過 Discord Webhook 發送彩色卡片通知（支援批次 Embed、Cloudflare Worker 轉發與 429 重試保護），回傳 (是否成功, 訊息)"""
    if is_night_quiet_hours() and not force:
        preview = message[0][:30] if isinstance(message, list) and message else str(message)[:30]
        print(f"[DISCORD QUIET] 目前為夜間免打擾時段 ({now_taipei().strftime('%H:%M')})，靜音略過發送: {preview}...")
        return False, "夜間免打擾時段已靜音略過"

    config = get_env_config()
    target_url = _resolve_discord_webhook(config, channel_type=channel_type, webhook_url=webhook_url)
    if not target_url:
        print(f"[DISCORD WARNING] 未設定 Discord Webhook URL (type={channel_type})，略過 Discord 發送。")
        return False, "尚未設定 Discord Webhook URL"

    if not _is_valid_discord_webhook_url(target_url):
        print("[DISCORD ERROR] Webhook URL 格式不正確。")
        return False, "Webhook URL 格式必須為 https://discord.com/api/webhooks/..."

    active_proxy = (proxy_url or config.get("DISCORD_PROXY_URL", "")).strip()
    send_url = _rewrite_discord_url_with_proxy(target_url, active_proxy)

    payload = _build_discord_payload(message)
    headers = {
        "User-Agent": "DiscordBot (https://newstock-kmju.onrender.com, 1.0)",
        "Content-Type": "application/json",
    }

    for attempt in range(2):
        try:
            response = requests.post(send_url, json=payload, headers=headers, timeout=10)
            if response.status_code in (200, 204):
                print(f"[DISCORD SUCCESS] Discord 訊息發送成功 (channel_type={channel_type}, embeds={len(payload['embeds'])})。")
                return True, "Discord 通知發送成功"

            if response.status_code == 429:
                retry_after = _extract_retry_after(response)
                # 短暫限流（<= 8 秒）自動等待重試一次；長封鎖（Render 共享 IP 被全域限流）立即回報明確說明
                if attempt == 0 and 0 < retry_after <= 8.0:
                    wait_s = min(retry_after + 0.3, 8.5)
                    print(f"[DISCORD RATE LIMIT] HTTP 429，等待 {wait_s:.1f}s 後自動重試...")
                    time.sleep(wait_s)
                    continue

                wait_hint = f"約 {int(round(retry_after))} 秒" if retry_after > 0 else "數分鐘至十幾分鐘"
                err = (
                    f"Render 免費機房的共享出口 IP 暫時遭到 Discord 全域限流（HTTP 429，請等待{wait_hint}後再試）。"
                    f"這是同機房其他機器人共用 IP 造成，非本程式發送過快。"
                )
                print(f"[DISCORD ERROR] {err} | raw={response.text}")
                return False, err

            err = f"HTTP {response.status_code}: {response.text}"
            print(f"[DISCORD ERROR] 發送失敗，{err}")
            return False, f"發送失敗（{err}）"
        except Exception as e:
            print(f"[DISCORD ERROR] 連線 Discord Webhook 時發生異常: {e}")
            return False, f"連線異常: {e}"

    return False, "發送失敗（超過重試次數）"

def send_notifications_batch(routed_notifications: list[tuple[str, str]], force: bool = False) -> bool:
    """依頻道分組並合併 Discord Embeds 批次發送，大幅降低請求次數並避開 429 限流"""
    if not routed_notifications:
        return False

    config = get_env_config()
    has_line = bool(config["LINE_CHANNEL_ACCESS_TOKEN"] and config["LINE_USER_ID"])
    any_success = False

    # 1. Discord 依目標 Webhook 分組合併發送（最多 8 張卡片／次）
    grouped_by_url: dict[str, tuple[str, list[str]]] = {}
    for msg, ch_type in routed_notifications:
        url = _resolve_discord_webhook(config, channel_type=ch_type)
        if url:
            if url not in grouped_by_url:
                grouped_by_url[url] = (ch_type, [])
            grouped_by_url[url][1].append(msg)

    for idx, (url, (ch_type, msgs)) in enumerate(grouped_by_url.items()):
        for batch in _chunk_discord_messages(msgs):
            ok, _ = send_discord_message(batch, force=force, webhook_url=url, channel_type=ch_type)
            if ok:
                any_success = True
            time.sleep(0.5)

    # 2. LINE 依序發送
    if has_line:
        for msg, _ in routed_notifications:
            if send_line_message(msg, force=force):
                any_success = True

    return any_success

def send_notification(message: str, force: bool = False, channel_type: str = "default") -> bool:
    """統一多管道推播入口：同時支援 Discord Webhook（分頻道路由）與 LINE Messaging API"""
    config = get_env_config()
    discord_url = _resolve_discord_webhook(config, channel_type=channel_type)
    has_discord = bool(discord_url)
    has_line = bool(config["LINE_CHANNEL_ACCESS_TOKEN"] and config["LINE_USER_ID"])

    if not has_discord and not has_line:
        print(f"[NOTIFY WARNING] 未設定任何通知管道（Discord / LINE），僅輸出日誌:\n{message}")
        return False

    any_success = False
    if has_discord:
        ok, _ = send_discord_message(message, force=force, channel_type=channel_type)
        if ok:
            any_success = True
    if has_line:
        if send_line_message(message, force=force):
            any_success = True

    return any_success

def load_state() -> dict:
    """載入警報狀態"""
    default_signal_state = {
        "last_trigger_date": "",
        "last_notified_date": "",
        "last_cooldown_notified_week": "",
        "last_trigger_tier": 0,
        "last_trigger_drop_pct": 0.0,
        "cooldown_until": "",
        "trigger_count_this_year": 0,
        "response_status": "",       # "" | "pending" | "bought" | "skipped"
        "confirmed_bought": False,
        "last_bought_date": "",
        "last_bought_shares": 0.0,
        "last_bought_price": None,
    }
    default_state = {
        "date": "",
        "yesterday_close": 0.0,
        "today_notified_drops": [],
        "wave_high": 0.0,
        "wave_notified_drops": [],
        "signals_notified": {
            code: dict(default_signal_state) for code in
            [
                "0050", "00646", "00692", "00850", "00662", "00830", "00878", "00713",
                "00916", "00858", "00933B", "00772B", "00719B",
            ]
        },
        "last_biweekly_date": ""
    }
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE, "r", encoding="utf-8") as f:
                state = json.load(f)
                # 補齊可能缺失的 key
                for k, v in default_state.items():
                    if k not in state:
                        state[k] = v
                for code in default_state["signals_notified"]:
                    if code not in state.get("signals_notified", {}):
                        state.setdefault("signals_notified", {})[code] = dict(default_signal_state)
                return state
        except Exception as e:
            print(f"[STATE ERROR] 讀取狀態檔失敗，使用預設值: {e}")
    return default_state

def save_state(state: dict):
    """儲存警報狀態"""
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[STATE ERROR] 寫入狀態檔失敗: {e}")

# 分組標籤
GROUP_LABELS = {
    "bond": "債券防禦組",
    "low_vol": "低波動組",
    "mid_vol": "中波動組",
    "high_vol": "高波動組",
}

# 依波動屬性差異化的進場門檻、超賣標準與加碼倍數規則
GROUP_RULES = {
    "bond": {
        "label": "債券防禦組",
        "kd_offset": 10.0,        # 以設定檔 KD_LIMIT(預設20) + 10 = 30
        "rsi_limit": 42.0,        # 債券週 RSI(14) 超賣門檻（較股票溫和）
        "daily_rsi_limit": 38.0,  # 債券日 RSI(14) 超賣門檻
        "bias_20w_limit": -1.5,   # 20 週均線負乖離超跌門檻 (%)
        "tiers": [
            (2.5, 1, 0.5, "債券溫和折價，可執行第 1 層分批加碼（0.5 倍）"),
            (5.0, 2, 1.0, "債券中度折價，可執行第 2 層加碼（1.0 倍）"),
            (8.0, 3, 1.5, "債券深度折價（殖利率相對甜區），建議執行第 3 層加碼（1.5 倍）"),
        ],
    },
    "low_vol": {
        "label": "低波動組",
        "kd_offset": 5.0,         # 以設定檔 KD_LIMIT(預設20) + 5 = 25
        "rsi_limit": 38.0,        # 週 RSI(14) 超賣門檻
        "daily_rsi_limit": 33.0,  # 日 RSI(14) 超賣門檻
        "bias_20w_limit": -4.0,   # 20 週均線負乖離超跌門檻 (%)
        "tiers": [
            (7.0,  1, 0.5, "建議執行第 1 層加碼（當月基本扣款 0.5 倍）"),
            (12.0, 2, 1.0, "建議執行第 2 層加碼（當月基本扣款 1.0 倍）"),
            (18.0, 3, 1.5, "建議執行第 3 層加碼（當月基本扣款 1.5 倍）"),
        ],
    },
    "mid_vol": {
        "label": "中波動組",
        "kd_offset": 0.0,         # 以設定檔 KD_LIMIT(預設20) = 20
        "rsi_limit": 35.0,
        "daily_rsi_limit": 30.0,
        "bias_20w_limit": -6.0,
        "tiers": [
            (10.0, 1, 0.5, "建議執行第 1 層加碼（當月基本扣款 0.5 倍）"),
            (15.0, 2, 1.0, "建議執行第 2 層加碼（當月基本扣款 1.0 倍）"),
            (22.0, 3, 1.5, "建議執行第 3 層加碼（當月基本扣款 1.5 倍）"),
        ],
    },
    "high_vol": {
        "label": "高波動組",
        "kd_offset": -5.0,        # 以設定檔 KD_LIMIT(預設20) - 5 = 15 (下限 12)
        "rsi_limit": 32.0,
        "daily_rsi_limit": 28.0,
        "bias_20w_limit": -9.0,
        "tiers": [
            (15.0, 1, 0.5, "建議執行第 1 層加碼（當月基本扣款 0.5 倍）"),
            (22.0, 2, 1.0, "建議執行第 2 層加碼（當月基本扣款 1.0 倍）"),
            (30.0, 3, 1.0, "建議執行第 3 層加碼（當月基本扣款 1.0 倍，高波動組單次上限控管）"),
        ],
    },
}

# 追蹤的 ETF 清單定義（含分組參數；涵蓋所有儀表板推薦標的）
ETF_LIST = {
    "00646":  {"name": "元大S&P500",       "yf": "00646.TW",   "exchange": "tse",
               "group": "low_vol",  "kd_limit": 25, "bb_std": 1.8},
    "0050":   {"name": "元大台灣50",       "yf": "0050.TW",    "exchange": "tse",
               "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0},
    "00692":  {"name": "富邦公司治理",     "yf": "00692.TW",   "exchange": "tse",
               "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0},
    "00850":  {"name": "元大臺灣ESG永續",  "yf": "00850.TW",   "exchange": "tse",
               "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0},
    "00878":  {"name": "國泰永續高股息",   "yf": "00878.TW",   "exchange": "tse",
               "group": "low_vol",  "kd_limit": 25, "bb_std": 1.8},
    "00713":  {"name": "元大台灣高息低波", "yf": "00713.TW",   "exchange": "tse",
               "group": "low_vol",  "kd_limit": 25, "bb_std": 1.8},
    "00662":  {"name": "富邦NASDAQ",       "yf": "00662.TW",   "exchange": "tse",
               "group": "high_vol", "kd_limit": 15, "bb_std": 2.3},
    "00830":  {"name": "國泰費城半導體",   "yf": "00830.TW",   "exchange": "tse",
               "group": "high_vol", "kd_limit": 15, "bb_std": 2.3},
    "00916":  {"name": "國泰全球品牌50",   "yf": "00916.TW",   "exchange": "tse",
               "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0},
    "00858":  {"name": "永豐美國500大",    "yf": "00858.TWO",  "exchange": "otc",
               "group": "low_vol",  "kd_limit": 25, "bb_std": 1.8},
    "00933B": {"name": "國泰10Y+金融債",   "yf": "00933B.TWO", "exchange": "otc",
               "group": "bond",     "kd_limit": 30, "bb_std": 1.5},
    "00772B": {"name": "中信高評級公司債", "yf": "00772B.TWO", "exchange": "otc",
               "group": "bond",     "kd_limit": 30, "bb_std": 1.5},
    "00719B": {"name": "元大美債1-3年",    "yf": "00719B.TWO", "exchange": "otc",
               "group": "bond",     "kd_limit": 30, "bb_std": 1.5},
}

# 長線定期觀察與推薦候選池（尚未列入主儀表板卡片之衛星／延伸標的）
WATCHLIST_ETF = {
    "00757":  {"name": "統一FANG+",       "yf": "00757.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "美股十大科技巨頭"},
    "00924":  {"name": "復華S&P500成長",  "yf": "00924.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "美股成長龍頭"},
    "00645":  {"name": "富邦日本",        "yf": "00645.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "日本東證核心"},
    "0051":   {"name": "元大中型100",     "yf": "0051.TW",    "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股中型成長爆發"},
    "00762":  {"name": "元大全球AI",      "yf": "00762.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "全球AI軟硬體龍頭"},
    "00926":  {"name": "凱基全球菁英55",  "yf": "00926.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "全球跨產業精選"},
}

# 進場評分 80+ 自動雷達額外掃描池（台灣高流動性主流市值／高股息／科技／債券／海外 ETF）
RADAR_EXTRA_ETF = {
    "006208": {"name": "富邦台50",         "yf": "006208.TW",  "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股核心市值"},
    "00922":  {"name": "國泰台灣領袖50",   "yf": "00922.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股低碳市值"},
    "00923":  {"name": "群益台ESG低碳50",  "yf": "00923.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股ESG市值"},
    "0056":   {"name": "元大高股息",       "yf": "0056.TW",    "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股高股息"},
    "00919":  {"name": "群益台灣精選高息", "yf": "00919.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股高股息"},
    "00915":  {"name": "凱基優選高股息30", "yf": "00915.TW",   "group": "low_vol",  "kd_limit": 25, "bb_std": 1.8, "theme": "台股低波高息"},
    "00918":  {"name": "大華優利高填息30", "yf": "00918.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股高填息"},
    "00929":  {"name": "復華台灣科技優息", "yf": "00929.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "台股科技月配"},
    "00881":  {"name": "國泰台灣5G+",      "yf": "00881.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "台股科技通訊"},
    "00891":  {"name": "中信關鍵半導體",   "yf": "00891.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "台股半導體"},
    "00935":  {"name": "野村臺灣新科技50", "yf": "00935.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "台股創新科技"},
    "00733":  {"name": "富邦臺灣中小",     "yf": "00733.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "台股中小型動能"},
    "00660":  {"name": "元大歐洲50",       "yf": "00660.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "歐洲大型藍籌"},
    "00661":  {"name": "元大日經225",      "yf": "00661.TW",   "group": "mid_vol",  "kd_limit": 20, "bb_std": 2.0, "theme": "日本日經核心"},
    "00909":  {"name": "國泰數位支付服務", "yf": "00909.TW",   "group": "high_vol", "kd_limit": 15, "bb_std": 2.3, "theme": "全球數位支付與區塊鏈", "thematic": True},
    "00679B": {"name": "元大美債20年",     "yf": "00679B.TWO", "group": "bond",     "kd_limit": 30, "bb_std": 1.5, "theme": "長天期美公債"},
    "00687B": {"name": "國泰20年美債",     "yf": "00687B.TWO", "group": "bond",     "kd_limit": 30, "bb_std": 1.5, "theme": "長天期美公債"},
    "00751B": {"name": "元大AAA至A公司債", "yf": "00751B.TWO", "group": "bond",     "kd_limit": 30, "bb_std": 1.5, "theme": "高評級長債"},
    "00937B": {"name": "群益ESG投等債20+", "yf": "00937B.TWO", "group": "bond",     "kd_limit": 30, "bb_std": 1.5, "theme": "ESG投等長債"},
    "00720B": {"name": "元大投資級公司債", "yf": "00720B.TWO", "group": "bond",     "kd_limit": 30, "bb_std": 1.5, "theme": "投資級長債"},
}

# 冷卻期天數（交易日）
COOLDOWN_TRADING_DAYS = 20

def get_twse_realtime() -> dict:
    """從證交所 API 獲取即時大盤與所有追蹤 ETF 的盤中數據（含標頭與重試保護）"""
    # 動態建立查詢字串
    etf_query = "|".join([f"{info['exchange']}_{code}.tw" for code, info in ETF_LIST.items()])
    url = f"https://mis.twse.com.tw/stock/api/getStockInfo.jsp?ex_ch=tse_t00.tw|{etf_query}"
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
        "Referer": "https://mis.twse.com.tw/stock/index.jsp",
    }
    for attempt in range(2):
        try:
            response = requests.get(url, headers=headers, timeout=10)
            if response.status_code == 200:
                data = response.json()
                if "msgArray" in data and len(data["msgArray"]) > 0:
                    result = {}
                    for item in data["msgArray"]:
                        code = item.get("c")
                        price_str = item.get("z", "")
                        price = 0.0
                        if price_str and price_str != "-":
                            try:
                                price = float(price_str.replace(",", ""))
                            except ValueError:
                                pass
                        if price <= 0:
                            a_str = item.get("a", "").split("_")[0]
                            b_str = item.get("b", "").split("_")[0]
                            a_val, b_val = 0.0, 0.0
                            try:
                                a_val = float(a_str.replace(",", "")) if a_str and a_str != "-" else 0.0
                            except ValueError:
                                pass
                            try:
                                b_val = float(b_str.replace(",", "")) if b_str and b_str != "-" else 0.0
                            except ValueError:
                                pass
                            if a_val > 0 and b_val > 0:
                                price = (a_val + b_val) / 2.0
                            elif a_val > 0:
                                price = a_val
                            elif b_val > 0:
                                price = b_val
                        if price <= 0:
                            try:
                                price = float(item.get("y", "0").replace(",", ""))
                            except ValueError:
                                price = 0.0
                        try:
                            yesterday_close = float(item.get("y", "0").replace(",", ""))
                        except ValueError:
                            yesterday_close = 0.0
                        name = item.get("n", "")
                        trade_date_str = (item.get("d") or "").strip()
                        trade_date = None
                        if len(trade_date_str) == 8 and trade_date_str.isdigit():
                            try:
                                trade_date = date(
                                    int(trade_date_str[:4]),
                                    int(trade_date_str[4:6]),
                                    int(trade_date_str[6:8]),
                                )
                            except ValueError:
                                trade_date = None
                        result[code] = {
                            "price": price,
                            "yesterday_close": yesterday_close,
                            "name": name,
                            "time": item.get("tlong", ""),
                            "trade_date": trade_date,
                        }
                    if result:
                        return result
        except Exception as e:
            print(f"[TWSE API ERROR] 第 {attempt + 1} 次讀取證交所即時 API 異常: {e}")
        if attempt == 0:
            time.sleep(0.8)
    return {}

def _extract_yahoo_raw_float(val) -> float:
    """從 Yahoo StockServices 欄位安全解析浮點數（支援 dict['raw']/sort 或純數值/字串）"""
    if isinstance(val, dict):
        val = val.get("raw", val.get("sort"))
    if val is None or val == "":
        return 0.0
    try:
        return float(str(val).replace(",", ""))
    except (TypeError, ValueError):
        return 0.0

def _parse_yahoo_market_date(raw_time) -> date | None:
    """將 Yahoo regularMarketTime（ISO UTC 字串或 Unix 秒數）轉為台北日期"""
    if raw_time is None or raw_time == "":
        return None
    try:
        if isinstance(raw_time, (int, float)):
            return datetime.fromtimestamp(float(raw_time), tz=timezone.utc).astimezone(TZ_TAIPEI).date()
        text = str(raw_time).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).astimezone(TZ_TAIPEI).date()
    except Exception:
        return None

def get_yahoo_tw_realtime(symbols: list[str] | None = None) -> dict:
    """透過 Yahoo 奇摩股市即時 API 批次取得台股大盤與 ETF 即時報價（作為 Render 雲端 IP 連不上 TWSE 時的可靠主力來源）"""
    if not symbols:
        symbols = ["^TWII"] + [info["yf"] for info in ETF_LIST.values()]
    clean_syms = [s.strip() for s in symbols if s and s.strip()]
    if not clean_syms:
        return {}

    encoded_syms = quote(",".join(clean_syms), safe=",.")
    url = f"https://tw.stock.yahoo.com/_td-stock/api/resource/StockServices.stockList;symbols={encoded_syms}"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://tw.stock.yahoo.com/",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=10)
        if resp.status_code != 200:
            print(f"[YAHOO TW ERROR] HTTP {resp.status_code}")
            return {}
        items = resp.json()
        if not isinstance(items, list):
            return {}
        result = {}
        for item in items:
            sym = (item.get("symbol") or "").strip().upper()
            if not sym:
                continue
            price = _extract_yahoo_raw_float(item.get("price"))
            yesterday_close = _extract_yahoo_raw_float(item.get("regularMarketPreviousClose"))
            if price <= 0:
                price = yesterday_close
            if price <= 0:
                continue
            if sym == "^TWII":
                code = "t00"
            elif sym.endswith(".TWO"):
                code = sym[:-4]
            elif sym.endswith(".TW"):
                code = sym[:-3]
            else:
                code = sym
            raw_time = item.get("regularMarketTime", "")
            result[code] = {
                "price": price,
                "yesterday_close": yesterday_close,
                "name": item.get("symbolName", "") or code,
                "time": str(raw_time),
                "trade_date": _parse_yahoo_market_date(raw_time),
            }
        return result
    except Exception as e:
        print(f"[YAHOO TW ERROR] 讀取 Yahoo 奇摩股市即時 API 異常: {e}")
        return {}

def get_yahoo_chart_quote(symbol: str = "^TWII") -> dict | None:
    """透過 Yahoo Finance chart/v8 (range=1d) 取得單一標的即時價與正確昨收價（chartPreviousClose），避免歷史日線缺 Close=None 抓錯前前日收盤"""
    encoded = quote(symbol, safe="")
    headers = {
        "User-Agent": "Mozilla/5.0",
    }
    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{encoded}?range=1d&interval=1d"
        try:
            resp = requests.get(url, headers=headers, timeout=8)
            if resp.status_code != 200:
                print(f"[YAHOO CHART ERROR] {host} {symbol} HTTP {resp.status_code}")
                continue
            results = resp.json().get("chart", {}).get("result") or []
            if not results:
                continue
            meta = results[0].get("meta") or {}
            price = _extract_yahoo_raw_float(meta.get("regularMarketPrice"))
            prev_close = _extract_yahoo_raw_float(
                meta.get("previousClose") or meta.get("chartPreviousClose")
            )
            if price <= 0 or prev_close <= 0:
                continue
            raw_time = meta.get("regularMarketTime")
            return {
                "price": price,
                "yesterday_close": prev_close,
                "name": meta.get("shortName") or meta.get("symbol") or symbol,
                "time": str(raw_time or ""),
                "trade_date": _parse_yahoo_market_date(raw_time),
            }
        except Exception as e:
            print(f"[YAHOO CHART ERROR] {host} 讀取 {symbol} 失敗: {e}")
    return None

def get_merged_realtime(include_watchlist: bool = False) -> dict:
    """整合證交所、Yahoo 奇摩股市與 Yahoo chart/v8 即時報價：確保雲端 IP 也能取得正確的今日大盤價格與昨收價"""
    today = today_taipei()
    merged = get_twse_realtime() or {}

    def _is_valid_today(entry: dict | None) -> bool:
        return bool(entry and entry.get("price", 0) > 0 and entry.get("yesterday_close", 0) > 0 and entry.get("trade_date") == today)

    need_codes = ["t00"] + list(ETF_LIST.keys())
    if include_watchlist:
        need_codes.extend(list(WATCHLIST_ETF.keys()))

    missing_or_stale = [c for c in need_codes if not _is_valid_today(merged.get(c))]
    if missing_or_stale:
        sym_map = {"t00": "^TWII"}
        for c, meta in ETF_LIST.items():
            sym_map[c] = meta["yf"]
        if include_watchlist:
            for c, meta in WATCHLIST_ETF.items():
                sym_map[c] = meta["yf"]
        yahoo_syms = [sym_map[c] for c in missing_or_stale if c in sym_map]
        yh_data = get_yahoo_tw_realtime(yahoo_syms)
        for code, entry in yh_data.items():
            existing = merged.get(code)
            if not existing or existing.get("price", 0) <= 0:
                merged[code] = entry
            elif _is_valid_today(entry) and not _is_valid_today(existing):
                merged[code] = entry
        if yh_data:
            t00_src = yh_data.get("t00")
            if t00_src:
                print(
                    f"[REALTIME MERGE] 已透過 Yahoo 奇摩即時 API 補齊 {len(yh_data)} 檔"
                    f"（大盤={t00_src['price']:.2f}，昨收={t00_src['yesterday_close']:.2f}，日期={t00_src['trade_date']}）"
                )

    # 最後防線：若大盤 t00 仍缺漏或非今日資料，改打 Yahoo Finance chart/v8 (range=1d) 取得精準昨收 chartPreviousClose
    if not _is_valid_today(merged.get("t00")):
        chart_t00 = get_yahoo_chart_quote("^TWII")
        if chart_t00:
            merged["t00"] = chart_t00
            print(
                f"[REALTIME MERGE] 已透過 Yahoo chart/v8 (range=1d) 補齊大盤"
                f"（現價={chart_t00['price']:.2f}，昨收={chart_t00['yesterday_close']:.2f}，日期={chart_t00['trade_date']}）"
            )
    return merged

def calculate_kd(df: pd.DataFrame, period: int = 9) -> pd.DataFrame:
    """計算 KD (9, 3, 3) 指標"""
    df = df.copy()
    if len(df) < period:
        df['K'] = 50.0
        df['D'] = 50.0
        return df
        
    # 9天內最高與最低價
    df['Low_Min'] = df['Low'].rolling(window=period).min()
    df['High_Max'] = df['High'].rolling(window=period).max()
    
    # RSV = (今日收盤 - 9天最低) / (9天最高 - 9天最低) * 100
    df['RSV'] = (df['Close'] - df['Low_Min']) / (df['High_Max'] - df['Low_Min']) * 100
    df['RSV'] = df['RSV'].fillna(50.0) # 處理最高等於最低的情況
    
    k_vals = []
    d_vals = []
    current_k = 50.0
    current_d = 50.0
    
    for rsv in df['RSV']:
        current_k = (2/3) * current_k + (1/3) * rsv
        current_d = (2/3) * current_d + (1/3) * current_k
        k_vals.append(current_k)
        d_vals.append(current_d)
        
    df['K'] = k_vals
    df['D'] = d_vals
    return df

def calculate_bollinger_bands(df: pd.DataFrame, period: int = 20, std_dev: float = 2.0) -> pd.DataFrame:
    """計算布林通道"""
    df = df.copy()
    if len(df) < period:
        df['MA'] = df['Close']
        df['Upper'] = df['Close']
        df['Lower'] = df['Close']
        return df
        
    df['MA'] = df['Close'].rolling(window=period).mean()
    df['Std'] = df['Close'].rolling(window=period).std()
    df['Upper'] = df['MA'] + std_dev * df['Std']
    df['Lower'] = df['MA'] - std_dev * df['Std']
    return df

def calculate_rsi(df: pd.DataFrame, period: int = 14) -> pd.DataFrame:
    """計算 Wilder RSI(14) 相對強弱指標"""
    df = df.copy()
    if len(df) < period + 1:
        df['RSI'] = 50.0
        return df

    delta = df['Close'].astype(float).diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)

    avg_gain = gain.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, min_periods=period, adjust=False).mean()

    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # 若 avg_loss 為 0（全漲），RSI=100；若兩者皆 0（持平），RSI=50
    rsi = rsi.where(avg_loss > 0, np.where(avg_gain > 0, 100.0, 50.0))
    df['RSI'] = rsi.fillna(50.0)
    return df

def _clean_ohlc_df(df: pd.DataFrame) -> pd.DataFrame:
    """清理 Yahoo Finance 異常空值列（例如當日 Close=None/NaN 導致指標與 JSON 500 崩潰）"""
    if df is None or df.empty or 'Close' not in df.columns:
        return df

    df = df.copy()
    df['Close'] = pd.to_numeric(df['Close'], errors='coerce')
    df = df[df['Close'].notna() & (df['Close'] > 0)].copy()
    if df.empty:
        return df

    for col in ('Open', 'High', 'Low'):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors='coerce').fillna(df['Close'])
    if 'Volume' in df.columns:
        df['Volume'] = pd.to_numeric(df['Volume'], errors='coerce').fillna(0.0)
    return df

def sanitize_json_data(obj):
    """遞迴清理 NaN / Inf / numpy 型別，避免 FastAPI 回傳 JSON 時發生 500 錯誤"""
    if isinstance(obj, dict):
        return {k: sanitize_json_data(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [sanitize_json_data(v) for v in obj]
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        val = float(obj)
        return val if math.isfinite(val) else None
    return obj

def _append_or_update_realtime_bar(
    df_daily: pd.DataFrame,
    realtime_price: float,
    trade_date: date = None,
) -> pd.DataFrame:
    """將證交所即時／當日收盤價融合進對應交易日 K 棒，使日/週線指標即時反映"""
    if df_daily is None or df_daily.empty or not realtime_price or realtime_price <= 0:
        return df_daily

    df = df_daily.copy()
    last_idx = df.index[-1]
    last_date = last_idx.date() if hasattr(last_idx, "date") else today_taipei()
    today_dt = today_taipei()
    now_dt = now_taipei()
    target_date = trade_date or today_dt
    rt = float(realtime_price)

    if last_date == target_date:
        df.iloc[-1, df.columns.get_loc('Close')] = rt
        if 'High' in df.columns:
            old_h = df.iloc[-1]['High']
            df.iloc[-1, df.columns.get_loc('High')] = max(float(old_h), rt) if pd.notna(old_h) else rt
        if 'Low' in df.columns:
            old_l = df.iloc[-1]['Low']
            df.iloc[-1, df.columns.get_loc('Low')] = min(float(old_l), rt) if pd.notna(old_l) else rt
    elif target_date > last_date and (
        trade_date is not None or (now_dt.weekday() < 5 and (now_dt.hour, now_dt.minute) >= (9, 0))
    ):
        new_row = df.iloc[[-1]].copy()
        new_idx = pd.Timestamp(datetime.combine(target_date, datetime.min.time()).replace(hour=13, minute=30))
        if getattr(df.index, "tz", None) is not None:
            new_idx = new_idx.tz_localize(df.index.tz)
        new_row.index = pd.DatetimeIndex([new_idx])
        for col in ('Open', 'High', 'Low', 'Close'):
            if col in new_row.columns:
                new_row[col] = rt
        if 'Volume' in new_row.columns:
            new_row['Volume'] = 0.0
        df = pd.concat([df, new_row])
    return df

def _adjust_unadjusted_splits(df: pd.DataFrame, symbol: str = "") -> pd.DataFrame:
    """偵測並修正 Yahoo Finance 未完整還原的股票分割（例如 ETF 1拆5），避免產生假暴跌與錯誤指標"""
    if df is None or df.empty or len(df) < 3 or 'Close' not in df.columns:
        return df

    df = df.copy()
    closes = df['Close'].astype(float).values
    price_cols = [c for c in ('Open', 'High', 'Low', 'Close') if c in df.columns]

    # 由舊到新掃描單日價格大幅斷層
    for i in range(1, len(closes)):
        prev_c = closes[i - 1]
        curr_c = closes[i]
        if prev_c <= 0 or curr_c <= 0:
            continue

        # 正向股票分割 (例如 1拆4、1拆5)：前一日收盤 >= 當日收盤 1.8 倍
        if prev_c / curr_c >= 1.8:
            later_median = float(np.median(closes[i:]))
            if later_median < prev_c / 1.5:
                raw_ratio = prev_c / curr_c
                rounded = round(raw_ratio)
                ratio = float(rounded) if rounded >= 2 and abs(raw_ratio - rounded) / rounded < 0.18 else raw_ratio
                df.iloc[:i, [df.columns.get_loc(c) for c in price_cols]] /= ratio
                closes = df['Close'].astype(float).values
                print(f"[SPLIT ADJUST] {symbol} 偵測到未還原分割 (ratio={ratio:.2f} at idx={i})，已自動調整歷史價格。")
        # 反向合併 (併股)：當日收盤 >= 前一日收盤 1.8 倍
        elif curr_c / prev_c >= 1.8:
            later_median = float(np.median(closes[i:]))
            if later_median > prev_c * 1.5:
                raw_ratio = curr_c / prev_c
                rounded = round(raw_ratio)
                ratio = float(rounded) if rounded >= 2 and abs(raw_ratio - rounded) / rounded < 0.18 else raw_ratio
                df.iloc[:i, [df.columns.get_loc(c) for c in price_cols]] *= ratio
                closes = df['Close'].astype(float).values
                print(f"[SPLIT ADJUST] {symbol} 偵測到未還原反分割 (ratio={ratio:.2f} at idx={i})，已自動調整歷史價格。")

    return df

def get_historical_and_indicators(
    symbol: str,
    config: dict,
    df_daily: pd.DataFrame = None,
    realtime_price: float = 0.0,
    trade_date: date = None,
) -> dict:
    """獲取歷史日 K 線並計算最新的技術指標（含 KD、布林、RSI14、季線與年線）"""
    if df_daily is None:
        ticker = yf.Ticker(symbol)
        df = _clean_ohlc_df(ticker.history(period="1y"))
        if df is None or df.empty:
            print(f"[YFINANCE ERROR] 無法取得 {symbol} 的歷史數據")
            return {}
        df = _adjust_unadjusted_splits(df, symbol=symbol)
    else:
        df = _clean_ohlc_df(df_daily)
        if df is None or df.empty:
            return {}

    if realtime_price and realtime_price > 0:
        df = _append_or_update_realtime_bar(df, realtime_price, trade_date=trade_date)

    # 計算日線 KD、布林與 RSI(14)
    df = calculate_kd(df, period=config["KD_PERIOD"])
    df = calculate_bollinger_bands(df, period=config["BOLLINGER_PERIOD"], std_dev=config["BOLLINGER_STD_DEV"])
    df = calculate_rsi(df, period=14)
    df['MA5'] = df['Close'].rolling(window=5).mean() if len(df) >= 5 else df['Close']
    df['MA60'] = df['Close'].rolling(window=60).mean() if len(df) >= 60 else np.nan
    df['MA200'] = df['Close'].rolling(window=200).mean() if len(df) >= 200 else np.nan

    # 計算近 3 個有效成交量日相對 20 日均量的最大量比（過濾合成 0 量列）
    vol_ratio_3d = 1.0
    if 'Volume' in df.columns:
        valid_vols = pd.to_numeric(df['Volume'], errors='coerce')
        valid_vols = valid_vols[valid_vols > 0]
        if len(valid_vols) >= 20:
            vol_ma20 = valid_vols.rolling(window=20).mean()
            recent_ratios = (valid_vols.tail(3) / vol_ma20.tail(3)).replace([np.inf, -np.inf], np.nan).dropna()
            if not recent_ratios.empty:
                vol_ratio_3d = float(recent_ratios.max())

    latest = df.iloc[-1]
    prev = df.iloc[-2] if len(df) > 1 else latest

    price_val = float(latest["Close"])
    prev_price_val = float(prev["Close"])
    ma_val = float(latest["MA"]) if pd.notna(latest["MA"]) else price_val
    ma5_val = float(latest["MA5"]) if pd.notna(latest["MA5"]) else price_val
    upper_val = float(latest["Upper"]) if pd.notna(latest["Upper"]) else price_val
    lower_val = float(latest["Lower"]) if pd.notna(latest["Lower"]) else price_val
    ma60_val = float(latest["MA60"]) if pd.notna(latest["MA60"]) else None
    ma200_val = float(latest["MA200"]) if pd.notna(latest["MA200"]) else None

    return {
        "df": df,
        "price": price_val,
        "prev_price": prev_price_val,
        "K": float(latest["K"]) if pd.notna(latest["K"]) else 50.0,
        "D": float(latest["D"]) if pd.notna(latest["D"]) else 50.0,
        "prev_K": float(prev["K"]) if pd.notna(prev["K"]) else 50.0,
        "prev_D": float(prev["D"]) if pd.notna(prev["D"]) else 50.0,
        "RSI": float(latest["RSI"]) if pd.notna(latest["RSI"]) else 50.0,
        "MA5": ma5_val,
        "above_ma5": price_val >= ma5_val,
        "MA": ma_val,
        "MA60": ma60_val,
        "MA200": ma200_val,
        "Upper": upper_val,
        "Lower": lower_val,
        "vol_ratio_3d": vol_ratio_3d,
    }

def get_weekly_indicators(
    symbol: str,
    etf_meta: dict,
    config: dict = None,
    realtime_price: float = 0.0,
    trade_date: date = None,
) -> dict:
    """獲取週線指標（KD、布林、RSI14、52 週高點與 20 週均線乖離率）用於進場訊號判斷"""
    ticker = yf.Ticker(symbol)
    # 拉取 18 個月日線，確保有足夠資料算 52 週高點、200 日年線與 20 週布林
    df_daily = _clean_ohlc_df(ticker.history(period="18mo"))

    if df_daily is None or df_daily.empty or len(df_daily) < 20:
        print(f"[WEEKLY ERROR] 無法取得 {symbol} 足夠的歷史數據")
        return {}

    df_daily = _adjust_unadjusted_splits(df_daily, symbol=symbol)
    if realtime_price and realtime_price > 0:
        df_daily = _append_or_update_realtime_bar(df_daily, realtime_price, trade_date=trade_date)

    # 計算 52 週（約 252 個交易日）最高價
    high_52w = float(df_daily['High'].tail(252).max()) if len(df_daily) >= 252 else float(df_daily['High'].max())
    current_price = float(df_daily.iloc[-1]['Close'])
    drop_from_high = ((high_52w - current_price) / high_52w) * 100 if high_52w > 0 else 0.0

    # 日線轉週線
    df_weekly = df_daily.resample('W').agg({
        'Open': 'first',
        'High': 'max',
        'Low': 'min',
        'Close': 'last',
        'Volume': 'sum'
    }).dropna(subset=['Close'])

    if len(df_weekly) < 10:
        print(f"[WEEKLY ERROR] {symbol} 週線資料不足")
        return {}

    # 用分組參數計算週線 KD、布林與 RSI(14)
    group = etf_meta.get("group", "mid_vol")
    rule = GROUP_RULES.get(group, GROUP_RULES["mid_vol"])
    base_kd = float((config or {}).get("KD_LIMIT", 20.0))
    kd_limit = max(12.0, min(45.0, base_kd + rule["kd_offset"]))
    bb_std = etf_meta.get("bb_std", 2.0)

    df_weekly = calculate_kd(df_weekly, period=9)  # 9 週 KD
    df_weekly = calculate_bollinger_bands(df_weekly, period=20, std_dev=bb_std)  # 20 週布林
    df_weekly = calculate_rsi(df_weekly, period=14)  # 14 週 RSI

    latest = df_weekly.iloc[-1]
    prev = df_weekly.iloc[-2] if len(df_weekly) > 1 else latest
    weekly_ma = float(latest["MA"]) if pd.notna(latest["MA"]) else current_price
    weekly_upper = float(latest["Upper"]) if pd.notna(latest["Upper"]) else current_price
    weekly_lower = float(latest["Lower"]) if pd.notna(latest["Lower"]) else current_price
    bb_width = weekly_upper - weekly_lower
    weekly_pct_b = ((current_price - weekly_lower) / bb_width) if bb_width > 0 else 0.5
    bias_20w = ((current_price - weekly_ma) / weekly_ma) * 100 if weekly_ma > 0 else 0.0

    return {
        "df_daily": df_daily,
        "df_weekly": df_weekly,
        "price": current_price,
        "weekly_K": float(latest["K"]) if pd.notna(latest["K"]) else 50.0,
        "weekly_D": float(latest["D"]) if pd.notna(latest["D"]) else 50.0,
        "prev_weekly_K": float(prev["K"]) if pd.notna(prev["K"]) else 50.0,
        "prev_weekly_D": float(prev["D"]) if pd.notna(prev["D"]) else 50.0,
        "weekly_RSI": float(latest["RSI"]) if pd.notna(latest["RSI"]) else 50.0,
        "weekly_MA": weekly_ma,
        "weekly_Upper": weekly_upper,
        "weekly_Lower": weekly_lower,
        "weekly_pct_b": weekly_pct_b,
        "bias_20w": bias_20w,
        "high_52w": high_52w,
        "drop_from_high_pct": drop_from_high,
        "kd_limit": kd_limit,
        "bb_std": bb_std,
    }

def check_market_drop(
    current_index: float,
    yesterday_close: float,
    state: dict,
    config: dict,
    is_fresh: bool = True,
) -> dict:
    """檢查大盤下跌警報邏輯（含當日漲跌與距波段高點累積變化；統一 + 漲 / - 跌符號）"""
    today_str = today_taipei().isoformat()
    messages = []

    # 計算展示用漲跌（統一：正值=上漲，負值=下跌）
    y_close_preview = yesterday_close if (yesterday_close and yesterday_close > 0) else state.get("yesterday_close", 0.0)
    today_change = current_index - y_close_preview if y_close_preview > 0 else 0.0
    today_change_pct = (today_change / y_close_preview * 100) if y_close_preview > 0 else 0.0
    today_drop = -today_change
    wave_high_preview = state.get("wave_high", 0.0) or current_index
    wave_diff = current_index - wave_high_preview
    wave_diff_pct = (wave_diff / wave_high_preview * 100) if wave_high_preview > 0 else 0.0
    cumulative_drop = -wave_diff

    # 關鍵防護 0：若資料非今日最新交易日（例如證交所 API 暫時異常而退回前兩天 Yahoo 舊資料），嚴禁更新狀態或發送警報
    if not is_fresh:
        print(f"[MARKET GUARD] 大盤報價非今日最新資料，略過警報判定與狀態覆寫（不觸發通知）。")
        return {
            "messages": [],
            "today_drop": today_drop,
            "cumulative_drop": cumulative_drop,
            "today_change": today_change,
            "today_change_pct": today_change_pct,
            "wave_diff": wave_diff,
            "wave_diff_pct": wave_diff_pct,
        }

    # 關鍵防護 1：若非台股交易時間（休市、夜間、清晨、週末），嚴格禁止觸發任何大盤跌幅警報
    if not is_tw_stock_market_hours():
        return {
            "messages": [],
            "today_drop": today_drop,
            "cumulative_drop": cumulative_drop,
            "today_change": today_change,
            "today_change_pct": today_change_pct,
            "wave_diff": wave_diff,
            "wave_diff_pct": wave_diff_pct,
        }

    # 關鍵防護 2：跨日檢查與狀態重設只在台股交易日開盤時生效，防止半夜拿前一日殘留數據誤判
    if state["date"] != today_str:
        state["date"] = today_str
        state["yesterday_close"] = yesterday_close
        state["today_notified_drops"] = []
        if state["wave_high"] <= 0:
            state["wave_high"] = yesterday_close
        for key in state.get("signals_notified", {}):
            if not isinstance(state["signals_notified"][key], dict):
                state["signals_notified"][key] = {
                    "last_trigger_date": "",
                    "last_notified_date": "",
                    "last_cooldown_notified_week": "",
                    "last_trigger_tier": 0,
                    "last_trigger_drop_pct": 0.0,
                    "cooldown_until": "",
                    "trigger_count_this_year": 0
                }
        print(f"[STATE RESET] 台股開盤跨日重設 {today_str}。昨收價設為 {yesterday_close}，波段最高點為 {state['wave_high']}")

    # 2. 每次執行時，都用即時 API 回傳的 yesterday_close 校正 state，並在修正幅度過大時自動清理誤觸發紀錄
    old_y_close = state.get("yesterday_close", 0.0)
    if yesterday_close > 0 and abs(old_y_close - yesterday_close) > 1.0:
        print(f"[STATE FIX] 校正 yesterday_close: {old_y_close:.2f} -> {yesterday_close:.2f}")
        state["yesterday_close"] = yesterday_close
        # 若先前誤抓前前日收盤（差 > 100 點），且以正確昨收重算並未跌破門檻，自動復原誤標記的今日通知關卡
        if old_y_close > 0 and abs(old_y_close - yesterday_close) > 100.0:
            recalc_drop = yesterday_close - current_index
            recalc_drop_pct = (recalc_drop / yesterday_close * 100) if yesterday_close > 0 else 0.0
            mode_check = config.get("DROP_MODE", "pct")
            below_limit = (
                recalc_drop_pct < config.get("DROP_PCT_THRESHOLD", 2.5)
                if mode_check == "pct"
                else recalc_drop < config["DROP_THRESHOLD"]
            )
            if below_limit and state.get("today_notified_drops"):
                print(f"[STATE HEAL] 校正昨收後當日並未大跌 ({recalc_drop:+.2f})，清除先前誤寫入之 today_notified_drops。")
                state["today_notified_drops"] = []
            if abs(state.get("wave_high", 0.0) - old_y_close) < 1.0:
                state["wave_high"] = max(current_index, yesterday_close)
                state["wave_notified_drops"] = []
                print(f"[STATE HEAL] 校正誤初始化之 wave_high -> {state['wave_high']:.2f}")

    y_close = state["yesterday_close"]
    if y_close <= 0:
        y_close = yesterday_close
        state["yesterday_close"] = y_close

    # 計算當日漲跌（統一：+ 為上漲，- 為下跌）與下跌幅度（today_drop > 0 代表跌）
    today_change = current_index - y_close
    today_change_pct = (today_change / y_close * 100) if y_close > 0 else 0.0
    today_drop = -today_change
    today_drop_pct = -today_change_pct
    drop_mode = config.get("DROP_MODE", "pct")
    drop_threshold = config["DROP_THRESHOLD"]            # 點數模式預設 500 點
    drop_step = config["DROP_STEP"]                      # 點數模式預設 100 點
    pct_threshold = float(config.get("DROP_PCT_THRESHOLD", 2.5))
    pct_step = max(0.2, float(config.get("DROP_PCT_STEP", 1.0)))

    if today_change >= 0:
        today_change_desc = f"+{today_change:.2f} 點 (+{today_change_pct:.2f}%)"
        today_icon = "📈"
    else:
        today_change_desc = f"{today_change:.2f} 點 ({today_change_pct:.2f}%)"
        today_icon = "📉"

    # 檢查是否達到當日下跌門檻（支援百分比模式自動隨指數換算，或舊版固定點數模式）
    today_triggered = False
    today_level_label = ""
    if drop_mode == "pct":
        if today_drop_pct >= pct_threshold:
            steps_n = int((today_drop_pct - pct_threshold) // pct_step)
            cur_pct_lv = round(pct_threshold + steps_n * pct_step, 1)
            cur_key = f"{cur_pct_lv:g}%"
            if cur_key not in state["today_notified_drops"]:
                levels_to_notify = []
                for i in range(steps_n + 1):
                    lv_val = round(pct_threshold + i * pct_step, 1)
                    lv_key = f"{lv_val:g}%"
                    if lv_key not in state["today_notified_drops"]:
                        levels_to_notify.append(lv_val)
                        state["today_notified_drops"].append(lv_key)
                if levels_to_notify:
                    today_triggered = True
                    max_lv = max(levels_to_notify)
                    est_pts = int(round(y_close * (max_lv / 100.0)))
                    today_level_label = f"-{max_lv:g}% (約 -{est_pts} 點)"
    elif today_drop >= drop_threshold:
        current_level = int(drop_threshold + ((today_drop - drop_threshold) // drop_step) * drop_step)
        if current_level not in state["today_notified_drops"]:
            levels_to_notify = []
            for lv in range(int(drop_threshold), current_level + 1, int(drop_step)):
                if lv not in state["today_notified_drops"]:
                    levels_to_notify.append(lv)
                    state["today_notified_drops"].append(lv)
            if levels_to_notify:
                today_triggered = True
                today_level_label = f"-{max(levels_to_notify)} 點"

    # 波段累積漲跌計算（距波段高點：負值=從高點回落）
    if current_index > state["wave_high"]:
        state["wave_high"] = current_index
        state["wave_notified_drops"] = []
        print(f"[WAVE UPDATE] 大盤創波段新高：{current_index:.2f}，重設波段最高點與通知。")

    wave_high = state["wave_high"]
    wave_diff = current_index - wave_high
    wave_diff_pct = (wave_diff / wave_high * 100) if wave_high > 0 else 0.0
    cumulative_drop = -wave_diff
    cumulative_drop_pct = -wave_diff_pct
    wave_desc = f"{wave_diff:.2f} 點 ({wave_diff_pct:.2f}%)" if wave_diff < 0 else "0.00 點 (創波段新高)"

    wave_triggered = False
    wave_level_label = ""
    if drop_mode == "pct":
        if cumulative_drop_pct >= pct_threshold:
            steps_w = int((cumulative_drop_pct - pct_threshold) // pct_step)
            cur_wp_lv = round(pct_threshold + steps_w * pct_step, 1)
            cur_wkey = f"{cur_wp_lv:g}%"
            if cur_wkey not in state["wave_notified_drops"]:
                levels_to_notify = []
                for i in range(steps_w + 1):
                    lv_val = round(pct_threshold + i * pct_step, 1)
                    lv_key = f"{lv_val:g}%"
                    if lv_key not in state["wave_notified_drops"]:
                        levels_to_notify.append(lv_val)
                        state["wave_notified_drops"].append(lv_key)
                if levels_to_notify:
                    wave_triggered = True
                    max_wlv = max(levels_to_notify)
                    est_wpts = int(round(wave_high * (max_wlv / 100.0)))
                    wave_level_label = f"-{max_wlv:g}% (約 -{est_wpts} 點)"
    elif cumulative_drop >= drop_threshold:
        current_wave_level = int(drop_threshold + ((cumulative_drop - drop_threshold) // drop_step) * drop_step)
        if current_wave_level not in state["wave_notified_drops"]:
            levels_to_notify = []
            for lv in range(int(drop_threshold), current_wave_level + 1, int(drop_step)):
                if lv not in state["wave_notified_drops"]:
                    levels_to_notify.append(lv)
                    state["wave_notified_drops"].append(lv)
            if levels_to_notify:
                wave_triggered = True
                wave_level_label = f"-{max(levels_to_notify)} 點"

    # 組合通知訊息：統一使用「+ 上漲 / - 下跌」，欄位改用「今日漲跌」與「距波段高點」
    time_str = now_taipei().strftime('%Y-%m-%d %H:%M:%S')
    threshold_tag = f"-{pct_threshold:g}%" if drop_mode == "pct" else f"破{int(drop_threshold)}點"

    if today_triggered and wave_triggered:
        msg = (
            f"🚨⚠️【大盤重大警報：當日暴跌 ＆ 波段累積擴大】\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"{today_icon} 今日漲跌：{today_change_desc} (已跌破 {today_level_label} 關卡)\n"
            f"📉 距波段高點：{wave_desc} (已跌破 {wave_level_label} 關卡)\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📊 當前大盤指數：{current_index:.2f}\n"
            f"↩️ 昨日收盤指數：{y_close:.2f}\n"
            f"🏔️ 波段最高指數：{wave_high:.2f}\n"
            f"🎨 燈號說明：🔴 紅卡＝大盤警報｜+ 為上漲、- 為下跌\n"
            f"⏰ 觸發時間：{time_str}"
        )
        messages.append(msg)
    elif today_triggered:
        msg = (
            f"⚠️【大盤當日下跌警報 ({threshold_tag})】\n"
            f"台股大盤今日跌幅擴大，已達警戒關卡！\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"{today_icon} 今日漲跌：{today_change_desc} (已跌破 {today_level_label} 關卡)\n"
            f"📉 距波段高點：{wave_desc}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📊 當前大盤指數：{current_index:.2f}\n"
            f"↩️ 昨日收盤指數：{y_close:.2f}\n"
            f"🏔️ 波段最高指數：{wave_high:.2f}\n"
            f"🎨 燈號說明：🔴 紅卡＝大盤警報｜+ 為上漲、- 為下跌\n"
            f"⏰ 觸發時間：{time_str}"
        )
        messages.append(msg)
    elif wave_triggered:
        msg = (
            f"🚨【大盤波段累積下跌警報 ({threshold_tag})】\n"
            f"台股大盤距波段高點跌幅已達警戒！\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📉 距波段高點：{wave_desc} (已跌破 {wave_level_label} 關卡)\n"
            f"{today_icon} 今日漲跌：{today_change_desc}\n"
            f"━━━━━━━━━━━━━━━━\n"
            f"📊 當前大盤指數：{current_index:.2f}\n"
            f"↩️ 昨日收盤指數：{y_close:.2f}\n"
            f"🏔️ 波段最高指數：{wave_high:.2f}\n"
            f"🎨 燈號說明：🔴 紅卡＝大盤警報｜+ 為上漲、- 為下跌\n"
            f"⏰ 觸發時間：{time_str}"
        )
        messages.append(msg)

    return {
        "messages": messages,
        "today_drop": today_drop,
        "cumulative_drop": cumulative_drop,
        "today_change": today_change,
        "today_change_pct": today_change_pct,
        "wave_diff": wave_diff,
        "wave_diff_pct": wave_diff_pct,
    }

def evaluate_etf_entry(code: str, etf_meta: dict, indicators: dict, config: dict) -> dict:
    """多維度 ETF 進場評估引擎：結合波動分組跌幅分層、週/日 RSI(14)、雙週期 KD 轉折、布林負乖離與年線位階"""
    group = etf_meta.get("group", "mid_vol")
    rule = GROUP_RULES.get(group, GROUP_RULES["mid_vol"])
    group_label = rule["label"]

    base_kd = float(config.get("KD_LIMIT", 20.0))
    kd_limit = max(12.0, min(45.0, base_kd + rule["kd_offset"]))
    rsi_limit = rule["rsi_limit"]
    daily_rsi_limit = rule["daily_rsi_limit"]
    bias_20w_limit = rule["bias_20w_limit"]

    price = float(indicators["price"])
    drop_pct = float(indicators.get("drop_from_high_pct", 0.0))
    high_52w = float(indicators.get("high_52w", price))

    weekly_k = float(indicators.get("weekly_K", 50.0))
    weekly_d = float(indicators.get("weekly_D", 50.0))
    prev_weekly_k = float(indicators.get("prev_weekly_K", weekly_k))
    prev_weekly_d = float(indicators.get("prev_weekly_D", weekly_d))
    weekly_rsi = float(indicators.get("weekly_RSI", 50.0))
    weekly_ma = float(indicators.get("weekly_MA", price))
    weekly_lower = float(indicators.get("weekly_Lower", price))
    bias_20w = float(indicators.get(
        "bias_20w",
        ((price - weekly_ma) / weekly_ma * 100) if weekly_ma > 0 else 0.0
    ))

    daily_k = float(indicators.get("daily_K", indicators.get("K", 50.0)))
    daily_d = float(indicators.get("daily_D", indicators.get("D", 50.0)))
    prev_daily_k = float(indicators.get("prev_daily_K", indicators.get("prev_K", daily_k)))
    prev_daily_d = float(indicators.get("prev_daily_D", indicators.get("prev_D", daily_d)))
    daily_rsi = float(indicators.get("daily_RSI", indicators.get("RSI", 50.0)))
    ma5 = float(indicators.get("MA5", price))
    above_ma5 = bool(indicators.get("above_ma5", price >= ma5))
    vol_ratio_3d = float(indicators.get("vol_ratio_3d", 1.0))
    weekly_pct_b = float(indicators.get("weekly_pct_b", 0.5))
    ma200 = indicators.get("MA200")
    below_ma200 = bool(ma200 is not None and ma200 > 0 and price < ma200)
    bias_200d = ((price - ma200) / ma200 * 100) if (ma200 and ma200 > 0) else None

    # 1. 依波動組別計算加碼層級
    tier = 0
    multiplier = 0.0
    tier1_pct = rule["tiers"][0][0]
    tier3_pct = rule["tiers"][-1][0]
    tier_action = f"僅列入觀察，不執行額外加碼（{group_label}跌幅需達 {tier1_pct:.0f}% 以上）"
    for min_drop, t_num, mult, desc in rule["tiers"]:
        if drop_pct >= min_drop:
            tier = t_num
            multiplier = mult
            tier_action = desc

    # 2. 四大進場策略檢驗（支援獨立開關、布林 %B 極端區與多指標共振）
    triggered_strategies = []
    kd_triggered = False
    weekly_kd_cross = False
    oversold_triggered = False

    if config.get("USE_KD_STRATEGY", True):
        weekly_kd_cross = (
            prev_weekly_k <= prev_weekly_d
            and weekly_k > weekly_d
            and weekly_k <= kd_limit + 10.0
            and weekly_d <= kd_limit + 15.0
        )
        daily_kd_with_weekly_low = (
            (weekly_rsi <= rsi_limit + 12.0 or weekly_k <= 40.0)
            and prev_daily_k <= prev_daily_d
            and daily_k > daily_d
            and daily_k <= kd_limit + 5.0
        )
        if weekly_kd_cross:
            triggered_strategies.append(
                f"週 KD 低檔黃金交叉 (K:{weekly_k:.1f}↑D:{weekly_d:.1f}，門檻 {kd_limit + 10:.0f})"
            )
            kd_triggered = True
        elif daily_kd_with_weekly_low:
            triggered_strategies.append(
                f"週低檔＋日 KD 止跌金叉 (日K:{daily_k:.1f}↑D:{daily_d:.1f}，週RSI:{weekly_rsi:.1f})"
            )
            kd_triggered = True

    if group == "bond":
        # 債券防禦組專用策略與評分：依年線／20週線相對位階、溫和回檔幅度與 RSI 判斷（不再套用股票 -7%/-18% 標準）
        if config.get("USE_BOLLINGER_STRATEGY", True):
            bb_std = indicators.get("bb_std", etf_meta.get("bb_std", 1.5))
            if price < weekly_lower:
                triggered_strategies.append(
                    f"債券週線跌破布林下軌 ({price:.2f} < {weekly_lower:.2f}，σ={bb_std})"
                )
                oversold_triggered = True
            elif bias_20w <= bias_20w_limit:
                triggered_strategies.append(
                    f"債券低於20週均線折價 ({bias_20w:.1f}% ≤ {bias_20w_limit:.1f}%)"
                )
                oversold_triggered = True
        if below_ma200 and bias_200d is not None and bias_200d <= -1.0:
            triggered_strategies.append(
                f"年線下方債券折價區 (乖離 {bias_200d:+.1f}%)"
            )
            oversold_triggered = True
        if weekly_rsi <= rsi_limit:
            triggered_strategies.append(
                f"債券週 RSI(14) 進入偏低超賣區 ({weekly_rsi:.1f} ≤ {rsi_limit:.0f})"
            )
            oversold_triggered = True

        bias_200d_safe = bias_200d if bias_200d is not None else 0.0
        ma200_score = max(0.0, min(35.0, 22.0 - bias_200d_safe * 4.0))
        ma20w_score = max(0.0, min(20.0, 12.0 - bias_20w * 3.0))
        dd_score = min(25.0, (max(drop_pct, 0.0) / max(tier3_pct, 1.0)) * 25.0)
        rsi_score = max(0.0, min(20.0, ((68.0 - weekly_rsi) / 28.0) * 20.0))
        entry_score = int(round(min(100.0, ma200_score + ma20w_score + dd_score + rsi_score)))

        if entry_score >= 75:
            score_label = "🔥 債券折價甜區"
        elif entry_score >= 55:
            score_label = "✨ 合理收息配置區"
        elif entry_score >= 30:
            score_label = "🛡️ 中性偏高（定期定額）"
        else:
            score_label = "⚖️ 短線偏高（停泊現金為主）"

        if kd_triggered and (above_ma5 or weekly_kd_cross):
            entry_style = "right_side"
            style_label = "🚀 殖利率回落・止跌轉穩"
            execution_hint = "債價止穩回升，可分批補足債券防禦配置"
        else:
            entry_style = "left_side"
            style_label = "🛡️ 債券收息／防禦配置"
            execution_hint = "債券重視息收與防禦比例，適合定期定額慢慢補齊，不必追短線價差"

        has_volume_capitulation = False
        actionable = bool(triggered_strategies and tier >= 1)
        observation_only = bool(triggered_strategies and tier == 0)
    else:
        if config.get("USE_BOLLINGER_STRATEGY", True):
            bb_std = indicators.get("bb_std", etf_meta.get("bb_std", 2.0))
            if price < weekly_lower:
                triggered_strategies.append(
                    f"週線跌破布林下軌 ({price:.2f} < {weekly_lower:.2f}，σ={bb_std})"
                )
                oversold_triggered = True
            elif weekly_pct_b <= 0.08 and price < weekly_ma:
                triggered_strategies.append(
                    f"週線貼近布林下軌極端區 (%B={weekly_pct_b * 100:.1f}% ≤ 8%，σ={bb_std})"
                )
                oversold_triggered = True
            elif bias_20w <= bias_20w_limit and daily_rsi <= 38.0:
                triggered_strategies.append(
                    f"20週均線深度負乖離 ({bias_20w:.1f}% ≤ {bias_20w_limit:.0f}%，日RSI:{daily_rsi:.1f})"
                )
                oversold_triggered = True

        # 策略 C：RSI 超賣價值區（Wilder RSI 比單純 KD 更能捕捉波段真實超賣）
        if weekly_rsi <= rsi_limit:
            triggered_strategies.append(
                f"週 RSI(14) 進入超賣價值區 ({weekly_rsi:.1f} ≤ {rsi_limit:.0f})"
            )
            oversold_triggered = True
        elif below_ma200 and daily_rsi <= daily_rsi_limit:
            triggered_strategies.append(
                f"年線下方＋日 RSI(14) 超賣 ({daily_rsi:.1f} ≤ {daily_rsi_limit:.0f})"
            )
            oversold_triggered = True

        # 策略 D：深跌價值區確認（避免緩跌熊市因布林通道撐開而錯過第 2/3 層加碼）
        if not triggered_strategies and tier >= 2 and price < weekly_ma and weekly_rsi <= 45.0:
            triggered_strategies.append(
                f"第{tier}層深度回檔確認 (-{drop_pct:.1f}%，位於20週線下且週RSI:{weekly_rsi:.1f})"
            )

        # 左側超跌 vs 右側止跌轉強判定 + 底部恐慌爆量換手偵測
        if kd_triggered and (above_ma5 or weekly_kd_cross):
            entry_style = "right_side"
            style_label = "🚀 右側止跌轉強（已站上5日線或週KD轉折）"
            execution_hint = "短線買盤開始承接，可依該層建議比例進場"
        else:
            entry_style = "left_side"
            style_label = "🛡️ 左側超跌低接（尚未站回5日線）"
            execution_hint = "建議將該層資金拆成 2 筆分批承接，降低接刀風險"

        has_volume_capitulation = bool(vol_ratio_3d >= 1.8 and (price < weekly_ma or drop_pct >= tier1_pct))

        # 3. 校準後綜合進場評分 (0~100)：估值位階(45) + 動能超賣(30) + 訊號與量能(25)
        valuation_score = min(35.0, (max(drop_pct, 0.0) / max(tier3_pct, 1.0)) * 35.0)
        if below_ma200 and bias_200d is not None:
            valuation_score += 4.0 + min(6.0, abs(bias_200d) * 0.6)

        momentum_score = (
            max(0.0, min(16.0, ((55.0 - weekly_rsi) / 23.0) * 16.0))
            + max(0.0, min(8.0, ((52.0 - daily_rsi) / 24.0) * 8.0))
            + max(0.0, min(6.0, (-bias_20w) * 0.5))
        )

        trigger_score = (
            (11.0 + (2.0 if above_ma5 else 0.0) if kd_triggered else 0.0)
            + (11.0 if oversold_triggered else 0.0)
        )
        if not kd_triggered and not oversold_triggered and triggered_strategies:
            trigger_score = 12.0
        if has_volume_capitulation:
            trigger_score += 4.0

        entry_score = int(round(min(100.0, valuation_score + momentum_score + trigger_score)))

        if entry_score >= 80:
            score_label = "🔥 極佳黃金買點"
        elif entry_score >= 65:
            score_label = "⚡ 優質加碼點"
        elif entry_score >= 50:
            score_label = "✨ 偏低觀察點"
        else:
            score_label = "🌱 正常水位"

        # 若策略有觸發但跌幅未達第 1 層門檻，僅列入觀察，不觸發買進推播與冷卻期鎖定
        actionable = bool(triggered_strategies and tier >= 1)
        observation_only = bool(triggered_strategies and tier == 0)

    return {
        "group": group,
        "group_label": group_label,
        "tier": tier,
        "tier1_pct": tier1_pct,
        "multiplier": multiplier,
        "tier_action": tier_action,
        "triggered_strategies": triggered_strategies,
        "actionable": actionable,
        "observation_only": observation_only,
        "entry_score": entry_score,
        "score_label": score_label,
        "entry_style": entry_style,
        "style_label": style_label,
        "execution_hint": execution_hint,
        "above_ma5": above_ma5,
        "weekly_pct_b": weekly_pct_b,
        "vol_ratio_3d": vol_ratio_3d,
        "has_volume_capitulation": has_volume_capitulation,
        "kd_limit": kd_limit,
        "rsi_limit": rsi_limit,
        "weekly_rsi": weekly_rsi,
        "daily_rsi": daily_rsi,
        "bias_20w": bias_20w,
        "bias_200d": bias_200d,
        "below_ma200": below_ma200,
    }

def record_signal_response(
    code: str,
    action: str,
    shares: float = 0.0,
    price: float | None = None,
) -> dict:
    """依據使用者實際回覆更新訊號狀態與冷卻期：
    - bought：確認已加碼 → 鎖定 20 交易日（28 天）冷卻保護，避免重複催買
    - skipped：明確未加碼（或尚未加碼）→ 清除冷卻期，買點持續維持
    - reset：重設為等待回覆狀態
    """
    code = (code or "").strip().upper()
    action = (action or "").strip().lower()
    today_str = today_taipei().isoformat()

    with _TRACKING_LOCK:
        state = load_state()
        sig_map = state.setdefault("signals_notified", {})
        sig_state = sig_map.get(code)
        if not isinstance(sig_state, dict):
            sig_state = {
                "last_trigger_date": "",
                "last_notified_date": "",
                "last_cooldown_notified_week": "",
                "last_trigger_tier": 0,
                "last_trigger_drop_pct": 0.0,
                "cooldown_until": "",
                "trigger_count_this_year": 0,
                "response_status": "",
                "confirmed_bought": False,
                "last_bought_date": "",
                "last_bought_shares": 0.0,
                "last_bought_price": None,
            }
            sig_map[code] = sig_state

        if action == "bought":
            cooldown_end = (now_taipei() + timedelta(days=28)).date().isoformat()
            sig_state["response_status"] = "bought"
            sig_state["confirmed_bought"] = True
            sig_state["last_bought_date"] = today_str
            sig_state["last_bought_shares"] = float(shares or 0.0)
            sig_state["last_bought_price"] = float(price) if (price is not None and float(price) > 0) else None
            sig_state["cooldown_until"] = cooldown_end
        elif action in ("skipped", "not_bought"):
            sig_state["response_status"] = "skipped"
            sig_state["confirmed_bought"] = False
            sig_state["cooldown_until"] = ""
        else:
            sig_state["response_status"] = "pending"
            sig_state["confirmed_bought"] = False
            sig_state["cooldown_until"] = ""

        save_state(state)
        return dict(sig_state)

def check_etf_signals_weekly(code: str, etf_meta: dict, weekly_data: dict, state: dict, config: dict) -> list:
    """用多週期指標檢查 ETF 進場訊號（含 Tier-0 保護 + 依使用者回覆決定是否鎖冷卻期 + 嚴格去重）"""
    name = etf_meta["name"]
    today_dt = today_taipei()
    today_str = today_dt.isoformat()
    messages = []

    # 確保 signals_notified 中有該 code 的完整 dict 結構
    sig_map = state.setdefault("signals_notified", {})
    if code not in sig_map or not isinstance(sig_map.get(code), dict):
        sig_map[code] = {
            "last_trigger_date": "",
            "last_notified_date": "",
            "last_cooldown_notified_week": "",
            "last_trigger_tier": 0,
            "last_trigger_drop_pct": 0.0,
            "cooldown_until": "",
            "trigger_count_this_year": 0,
            "response_status": "",
            "confirmed_bought": False,
            "last_bought_date": "",
            "last_bought_shares": 0.0,
            "last_bought_price": None,
        }

    sig_state = sig_map[code]
    sig_state.setdefault("last_trigger_tier", 0)
    sig_state.setdefault("last_trigger_drop_pct", 0.0)
    sig_state.setdefault("response_status", "")
    sig_state.setdefault("confirmed_bought", False)

    # 嚴格去重 1：同一天同一檔 ETF 最多只發送一次訊號通知
    last_notified_str = sig_state.get("last_notified_date", "")
    if last_notified_str == today_str:
        return []

    # 年度重設（每年 1 月 1 日）
    current_year = str(now_taipei().year)
    last_trigger = sig_state.get("last_trigger_date", "")
    if last_trigger and not last_trigger.startswith(current_year):
        sig_state["trigger_count_this_year"] = 0

    eval_res = evaluate_etf_entry(code, etf_meta, weekly_data, config)

    # 關鍵防護：若未觸發策略，或僅第 0 層（跌幅未達組別最低加碼門檻），不發進場訊號也不鎖定冷卻期
    if not eval_res["actionable"]:
        return []

    price = float(weekly_data["price"])
    drop_pct = float(weekly_data["drop_from_high_pct"])
    high_52w = float(weekly_data["high_52w"])
    tier = eval_res["tier"]

    # 僅在「使用者已確認加碼」時，才套用 20 交易日冷卻期限制（除非跌入更高層級階梯升級）
    cooldown_until = sig_state.get("cooldown_until", "")
    confirmed_bought = bool(sig_state.get("confirmed_bought"))
    in_bought_cooldown = bool(confirmed_bought and cooldown_until and today_str <= cooldown_until)
    last_tier = int(sig_state.get("last_trigger_tier", 0) or 0)
    last_drop = float(sig_state.get("last_trigger_drop_pct", 0.0) or 0.0)
    is_step_up = bool(in_bought_cooldown and last_tier >= 1 and tier > last_tier and (drop_pct - last_drop) >= 4.0)

    if in_bought_cooldown and not is_step_up:
        return []

    # 若尚未回覆（或回報未加碼），沒有 28 天冷卻鎖；但為避免連續天天洗版，至少間隔 3 天溫和提醒一次
    is_followup_reminder = False
    if not confirmed_bought and last_notified_str and not is_step_up:
        try:
            days_since = (today_dt - date.fromisoformat(last_notified_str)).days
            if days_since < 3:
                return []
            is_followup_reminder = True
        except ValueError:
            pass

    if is_step_up:
        title = f"📊【{name} ({code}) — 階梯升級進場訊號】"
        cooldown_note = f"🚀 突破前次加碼冷卻！跌幅由第 {last_tier} 層 (-{last_drop:.1f}%) 擴大至第 {tier} 層，解鎖升級補買"
        action_text = f"🚀 建議執行第 {tier} 層階梯補買（該層標準為當月基本扣款 {eval_res['multiplier']} 倍，扣除第 {last_tier} 層已買部位後補齊差額）"
        trigger_count = sig_state.get("trigger_count_this_year", 0) + 1
    elif is_followup_reminder:
        prev_status = "先前已回報未加碼" if sig_state.get("response_status") == "skipped" else "上次尚未回覆"
        title = f"📊【{name} ({code}) — 買點持續提醒】"
        cooldown_note = f"⏳ 上次提示 {last_notified_str}（{prev_status}），買點仍成立、未鎖冷卻期"
        action_text = eval_res["tier_action"]
        trigger_count = sig_state.get("trigger_count_this_year", 0) or 1
    else:
        title = f"📊【{name} ({code}) — 進場訊號觸發】"
        cooldown_note = "⏳ 等待你的回覆（未回覆視為尚未加碼，不會鎖定 28 天冷卻期）"
        action_text = eval_res["tier_action"]
        trigger_count = sig_state.get("trigger_count_this_year", 0) + 1

    strategies_str = " / ".join(eval_res["triggered_strategies"])
    ma200_tag = (
        f"年線下方 ({eval_res['bias_200d']:+.1f}%)"
        if eval_res["bias_200d"] is not None and eval_res["below_ma200"]
        else (f"年線上方 ({eval_res['bias_200d']:+.1f}%)" if eval_res["bias_200d"] is not None else "年線資料不足")
    )
    tier_icons = {1: "💰", 2: "💰💰", 3: "💰💰💰"}.get(tier, "📋")
    vol_line = (
        f"📊 底部爆量換手：近 3 日最大量比 {eval_res['vol_ratio_3d']:.1f}x（≥ 1.8x 恐慌籌碼洗盤）\n"
        if eval_res.get("has_volume_capitulation")
        else ""
    )

    base_url = config.get("APP_BASE_URL", "https://newstock-kmju.onrender.com")
    confirm_url = f"{base_url}/?confirm={code}"
    if eval_res["group"] == "bond":
        legend_line = "🟢 綠卡＝債券折價買點｜評分：🔥≥75 折價甜區｜✨55~74 合理配置｜🛡️30~54 中性定期定額｜⚖️<30 短線偏高"
    else:
        legend_line = "🟢 綠卡＝ETF進場訊號｜右側轉強可單筆、左側建議拆2筆分批｜評分：🔥≥80 黃金買點｜⚡65~79 優質加碼｜✨50~64 偏低觀察｜🌱<50 正常"

    msg = (
        f"{title}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"🏷️ 分組：{eval_res['group_label']}（第 1 層門檻 -{eval_res['tier1_pct']:.0f}%）\n"
        f"⭐ 進場評分：{eval_res['entry_score']} / 100（{eval_res['score_label']}）\n"
        f"🧭 訊號屬性：{eval_res['style_label']}\n"
        f"🔔 觸發策略：{strategies_str}\n"
        f"📊 多週期指標：週RSI {eval_res['weekly_rsi']:.1f}｜日RSI {eval_res['daily_rsi']:.1f}｜週KD {weekly_data['weekly_K']:.1f}/{weekly_data['weekly_D']:.1f}｜週布林%B {eval_res['weekly_pct_b']*100:.0f}%｜20週乖離 {eval_res['bias_20w']:+.1f}%｜{ma200_tag}\n"
        f"{vol_line}"
        f"📉 距 52 週高點：-{drop_pct:.1f}%（高點 {high_52w:.2f}）\n"
        f"⏱️ 狀態：{cooldown_note}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"💡 {tier_icons} {action_text}\n"
        f"📌 操作建議：{eval_res['execution_hint']}\n"
        f"💲 目前價格：{price:.2f}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"❓ 請問這次有加碼 {code} 嗎？（加碼幾股？）\n"
        f"• 未回覆／選未加碼 → 視為尚未加碼（不鎖冷卻期，每 3 天最多提醒一次）\n"
        f"• 回報已加碼 → 鎖定 20 交易日冷卻保護，並自動加進「我的持股」\n"
        f"👉 點此回報：{confirm_url}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"🎨 燈號說明：{legend_line}\n"
        f"📅 本年度第 {trigger_count} 次觸發\n"
        f"⏰ {now_taipei().strftime('%Y-%m-%d %H:%M:%S')}"
    )
    messages.append(msg)

    # 記錄通知日期與層級；不主動設定 28 天冷卻期（必須等使用者確認「已加碼」才鎖定）
    sig_state["last_notified_date"] = today_str
    sig_state["last_trigger_date"] = today_str
    sig_state["last_trigger_tier"] = tier
    sig_state["last_trigger_drop_pct"] = round(drop_pct, 2)
    sig_state["trigger_count_this_year"] = trigger_count
    if not confirmed_bought or is_step_up:
        sig_state["response_status"] = "pending"
        sig_state["confirmed_bought"] = False
        sig_state["cooldown_until"] = ""

    return messages

def _merge_daily_into_weekly(weekly: dict, daily: dict) -> None:
    """將日線動能、5日線、年線與量比欄位合併進週線資料字典，供統一評分引擎使用"""
    if not weekly or not daily:
        return
    weekly.update({
        "daily_K": daily["K"],
        "daily_D": daily["D"],
        "prev_daily_K": daily["prev_K"],
        "prev_daily_D": daily["prev_D"],
        "daily_RSI": daily["RSI"],
        "MA5": daily["MA5"],
        "above_ma5": daily["above_ma5"],
        "MA60": daily["MA60"],
        "MA200": daily["MA200"],
        "vol_ratio_3d": daily["vol_ratio_3d"],
    })

def run_tracking_cycle(send_notifications: bool = True) -> dict:
    """執行一次完整的監控與分析循環（含併發鎖保護）"""
    with _TRACKING_LOCK:
        print(f"\n[TRACKER] 開始執行監控循環（通知={send_notifications}）：{now_taipei().isoformat()}")
        config = get_env_config()
        state = load_state()

        # 1. 取得即時數據（TWSE 為主、Yahoo 奇摩股市即時 API 自動補齊/覆蓋雲端連線失敗或舊資料）
        realtime = get_merged_realtime()

        # 大盤指數 (t00)：嚴格檢查交易日期，避免 TWSE/Yahoo 異常時誤用過期舊資料發送假警報
        t00_info = realtime.get("t00")
        index_is_fresh = False
        if t00_info and t00_info.get("price", 0) > 0:
            current_index = t00_info["price"]
            yesterday_close = t00_info["yesterday_close"]
            index_is_fresh = (t00_info.get("trade_date") == today_taipei())
        else:
            print("[TRACKER] 無法取得證交所與 Yahoo 奇摩即時大盤資料，改用 yfinance 備份數據")
            try:
                twii = yf.Ticker("^TWII")
                hist_raw = twii.history(period="5d")
                hist = _clean_ohlc_df(hist_raw)
                if hist is not None and not hist.empty:
                    last_bar_date = hist.index[-1].date() if hasattr(hist.index[-1], "date") else None
                    prev_bar_date = hist.index[-2].date() if len(hist) > 1 and hasattr(hist.index[-2], "date") else None
                    current_index = float(hist.iloc[-1]["Close"])
                    yesterday_close = float(hist.iloc[-2]["Close"]) if len(hist) > 1 else current_index
                    # 關鍵檢查：若前一日出現 Close=None 缺口導致 [-2] 其實是前前日收盤，不可當作今日最新報價觸發警報
                    has_gap_before_last = False
                    if hist_raw is not None and not hist_raw.empty and last_bar_date and prev_bar_date:
                        raw_dates = [idx.date() for idx in hist_raw.index if hasattr(idx, "date")]
                        has_gap_before_last = any(prev_bar_date < d < last_bar_date for d in raw_dates)
                    index_is_fresh = (last_bar_date == today_taipei()) and (not has_gap_before_last) and len(hist) > 1
                    if has_gap_before_last:
                        print(f"[TRACKER WARNING] yfinance ^TWII 在 {prev_bar_date} 與 {last_bar_date} 之間存在缺漏收盤價，標記為不可信舊資料。")
                    elif not index_is_fresh:
                        print(f"[TRACKER WARNING] yfinance ^TWII 最新日期為 {last_bar_date}（非今日 {today_taipei()}），標記為舊資料，禁止觸發大盤警報。")
                else:
                    current_index, yesterday_close = 0.0, 0.0
            except Exception as e:
                print(f"[YFINANCE ERROR] 獲取 ^TWII 異常: {e}")
                current_index, yesterday_close = 0.0, 0.0

        # 2. 獲取所有追蹤 ETF 的週線＋日線指標（每檔只下載一次 18mo 歷史並融合即時價）
        etf_daily = {}
        etf_weekly = {}
        for code, meta in ETF_LIST.items():
            rt_entry = realtime.get(code) or {}
            rt_price = rt_entry.get("price", 0.0) if rt_entry.get("price", 0.0) > 0 else 0.0
            rt_date = rt_entry.get("trade_date")
            weekly = None
            try:
                weekly = get_weekly_indicators(meta["yf"], meta, config=config, realtime_price=rt_price, trade_date=rt_date)
            except Exception as e:
                print(f"[TRACKER ERROR] 獲取 {code} 週線指標失敗: {e}")

            try:
                daily_source = weekly.get("df_daily") if weekly else None
                info = get_historical_and_indicators(meta["yf"], config, df_daily=daily_source, realtime_price=rt_price, trade_date=rt_date)
                if info:
                    etf_daily[code] = info
                    _merge_daily_into_weekly(weekly, info)
            except Exception as e:
                print(f"[TRACKER ERROR] 獲取 {code} 日線指標失敗: {e}")

            if weekly:
                etf_weekly[code] = weekly

        all_notifications = []
        routed_notifications = []

        # 3. 檢查大盤下跌（僅在今日最新報價時才允許更新狀態或發送警報）
        drop_info = {}
        if current_index > 0 and yesterday_close > 0:
            drop_result = check_market_drop(current_index, yesterday_close, state, config, is_fresh=index_is_fresh)
            for m in drop_result["messages"]:
                all_notifications.append(m)
                routed_notifications.append((m, "market"))
            drop_info = {
                "current_index": current_index,
                "yesterday_close": yesterday_close,
                "today_drop": drop_result["today_drop"],
                "cumulative_drop": drop_result["cumulative_drop"],
                "today_change": drop_result["today_change"],
                "today_change_pct": drop_result["today_change_pct"],
                "wave_diff": drop_result["wave_diff"],
                "wave_diff_pct": drop_result["wave_diff_pct"],
                "drop_mode": config.get("DROP_MODE", "pct"),
                "drop_pct_threshold": config.get("DROP_PCT_THRESHOLD", 2.5),
                "drop_pct_step": config.get("DROP_PCT_STEP", 1.0),
                "effective_drop_threshold": round(yesterday_close * (config.get("DROP_PCT_THRESHOLD", 2.5) / 100.0)) if config.get("DROP_MODE", "pct") == "pct" else config.get("DROP_THRESHOLD", 500),
                "index_stale": not index_is_fresh,
            }
        else:
            print("[TRACKER WARNING] 大盤價格異常，跳過大盤跌幅檢查。")
            drop_info = {
                "current_index": current_index,
                "yesterday_close": yesterday_close,
                "today_drop": 0.0,
                "cumulative_drop": 0.0,
                "today_change": 0.0,
                "today_change_pct": 0.0,
                "wave_diff": 0.0,
                "wave_diff_pct": 0.0,
                "index_stale": True,
            }

        # 4. 檢查所有 ETF 進場訊號（用多週期規則引擎）
        etf_info = {}
        for code, meta in ETF_LIST.items():
            daily = etf_daily.get(code)
            weekly = etf_weekly.get(code)

            if daily:
                card_data = {
                    "price": daily["price"],
                    "K": daily["K"],
                    "D": daily["D"],
                    "RSI": daily["RSI"],
                    "MA": daily["MA"],
                    "MA60": daily["MA60"],
                    "MA200": daily["MA200"],
                    "Lower": daily["Lower"],
                    "signal": False,
                    "group": meta["group"],
                    "group_label": GROUP_LABELS.get(meta["group"], ""),
                }

                if weekly:
                    eval_res = evaluate_etf_entry(code, meta, weekly, config)
                    card_data.update({
                        "weekly_K": weekly["weekly_K"],
                        "weekly_D": weekly["weekly_D"],
                        "weekly_RSI": weekly["weekly_RSI"],
                        "weekly_MA": weekly["weekly_MA"],
                        "weekly_Lower": weekly["weekly_Lower"],
                        "weekly_pct_b": eval_res["weekly_pct_b"],
                        "bias_20w": eval_res["bias_20w"],
                        "bias_200d": eval_res["bias_200d"],
                        "below_ma200": eval_res["below_ma200"],
                        "above_ma5": eval_res["above_ma5"],
                        "vol_ratio_3d": eval_res["vol_ratio_3d"],
                        "has_volume_capitulation": eval_res["has_volume_capitulation"],
                        "high_52w": weekly["high_52w"],
                        "drop_from_high_pct": weekly["drop_from_high_pct"],
                        "entry_score": eval_res["entry_score"],
                        "score_label": eval_res["score_label"],
                        "entry_style": eval_res["entry_style"],
                        "style_label": eval_res["style_label"],
                        "entry_tier": eval_res["tier"],
                        "observation_only": eval_res["observation_only"],
                        "triggered_strategies": eval_res["triggered_strategies"],
                    })

                    sig_state = state.get("signals_notified", {}).get(code, {})
                    cooldown_until = sig_state.get("cooldown_until", "") if isinstance(sig_state, dict) else ""
                    last_trigger_date = sig_state.get("last_trigger_date", "") if isinstance(sig_state, dict) else ""
                    response_status = sig_state.get("response_status", "") if isinstance(sig_state, dict) else ""
                    confirmed_bought = bool(sig_state.get("confirmed_bought", False)) if isinstance(sig_state, dict) else False
                    today_iso = today_taipei().isoformat()
                    triggered_today = bool(last_trigger_date == today_iso)
                    in_cooldown = bool(confirmed_bought and cooldown_until and today_iso <= cooldown_until)
                    last_tier = int(sig_state.get("last_trigger_tier", 0) or 0) if isinstance(sig_state, dict) else 0
                    last_drop = float(sig_state.get("last_trigger_drop_pct", 0.0) or 0.0) if isinstance(sig_state, dict) else 0.0
                    is_step_up = bool(
                        in_cooldown
                        and last_tier >= 1
                        and eval_res["tier"] > last_tier
                        and (weekly["drop_from_high_pct"] - last_drop) >= 4.0
                    )
                    # 僅在使用者已確認加碼且未階梯升級時，才進入冷卻暫緩加碼狀態
                    cooling_hold = bool(in_cooldown and eval_res["actionable"] and not is_step_up)

                    card_data["triggered_today"] = triggered_today
                    card_data["last_trigger_date"] = last_trigger_date
                    card_data["response_status"] = response_status
                    card_data["confirmed_bought"] = confirmed_bought
                    card_data["last_bought_date"] = sig_state.get("last_bought_date", "") if isinstance(sig_state, dict) else ""
                    card_data["last_bought_shares"] = float(sig_state.get("last_bought_shares", 0.0) or 0.0) if isinstance(sig_state, dict) else 0.0
                    card_data["last_bought_price"] = sig_state.get("last_bought_price") if isinstance(sig_state, dict) else None
                    card_data["in_cooldown"] = in_cooldown
                    card_data["cooldown_until"] = cooldown_until if confirmed_bought else ""
                    card_data["trigger_count"] = sig_state.get("trigger_count_this_year", 0) if isinstance(sig_state, dict) else 0
                    card_data["cooling_hold"] = cooling_hold

                    sig = check_etf_signals_weekly(code, meta, weekly, state, config)
                    for m in sig:
                        all_notifications.append(m)
                        routed_notifications.append((m, "signal"))
                    if len(sig) > 0:
                        card_data["triggered_today"] = True
                        if not card_data["confirmed_bought"] or is_step_up:
                            card_data["response_status"] = "pending"
                            card_data["confirmed_bought"] = False
                            card_data["cooling_hold"] = False
                    card_data["signal"] = bool(len(sig) > 0 or (eval_res["actionable"] and not card_data["cooling_hold"]))

                etf_info[code] = card_data

        # 5. 發送通知（只有在允許發送通知時才批次合併推播並寫入 state，避免大量並行請求觸發 429）
        if send_notifications:
            send_notifications_batch(routed_notifications)
            save_state(state)
        else:
            if all_notifications:
                print(f"[TRACKER] 靜音模式，略過發送 {len(all_notifications)} 則通知且不覆寫狀態檔。")

        return sanitize_json_data({
            "timestamp": now_taipei().isoformat(),
            "drop_info": drop_info,
            "etf_info": etf_info,
            "notified_messages": all_notifications,
            "state": state
        })

def run_daily_etf_analysis(force: bool = False, send_line: bool = True) -> dict:
    """每個交易日執行一次的長線 ETF 每日精選與買進評估（同步採用新版多週期進場評分引擎）"""
    state = load_state()
    config = get_env_config()
    today_dt = today_taipei()
    today_str = today_dt.isoformat()

    last_date_str = state.get("last_daily_date", "")
    if not force and last_date_str == today_str:
        print(f"[DAILY PICK] 今日（{today_str}）已執行過每日精選分析，跳過執行。")
        return {"status": "skipped", "message": f"今日已執行過 ({today_str})"}

    print(f"\n[DAILY PICK] 開始執行長線標的每日精選分析：{today_str}")
    realtime = get_merged_realtime(include_watchlist=True)

    # 合併現有主力 ETF 與觀察池 ETF
    all_targets = {}
    for code, meta in ETF_LIST.items():
        all_targets[code] = {**meta, "type": "現有持股"}
    for code, meta in WATCHLIST_ETF.items():
        all_targets[code] = {**meta, "type": "觀察候選"}

    analysis_results = []

    for code, meta in all_targets.items():
        try:
            rt_entry = realtime.get(code) or {}
            rt_price = rt_entry.get("price", 0.0) if rt_entry.get("price", 0.0) > 0 else 0.0
            rt_date = rt_entry.get("trade_date")
            weekly = get_weekly_indicators(meta["yf"], meta, config=config, realtime_price=rt_price, trade_date=rt_date)
            if not weekly:
                continue
            daily = get_historical_and_indicators(meta["yf"], config, df_daily=weekly.get("df_daily"), realtime_price=rt_price, trade_date=rt_date)
            _merge_daily_into_weekly(weekly, daily)

            eval_res = evaluate_etf_entry(code, meta, weekly, config)
            drop_pct = weekly["drop_from_high_pct"]
            price = weekly["price"]
            weekly_k = weekly["weekly_K"]
            weekly_d = weekly["weekly_D"]
            weekly_rsi = weekly["weekly_RSI"]
            high_52w = weekly["high_52w"]
            tier = eval_res["tier"]

            if tier == 3:
                tier_label = f"🔥 深度特價 (第 3 層・{eval_res['multiplier']}x)"
            elif tier == 2:
                tier_label = f"⚡ 中度修正 (第 2 層・{eval_res['multiplier']}x)"
            elif tier == 1:
                tier_label = f"✨ 初步回檔 (第 1 層・{eval_res['multiplier']}x)"
            else:
                tier_label = "🌱 正常水位 (維持定期定額)"

            kd_oversold = weekly_k < eval_res["kd_limit"] and weekly_d < eval_res["kd_limit"]

            analysis_results.append({
                "code": code,
                "name": meta["name"],
                "type": meta["type"],
                "group": eval_res["group"],
                "group_label": eval_res["group_label"],
                "price": price,
                "high_52w": high_52w,
                "drop_pct": drop_pct,
                "weekly_k": weekly_k,
                "weekly_d": weekly_d,
                "weekly_rsi": weekly_rsi,
                "daily_rsi": eval_res["daily_rsi"],
                "below_ma200": eval_res["below_ma200"],
                "kd_oversold": kd_oversold,
                "tier": tier,
                "tier_label": tier_label,
                "score": eval_res["entry_score"],
                "score_label": eval_res["score_label"],
                "entry_style": eval_res["entry_style"],
                "has_volume_capitulation": eval_res["has_volume_capitulation"],
                "actionable": eval_res["actionable"],
                "triggered_strategies": eval_res["triggered_strategies"],
                "theme": meta.get("theme", meta["name"])
            })
        except Exception as e:
            print(f"[DAILY PICK ERROR] 分析 {code} 失敗: {e}")

    # 依照綜合進場評分與回檔幅度排序
    analysis_results.sort(key=lambda x: (x["score"], x["drop_pct"]), reverse=True)

    # 挑選 Top 3
    top3 = analysis_results[:3]
    top3_lines = []
    for i, item in enumerate(top3, 1):
        signal_tag = "｜✅ 達進場條件" if item["actionable"] else ""
        top3_lines.append(
            f"{i}. {item['code']} {item['name']} (評分 {item['score']}｜距高點 -{item['drop_pct']:.1f}%｜週RSI {item['weekly_rsi']:.1f})\n"
            f"   👉 {item['tier_label']}{signal_tag}"
        )
    top3_text = "\n".join(top3_lines) if top3_lines else "無"

    # 分組清單彙整
    grouped_lines = []
    for grp_key, grp_title in [
        ("bond", "債券防禦組（門檻 2.5%/5%/8%，重視相對年線位階）"),
        ("low_vol", "低波動組（門檻 7%/12%/18%）"),
        ("mid_vol", "中波動組（門檻 10%/15%/22%）"),
        ("high_vol", "高波動衛星組（門檻 15%/22%/30%）"),
    ]:
        items = [x for x in analysis_results if x["group"] == grp_key]
        if items:
            grouped_lines.append(f"【{grp_title}】")
            for it in items:
                status_icon = "🟢" if it["tier"] == 0 else ("🟡" if it["tier"] == 1 else "🔴")
                tag = f"[{it['type']}]" if it['type'] == '觀察候選' else ""
                sig_mark = " 🔔" if it["actionable"] else ""
                grouped_lines.append(
                    f"{status_icon} {it['code']} {it['name']}{tag}：{it['price']:.2f}元 (評分 {it['score']}｜-{it['drop_pct']:.1f}%｜週RSI {it['weekly_rsi']:.0f}){sig_mark}"
                )
    grouped_text = "\n".join(grouped_lines)

    # 組合每日精選推播訊息
    msg = (
        f"🗓️【長線 ETF 投資・每日精選】\n"
        f"多週期 RSI＋均線乖離＋波動分層綜合評分\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"🌟 今日逢低加碼推薦 Top 3：\n"
        f"{top3_text}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"📊 全標的長線位階概覽：\n"
        f"{grouped_text}\n"
        f"━━━━━━━━━━━━━━━━\n"
        f"💡 長期配置心法：\n"
        f"1. 定期定額基本部位不停扣。\n"
        f"2. 科技/半導體衛星組不超過總資產 30%。\n"
        f"3. 未達各組第 1 層回檔門檻僅觀察；未回覆是否加碼一律視為尚未加碼。\n"
        f"🎨 燈號說明：🟢 正常水位｜🟡 第1層初步回檔｜🔴 第2~3層中深度修正｜🔔 已達進場條件\n"
        f"🃏 卡片顏色：🔴 紅卡＝大盤警報｜🟢 綠卡＝ETF買進訊號｜🟡 金卡＝每日精選\n"
        f"⏰ 評估日期：{today_str}"
    )

    if send_line:
        send_notification(msg, channel_type="daily")

    # 更新 state
    state["last_daily_date"] = today_str
    state["last_biweekly_date"] = today_str
    save_state(state)

    return sanitize_json_data({
        "status": "success",
        "date": today_str,
        "top3": top3,
        "results": analysis_results,
        "message": msg
    })

# 相容舊名稱呼叫
run_biweekly_etf_analysis = run_daily_etf_analysis

def scan_radar_80plus(min_score: int = 80, top_near: int = 8) -> dict:
    """掃描全池台股主流 ETF（儀表板 + 觀察池 + 自動掃描池），自動找出進場評分 >= min_score 的標的"""
    config = get_env_config()
    pool = {}
    for code, meta in ETF_LIST.items():
        pool[code] = {**meta, "source": "儀表板監控"}
    for code, meta in WATCHLIST_ETF.items():
        if code not in pool:
            pool[code] = {**meta, "source": "觀察候選池"}
    for code, meta in RADAR_EXTRA_ETF.items():
        if code not in pool:
            pool[code] = {**meta, "source": "自動發掘"}

    # 一次批次抓取 Yahoo 奇摩即時報價減少漏算與延遲
    rt_map = {}
    try:
        rt_map = get_yahoo_tw_realtime([m["yf"] for m in pool.values()])
    except Exception:
        rt_map = {}

    all_rows = []
    for code, meta in pool.items():
        try:
            rt_entry = rt_map.get(code) or {}
            rt_price = rt_entry.get("price", 0.0) if rt_entry.get("price", 0.0) > 0 else 0.0
            rt_date = rt_entry.get("trade_date")
            weekly = get_weekly_indicators(meta["yf"], meta, config=config, realtime_price=rt_price, trade_date=rt_date)
            if not weekly:
                continue
            daily = get_historical_and_indicators(
                meta["yf"], config, df_daily=weekly.get("df_daily"), realtime_price=rt_price, trade_date=rt_date
            )
            _merge_daily_into_weekly(weekly, daily)
            ev = evaluate_etf_entry(code, meta, weekly, config)

            risk_note = ""
            if meta.get("thematic") or (ev["group"] == "high_vol" and weekly["drop_from_high_pct"] >= 35.0):
                risk_note = "⚠️ 高波動主題型：技術面雖深度超跌，仍屬單一產業衛星，僅宜小比例分批試單、勿重押。"

            all_rows.append({
                "code": code,
                "name": meta["name"],
                "theme": meta.get("theme", meta["name"]),
                "source": meta["source"],
                "in_dashboard": code in ETF_LIST,
                "group": ev["group"],
                "group_label": ev["group_label"],
                "price": float(weekly["price"]),
                "high_52w": float(weekly["high_52w"]),
                "drop_pct": float(weekly["drop_from_high_pct"]),
                "weekly_rsi": float(weekly["weekly_RSI"]),
                "daily_rsi": float(ev["daily_rsi"]),
                "weekly_k": float(weekly["weekly_K"]),
                "weekly_d": float(weekly["weekly_D"]),
                "below_ma200": bool(ev["below_ma200"]),
                "score": int(ev["entry_score"]),
                "score_label": ev["score_label"],
                "tier": int(ev["tier"]),
                "entry_style": ev["entry_style"],
                "style_label": ev["style_label"],
                "actionable": bool(ev["actionable"]),
                "triggered_strategies": ev["triggered_strategies"],
                "risk_note": risk_note,
            })
        except Exception as e:
            print(f"[RADAR ERROR] 掃描 {code} 失敗: {e}")

    all_rows.sort(key=lambda x: (x["score"], x["drop_pct"]), reverse=True)
    hits = [r for r in all_rows if r["score"] >= min_score]
    near_hits = [r for r in all_rows if 70 <= r["score"] < min_score][:top_near]

    return sanitize_json_data({
        "scanned_at": now_taipei().isoformat(),
        "min_score": min_score,
        "total_scanned": len(all_rows),
        "hits_count": len(hits),
        "hits": hits,
        "near_hits": near_hits,
    })
