import json
import os
import re
from datetime import datetime
from typing import Any

import requests
import yfinance as yf

from tracker import (
    evaluate_etf_entry,
    get_env_config,
    get_historical_and_indicators,
    get_weekly_indicators,
    get_yahoo_tw_realtime,
    now_taipei,
    sanitize_json_data,
    _clean_ohlc_df,
    _merge_daily_into_weekly,
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PORTFOLIO_FILE = os.path.join(BASE_DIR, "portfolio.json")

# 常見台股 ETF / 個股資產分類字典（未知代號會自動向 Yahoo Finance 偵測 .TW / .TWO）
ASSET_CATALOG: dict[str, dict[str, Any]] = {
    # 台股核心市值型
    "0050":   {"name": "元大台灣50",       "yf": "0050.TW",    "category": "tw_core",     "group": "mid_vol",  "overlap": "tw50",   "note": "追蹤臺灣50指數，規模最大享最低級距內扣費率（約0.095%~0.096%），已於2025/6完成1拆4"},
    "006208": {"name": "富邦台50",         "yf": "006208.TW",  "category": "tw_core",     "group": "mid_vol",  "overlap": "tw50",   "note": "追蹤臺灣50指數（與0050級距相同，因規模較小實際內扣約0.14%~0.1425%）"},
    "00692":  {"name": "富邦公司治理",     "yf": "00692.TW",   "category": "tw_core",     "group": "mid_vol",  "overlap": "tw_lg",  "note": "台股大型權值＋公司治理篩選"},
    "00850":  {"name": "元大臺灣ESG永續",  "yf": "00850.TW",   "category": "tw_core",     "group": "mid_vol",  "overlap": "tw_lg",  "note": "台股大型永續權值"},
    "0051":   {"name": "元大中型100",      "yf": "0051.TW",    "category": "tw_core",     "group": "mid_vol",  "overlap": "",       "note": "台股中型成長股"},
    # 台股高股息／低波防禦
    "00713":  {"name": "元大台灣高息低波", "yf": "00713.TW",   "category": "tw_dividend", "group": "low_vol",  "overlap": "",       "note": "具低波動因子篩選，空頭較抗跌"},
    "00878":  {"name": "國泰永續高股息",   "yf": "00878.TW",   "category": "tw_dividend", "group": "low_vol",  "overlap": "",       "note": "季配息高股息核心"},
    "0056":   {"name": "元大高股息",       "yf": "0056.TW",    "category": "tw_dividend", "group": "mid_vol",  "overlap": "",       "note": "高股息代表標的"},
    "00919":  {"name": "群益台灣精選高息", "yf": "00919.TW",   "category": "tw_dividend", "group": "mid_vol",  "overlap": "",       "note": "精選高殖利率台股"},
    "00929":  {"name": "復華台灣科技優息", "yf": "00929.TW",   "category": "tw_dividend", "group": "mid_vol",  "overlap": "",       "note": "偏科技股之月配高息"},
    # 美股／全球寬基與成長
    "00646":  {"name": "元大S&P500",       "yf": "00646.TW",   "category": "global_eq",   "group": "low_vol",  "overlap": "sp500",  "note": "追蹤美國標普500指數（與00858高度重疊）"},
    "00858":  {"name": "永豐美國500大",    "yf": "00858.TWO",  "category": "global_eq",   "group": "low_vol",  "overlap": "sp500",  "note": "追蹤美國大型500大企業（與00646高度重疊）"},
    "00924":  {"name": "復華S&P500成長",   "yf": "00924.TW",   "category": "global_eq",   "group": "mid_vol",  "overlap": "sp500",  "note": "美股大型成長龍頭"},
    "00662":  {"name": "富邦NASDAQ",       "yf": "00662.TW",   "category": "global_eq",   "group": "high_vol", "overlap": "us_tech","note": "那斯達克100科技成長"},
    "00830":  {"name": "國泰費城半導體",   "yf": "00830.TW",   "category": "global_eq",   "group": "high_vol", "overlap": "us_tech","note": "美國半導體高波動衛星"},
    "00757":  {"name": "統一FANG+",        "yf": "00757.TW",   "category": "global_eq",   "group": "high_vol", "overlap": "us_tech","note": "美股十大科技巨頭"},
    "00762":  {"name": "元大全球AI",       "yf": "00762.TW",   "category": "global_eq",   "group": "high_vol", "overlap": "us_tech","note": "全球AI概念"},
    "00916":  {"name": "國泰全球品牌50",   "yf": "00916.TW",   "category": "global_eq",   "group": "mid_vol",  "overlap": "",       "note": "全球跨產業龍頭品牌"},
    "00926":  {"name": "凱基全球菁英55",   "yf": "00926.TW",   "category": "global_eq",   "group": "mid_vol",  "overlap": "",       "note": "全球跨產業精選"},
    "00645":  {"name": "富邦日本",         "yf": "00645.TW",   "category": "global_eq",   "group": "mid_vol",  "overlap": "",       "note": "日本東證核心"},
    # 債券防禦
    "00933B": {"name": "國泰10Y+金融債",   "yf": "00933B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "長天期投資級金融債，具利率波動風險與配息緩衝"},
    "00772B": {"name": "中信高評級公司債", "yf": "00772B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "高評級投資等級公司債"},
    "00719B": {"name": "元大美債1-3年",    "yf": "00719B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "短天期美債，適合當現金加碼子彈桶"},
    "00679B": {"name": "元大美債20年",     "yf": "00679B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "長天期美國公債（利率波動較大）"},
    "00687B": {"name": "國泰20年美債",     "yf": "00687B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "長天期美國公債（利率波動較大）"},
    "00751B": {"name": "元大AAA至A公司債", "yf": "00751B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "投資等級公司債"},
    "00720B": {"name": "元大投資級公司債", "yf": "00720B.TWO", "category": "bond",        "group": "bond",     "overlap": "",       "note": "投資等級公司債"},
    # 常見台股個股
    "3706":   {"name": "神達",             "yf": "3706.TW",    "category": "single_stock", "group": "high_vol", "overlap": "",      "note": "伺服器／電子代工個股，波動高於大盤ETF"},
    "2330":   {"name": "台積電",           "yf": "2330.TW",    "category": "single_stock", "group": "mid_vol",  "overlap": "tw50",  "note": "台股權王（已佔0050/006208高權重）"},
    "2317":   {"name": "鴻海",             "yf": "2317.TW",    "category": "single_stock", "group": "mid_vol",  "overlap": "",      "note": "電子代工龍頭個股"},
    "2454":   {"name": "聯發科",           "yf": "2454.TW",    "category": "single_stock", "group": "high_vol", "overlap": "",      "note": "IC設計龍頭個股"},
}

CATEGORY_META: dict[str, dict[str, str]] = {
    "tw_core":      {"label": "台股核心市值型", "color": "#6366f1"},
    "tw_dividend":  {"label": "台股高息／低波", "color": "#38bdf8"},
    "global_eq":    {"label": "美股／全球股票", "color": "#a855f7"},
    "bond":         {"label": "債券防禦資產",   "color": "#10b981"},
    "single_stock": {"label": "台股單一個股",   "color": "#f97316"},
}

PROFILE_TARGETS: dict[str, dict[str, Any]] = {
    "balanced": {
        "label": "穩健平衡（推薦）",
        "targets": {"tw_core": 40.0, "tw_dividend": 15.0, "global_eq": 30.0, "bond": 15.0, "single_stock": 0.0},
        "max_single_stock_pct": 10.0,
        "suggest_eq": "00646 / 00858 / 00916",
        "suggest_bond": "00933B / 00772B / 00719B",
    },
    "growth": {
        "label": "積極成長",
        "targets": {"tw_core": 40.0, "tw_dividend": 5.0, "global_eq": 45.0, "bond": 10.0, "single_stock": 0.0},
        "max_single_stock_pct": 15.0,
        "suggest_eq": "00646 / 00662 / 00858 / 00916",
        "suggest_bond": "00719B / 00933B",
    },
    "defensive": {
        "label": "防禦收息",
        "targets": {"tw_core": 25.0, "tw_dividend": 30.0, "global_eq": 20.0, "bond": 25.0, "single_stock": 0.0},
        "max_single_stock_pct": 8.0,
        "suggest_eq": "00646 / 00916",
        "suggest_bond": "00772B / 00933B / 00719B",
    },
}


def normalize_code(code: str) -> str:
    """標準化股票代號（去除空白與 .TW/.TWO 後綴並轉大寫）"""
    raw = (code or "").strip().upper()
    for suffix in (".TWO", ".TW"):
        if raw.endswith(suffix):
            raw = raw[: -len(suffix)]
    return raw


def infer_asset_meta(code: str) -> dict[str, Any]:
    """依代號推斷資產分類與 Yahoo Finance 符號"""
    c = normalize_code(code)
    if c in ASSET_CATALOG:
        return {**ASSET_CATALOG[c], "code": c}
    if c.endswith("B") and c.startswith("00"):
        return {
            "code": c, "name": c, "yf": f"{c}.TWO", "category": "bond",
            "group": "bond", "overlap": "", "note": "債券型 ETF",
        }
    if c.startswith("00"):
        return {
            "code": c, "name": c, "yf": f"{c}.TW", "category": "tw_core",
            "group": "mid_vol", "overlap": "", "note": "ETF 標的",
        }
    return {
        "code": c, "name": c, "yf": f"{c}.TW", "category": "single_stock",
        "group": "high_vol", "overlap": "", "note": "台股個股",
    }


def load_portfolio() -> dict[str, Any]:
    """讀取持股清單（優先順序：portfolio.json -> Render 環境變數 PORTFOLIO_JSON -> 空清單）"""
    if os.path.exists(PORTFOLIO_FILE):
        try:
            with open(PORTFOLIO_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict) and isinstance(data.get("holdings"), list):
                    return data
        except Exception as e:
            print(f"[PORTFOLIO ERROR] 讀取 {PORTFOLIO_FILE} 失敗: {e}")

    env_raw = os.getenv("PORTFOLIO_JSON", "").strip()
    if env_raw:
        try:
            parsed = json.loads(env_raw)
            if isinstance(parsed, list):
                return {"holdings": parsed, "profile": "balanced", "updated_at": ""}
            if isinstance(parsed, dict) and isinstance(parsed.get("holdings"), list):
                return parsed
        except Exception as e:
            print(f"[PORTFOLIO ERROR] 解析環境變數 PORTFOLIO_JSON 失敗: {e}")

    return {"holdings": [], "profile": "balanced", "updated_at": ""}


def save_portfolio(holdings: list[dict[str, Any]], profile: str = "balanced") -> dict[str, Any]:
    """驗證並儲存持股至本地 portfolio.json（已加入 .gitignore 不會上傳至公開 Repo）"""
    clean_holdings = []
    for item in holdings:
        code = normalize_code(item.get("code", ""))
        if not code:
            continue
        try:
            shares = float(item.get("shares", 0))
        except (TypeError, ValueError):
            continue
        if shares <= 0:
            continue
        avg_cost = item.get("avg_cost")
        cost_val = None
        if avg_cost not in (None, "", 0, "0"):
            try:
                c = float(avg_cost)
                if c > 0:
                    cost_val = round(c, 4)
            except (TypeError, ValueError):
                cost_val = None
        name = (item.get("name") or "").strip() or infer_asset_meta(code)["name"]
        clean_holdings.append({
            "code": code,
            "name": name,
            "shares": round(shares, 4) if shares % 1 else int(shares),
            "avg_cost": cost_val,
        })

    if profile not in PROFILE_TARGETS:
        profile = "balanced"

    payload = {
        "holdings": clean_holdings,
        "profile": profile,
        "updated_at": now_taipei().isoformat(),
    }
    try:
        with open(PORTFOLIO_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"[PORTFOLIO ERROR] 寫入 {PORTFOLIO_FILE} 失敗: {e}")
    return payload


def parse_batch_holdings_text(text: str) -> list[dict[str, Any]]:
    """解析批次貼上文字（例如：0050 5304 或 0050,5304,80）"""
    parsed = []
    for line in (text or "").splitlines():
        cleaned = line.strip()
        if not cleaned or cleaned.startswith("#"):
            continue
        parts = [p for p in re.split(r"[\s,，\t]+", cleaned) if p]
        if len(parts) < 2:
            continue
        code = normalize_code(parts[0])
        try:
            shares = float(parts[1].replace(",", ""))
        except ValueError:
            continue
        if not code or shares <= 0:
            continue
        avg_cost = None
        if len(parts) >= 3:
            try:
                c = float(parts[2].replace(",", ""))
                if c > 0:
                    avg_cost = c
            except ValueError:
                pass
        parsed.append({"code": code, "shares": shares, "avg_cost": avg_cost})
    return parsed


def _fetch_live_quote_yahoo(yf_symbol: str) -> tuple[float, str]:
    """優先透過 Yahoo 奇摩股市即時 API 取得最新價格，失敗再回退至 Yahoo Finance chart API（支援 .TW / .TWO）"""
    candidates = [yf_symbol]
    base = yf_symbol.split(".")[0]
    if yf_symbol.endswith(".TW"):
        candidates.append(f"{base}.TWO")
    elif yf_symbol.endswith(".TWO"):
        candidates.append(f"{base}.TW")

    try:
        yh_map = get_yahoo_tw_realtime(candidates)
        entry = yh_map.get(normalize_code(base))
        if entry and entry.get("price", 0) > 0:
            return float(entry["price"]), yf_symbol
    except Exception:
        pass

    headers = {"User-Agent": "Mozilla/5.0"}
    for sym in candidates:
        try:
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range=5d&interval=1d"
            resp = requests.get(url, headers=headers, timeout=8)
            if resp.status_code != 200:
                continue
            results = resp.json().get("chart", {}).get("result") or []
            if not results:
                continue
            meta = results[0].get("meta") or {}
            price = meta.get("regularMarketPrice")
            if price and float(price) > 0:
                return float(price), sym
        except Exception:
            continue
    return 0.0, yf_symbol


def analyze_portfolio(
    holdings: list[dict[str, Any]],
    profile: str = "balanced",
    fetch_market_data: bool = True,
    price_overrides: dict[str, float] | None = None,
    budget: float = 20000.0,
) -> dict[str, Any]:
    """分析持股配置、重疊風險、集中度、技術位階與具體再平衡行動建議"""
    if profile not in PROFILE_TARGETS:
        profile = "balanced"
    profile_cfg = PROFILE_TARGETS[profile]
    targets = profile_cfg["targets"]
    config = get_env_config()

    rows = []
    total_value = 0.0
    total_cost = 0.0
    has_any_cost = False
    category_values: dict[str, float] = {k: 0.0 for k in CATEGORY_META}
    overlap_buckets: dict[str, list[dict[str, Any]]] = {}

    for item in holdings:
        code = normalize_code(item.get("code", ""))
        shares = float(item.get("shares", 0) or 0)
        if not code or shares <= 0:
            continue

        meta = infer_asset_meta(code)
        avg_cost = item.get("avg_cost")
        cost_val = float(avg_cost) if avg_cost not in (None, "", 0, "0") and float(avg_cost) > 0 else None
        yf_symbol = meta["yf"]
        price = 0.0
        drop_pct = None
        weekly_rsi = None
        entry_score = None
        score_label = ""
        entry_style = ""
        signal_actionable = False
        below_ma200 = None

        if price_overrides and code in price_overrides:
            price = float(price_overrides[code])
        elif fetch_market_data:
            price, yf_symbol = _fetch_live_quote_yahoo(yf_symbol)
            try:
                weekly = get_weekly_indicators(yf_symbol, meta, config=config, realtime_price=price)
                if weekly:
                    daily = get_historical_and_indicators(
                        yf_symbol, config, df_daily=weekly.get("df_daily"), realtime_price=price
                    )
                    _merge_daily_into_weekly(weekly, daily)
                    if price <= 0:
                        price = float(weekly["price"])
                    ev = evaluate_etf_entry(code, meta, weekly, config)
                    drop_pct = float(weekly["drop_from_high_pct"])
                    weekly_rsi = float(weekly["weekly_RSI"])
                    entry_score = ev["entry_score"]
                    score_label = ev["score_label"]
                    entry_style = ev["entry_style"]
                    signal_actionable = ev["actionable"]
                    below_ma200 = ev["below_ma200"]
            except Exception as e:
                print(f"[PORTFOLIO INDICATOR WARN] {code} 指標計算略過: {e}")

        if price <= 0 and cost_val:
            price = cost_val

        market_value = shares * price
        total_value += market_value
        cat = meta["category"]
        category_values[cat] = category_values.get(cat, 0.0) + market_value

        pnl = None
        pnl_pct = None
        if cost_val is not None:
            has_any_cost = True
            cost_total = shares * cost_val
            total_cost += cost_total
            pnl = market_value - cost_total
            pnl_pct = (pnl / cost_total * 100) if cost_total > 0 else 0.0

        row = {
            "code": code,
            "name": (item.get("name") or "").strip() or meta["name"],
            "yf": yf_symbol,
            "shares": round(shares, 4) if shares % 1 else int(shares),
            "avg_cost": cost_val,
            "price": price,
            "market_value": market_value,
            "weight_pct": 0.0,
            "pnl": pnl,
            "pnl_pct": pnl_pct,
            "category": cat,
            "category_label": CATEGORY_META[cat]["label"],
            "category_color": CATEGORY_META[cat]["color"],
            "overlap": meta.get("overlap", ""),
            "note": meta.get("note", ""),
            "drop_from_high_pct": drop_pct,
            "weekly_rsi": weekly_rsi,
            "entry_score": entry_score,
            "score_label": score_label,
            "entry_style": entry_style,
            "signal_actionable": signal_actionable,
            "below_ma200": below_ma200,
            "holding_advice": "",
        }
        rows.append(row)
        if row["overlap"]:
            overlap_buckets.setdefault(row["overlap"], []).append(row)

    # 計算權重並排序
    if total_value > 0:
        for r in rows:
            r["weight_pct"] = (r["market_value"] / total_value) * 100.0
    rows.sort(key=lambda x: x["market_value"], reverse=True)

    # 配置比例彙整（實際 vs 目標）
    allocation = []
    for cat_key, meta_c in CATEGORY_META.items():
        val = category_values.get(cat_key, 0.0)
        actual_pct = (val / total_value * 100.0) if total_value > 0 else 0.0
        target_pct = float(targets.get(cat_key, 0.0))
        gap_pct = actual_pct - target_pct
        gap_amount = (gap_pct / 100.0) * total_value
        allocation.append({
            "category": cat_key,
            "label": meta_c["label"],
            "color": meta_c["color"],
            "value": val,
            "actual_pct": actual_pct,
            "target_pct": target_pct,
            "gap_pct": gap_pct,
            "gap_amount": gap_amount,
        })

    # 產生健檢警示與再平衡行動建議
    warnings = []
    actions = []
    health_score = 100

    # 1. 重疊標的檢查
    overlap_labels = {
        "tw50": "臺灣 50 指數（台股核心大型股）",
        "sp500": "美國 S&P 500 大型股",
        "us_tech": "美股科技／半導體高集中族群",
    }
    for ok, items_o in overlap_buckets.items():
        if len(items_o) >= 2:
            codes_str = " + ".join(x["code"] for x in items_o)
            combined_pct = sum(x["weight_pct"] for x in items_o)
            combined_val = sum(x["market_value"] for x in items_o)
            label_o = overlap_labels.get(ok, ok)
            warnings.append({
                "level": "warning",
                "title": f"高度重疊：{codes_str}（合計 {combined_pct:.1f}%／${combined_val:,.0f}）",
                "detail": f"兩者皆追蹤或高度集中於「{label_o}」，建議保留現有部位不用急賣，但未來新資金集中投入單一較低費率或流動性佳的標的即可。",
            })
            health_score -= 6

    # 2. 單一個股集中風險
    max_single_limit = float(profile_cfg["max_single_stock_pct"])
    for r in rows:
        if r["category"] == "single_stock" and r["weight_pct"] > max_single_limit:
            warnings.append({
                "level": "danger",
                "title": f"單一個股集中偏高：{r['code']} {r['name']}（{r['weight_pct']:.1f}%）",
                "detail": f"超過目前風險設定建議上限 {max_single_limit:.0f}%。個股波動與單一公司風險明顯高於 ETF，建議暫停加碼該股，或逢反彈適度分批降到 {max_single_limit:.0f}% 以內。",
            })
            health_score -= 12

    # 3. 台股區域過度集中檢查
    tw_pct = (
        category_values["tw_core"] + category_values["tw_dividend"] + category_values["single_stock"]
    ) / total_value * 100.0 if total_value > 0 else 0.0
    if total_value > 0 and tw_pct >= 75.0:
        warnings.append({
            "level": "warning",
            "title": f"台股資產區域集中偏高（合計 {tw_pct:.1f}%）",
            "detail": f"目前近 {tw_pct:.0f}% 資產押在台灣市場（含台積電與台股個股），若台股回檔波動會較大；建議用新資金逐步補強美股／全球寬基（如 {profile_cfg['suggest_eq']}）。",
        })
        health_score -= 10

    # 4. 針對目標配置的再平衡建議（新資金導向）
    for a in allocation:
        if total_value <= 0:
            break
        if a["category"] == "single_stock":
            continue
        if a["gap_pct"] <= -5.0:
            need_amt = abs(a["gap_amount"])
            hint_tickers = (
                profile_cfg["suggest_eq"] if a["category"] == "global_eq"
                else (profile_cfg["suggest_bond"] if a["category"] == "bond" else "")
            )
            extra = f"（可優先參考：{hint_tickers}）" if hint_tickers else ""
            actions.append({
                "priority": "high" if a["gap_pct"] <= -12.0 else "medium",
                "title": f"優先用新資金補強「{a['label']}」",
                "detail": f"目前 {a['actual_pct']:.1f}% vs 目標 {a['target_pct']:.0f}%，缺口約 ${need_amt:,.0f}{extra}。",
            })
            if a["category"] in ("global_eq", "bond"):
                health_score -= 8 if a["gap_pct"] <= -12.0 else 4
        elif a["gap_pct"] >= 10.0:
            actions.append({
                "priority": "low",
                "title": f"暫緩加碼「{a['label']}」",
                "detail": f"目前 {a['actual_pct']:.1f}% 已高於目標 {a['target_pct']:.0f}%（超配 {a['gap_pct']:+.1f}%／約 ${a['gap_amount']:,.0f}），建議將新扣款改導向低配類別，無需急賣。",
            })
            health_score -= 5

    # 5. 結合技術面訊號給每一檔持股簡短建議
    for r in rows:
        cat_info = next((a for a in allocation if a["category"] == r["category"]), None)
        cat_gap = cat_info["gap_pct"] if cat_info else 0.0
        if r["category"] == "single_stock" and r["weight_pct"] > max_single_limit:
            r["holding_advice"] = "單股超配・暫緩加碼"
        elif r["code"] == "0050" and any(x["code"] == "006208" for x in rows):
            r["holding_advice"] = "內扣更低・新資金優先集中"
        elif r["code"] == "006208" and any(x["code"] == "0050" for x in rows):
            r["holding_advice"] = "與0050重疊・續抱免急賣"
        elif cat_gap <= -5.0:
            if r["signal_actionable"]:
                r["holding_advice"] = "低配且達買點・優先加碼"
            else:
                r["holding_advice"] = "資產低配・新資金優先補"
        elif r["signal_actionable"]:
            r["holding_advice"] = "技術面低檔・留意超配控管"
        elif cat_gap >= 10.0:
            r["holding_advice"] = "類別偏高・續抱暫緩加碼"
        else:
            r["holding_advice"] = "核心續抱・維持紀律"

    health_score = max(0, min(100, int(round(health_score))))
    if health_score >= 85:
        health_label = "配置均衡健康"
    elif health_score >= 70:
        health_label = "整體穩健，可微調再平衡"
    elif health_score >= 55:
        health_label = "略有集中，建議新資金分散"
    else:
        health_label = "集中風險偏高，建議逐步調整"

    # 找出目前持有標的中「技術面分數最高、且不超配過重」的加碼候選
    buy_candidates = [
        r for r in rows
        if r["category"] != "single_stock" and r["signal_actionable"]
    ]
    buy_candidates.sort(key=lambda x: (x["entry_score"] or 0), reverse=True)
    if buy_candidates:
        best = buy_candidates[0]
        actions.append({
            "priority": "info",
            "title": f"現有持股技術面最便宜：{best['code']} {best['name']}",
            "detail": f"距 52 週高點 -{best['drop_from_high_pct']:.1f}%、進場評分 {best['entry_score']}/100（{best['score_label']}）。",
        })

    if not warnings and total_value > 0:
        warnings.append({
            "level": "ok",
            "title": "未偵測到明顯集中或重疊風險",
            "detail": "各資產類別與單一個股佔比均在合理範圍內，維持定期定額與再平衡紀律即可。",
        })

    total_pnl = (total_value - total_cost) if has_any_cost else None
    total_pnl_pct = ((total_value - total_cost) / total_cost * 100.0) if (has_any_cost and total_cost > 0) else None

    # 6. 依目前持股缺口與投入預算試算建議買進金額與股數（排除單一個股與已超配類別）
    budget_val = max(0.0, float(budget or 0.0))
    buy_plan = []
    if budget_val > 0 and total_value > 0:
        underweight_cats = [
            a for a in allocation
            if a["category"] != "single_stock" and a["gap_amount"] < -100.0
        ]
        if underweight_cats:
            total_gap = sum(abs(a["gap_amount"]) for a in underweight_cats)
            default_picks = {
                "tw_core": "0050",
                "tw_dividend": "00878",
                "global_eq": "00646",
                "bond": "00933B",
            }
            for a in sorted(underweight_cats, key=lambda x: x["gap_amount"]):
                cat = a["category"]
                alloc_amt = budget_val * (abs(a["gap_amount"]) / total_gap)
                if alloc_amt < 500:
                    continue
                # 若該類別已持有標的，優先集中至內扣低／分數最高的既有標的，避免越買越散
                cat_rows = [r for r in rows if r["category"] == cat and r["price"] > 0]
                if cat == "tw_core":
                    pick = next((r for r in cat_rows if r["code"] == "0050"), None) or (cat_rows[0] if cat_rows else None)
                elif cat == "global_eq":
                    # 若同時有 00646 / 00858，優先集中在較低費率或分數高者
                    pick = next((r for r in cat_rows if r["code"] == "00646"), None) or (cat_rows[0] if cat_rows else None)
                elif cat == "bond":
                    pick = next((r for r in cat_rows if r["code"] == "00933B"), None) or (cat_rows[0] if cat_rows else None)
                elif cat_rows:
                    pick = max(cat_rows, key=lambda x: (x["entry_score"] or 0))
                else:
                    pick = None

                if pick:
                    pick_code = pick["code"]
                    pick_name = pick["name"]
                    pick_price = float(pick["price"])
                    pick_score = pick["entry_score"]
                    pick_style = pick["entry_style"]
                else:
                    pick_code = default_picks.get(cat, "")
                    pick_meta = infer_asset_meta(pick_code)
                    pick_name = pick_meta["name"]
                    pick_price = float(price_overrides.get(pick_code, 0.0)) if price_overrides else 0.0
                    if pick_price <= 0 and fetch_market_data and pick_code:
                        live_p, _ = _fetch_live_quote_yahoo(pick_meta["yf"])
                        pick_price = float(live_p or 0.0)
                    pick_score = None
                    pick_style = ""

                est_shares = int(alloc_amt // pick_price) if pick_price > 0 else 0
                style_tip = "右側轉強可單筆" if pick_style == "right_side" else ("左側建議拆2筆分批" if pick_style == "left_side" else "依紀律定期定額")
                buy_plan.append({
                    "category": cat,
                    "category_label": a["label"],
                    "category_color": a["color"],
                    "code": pick_code,
                    "name": pick_name,
                    "price": pick_price,
                    "allocated_amount": round(alloc_amt),
                    "estimated_shares": est_shares,
                    "gap_amount": round(abs(a["gap_amount"])),
                    "weight_share_pct": round((alloc_amt / budget_val) * 100.0, 1),
                    "entry_score": pick_score,
                    "reason": f"缺口約 ${abs(a['gap_amount']):,.0f}（{a['actual_pct']:.1f}% → 目標 {a['target_pct']:.0f}%）｜{style_tip}",
                })

    return sanitize_json_data({
        "profile": profile,
        "profile_label": profile_cfg["label"],
        "profiles": {k: {"label": v["label"], "targets": v["targets"]} for k, v in PROFILE_TARGETS.items()},
        "holdings_count": len(rows),
        "total_value": total_value,
        "total_cost": total_cost if has_any_cost else None,
        "total_pnl": total_pnl,
        "total_pnl_pct": total_pnl_pct,
        "tw_exposure_pct": tw_pct,
        "health_score": health_score,
        "health_label": health_label,
        "allocation": allocation,
        "warnings": warnings,
        "actions": actions,
        "budget": budget_val,
        "buy_plan": buy_plan,
        "holdings": rows,
        "analyzed_at": now_taipei().isoformat(),
    })
