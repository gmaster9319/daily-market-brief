import io
import re
import sys
import csv
import html
import json
import time
import calendar
import datetime
from pathlib import Path
import requests
import yfinance as yf
import feedparser
from google import genai
from google.genai import types
from playwright.sync_api import sync_playwright

# 讓 GitHub Actions 即時印出 Log，不緩衝到最後
sys.stdout.reconfigure(line_buffering=True)

# 台灣時間 (UTC+8)
tz_tw = datetime.timezone(datetime.timedelta(hours=8))
now_tw = datetime.datetime.now(tz_tw)
now_utc = datetime.datetime.now(datetime.timezone.utc)
today_str = now_tw.strftime("%Y/%m/%d")
today_md = now_tw.strftime("%m/%d")
weekday_map = ["一", "二", "三", "四", "五", "六", "日"]
weekday_str = weekday_map[now_tw.weekday()]
is_monday = (now_tw.weekday() == 0)

MODELS = ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"]
HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
}

RSS_FEEDS = [
    ("Google財經", "https://news.google.com/rss/search?q=%E5%8F%B0%E8%82%A1+OR+%E7%BE%8E%E8%82%A1+OR+%E8%B2%BB%E5%8D%8A+OR+%E8%81%AF%E6%BA%96%E6%9C%83+OR+PCE+OR+CPI&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"),
    ("Google科技", "https://news.google.com/rss/search?q=%E5%8F%B0%E7%A9%8D%E9%9B%BB+OR+%E8%BC%9D%E9%81%94+OR+AI%E4%BC%BA%E6%9C%8D%E5%99%A8+OR+%E9%97%9C%E7%A8%85+OR+%E5%A4%96%E8%B3%87&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"),
    ("Yahoo台股", "https://tw.stock.yahoo.com/rss?category=tw-market"),
    ("Yahoo國際", "https://tw.stock.yahoo.com/rss?category=intl-markets"),
    ("CNBC", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"),
]

TW_EVENT_PREVIEW_RSS = (
    "https://news.google.com/rss/search?"
    "q=(%E5%8F%B0%E8%82%A1+OR+%E5%8F%B0%E7%81%A3)+AND+(%E6%9C%AC%E9%80%B1%E5%A4%A7%E4%BA%8B+OR+%E4%B8%8B%E9%80%B1%E7%84%A6%E9%BB%9E+OR+%E6%B3%95%E8%AA%AA%E6%9C%83+OR+%E9%81%B8%E8%88%89+OR+%E5%A4%AE%E8%A1%8C+OR+%E8%B2%A1%E7%B6%93%E8%A1%8C%E4%BA%8B%E6%9B%86)"
    "&hl=zh-TW&gl=TW&ceid=TW:zh-Hant"
)


def classify_move(pct):
    if pct >= 2.0:
        return "大漲"
    if pct >= 0.5:
        return "收漲"
    if pct > 0.05:
        return "小漲"
    if pct <= -2.5:
        return "重挫"
    if pct <= -1.0:
        return "走弱"
    if pct < -0.05:
        return "小跌"
    return "平盤"


def fetch_quote(symbol, name, is_us=True, is_yield=False, show_pts=False, lock_prev_close_intraday=False):
    if now_tw.weekday() == 0:
        expected_us_date = (now_tw - datetime.timedelta(days=3)).date()
    elif now_tw.weekday() == 6:
        expected_us_date = (now_tw - datetime.timedelta(days=2)).date()
    else:
        expected_us_date = (now_tw - datetime.timedelta(days=1)).date()

    try:
        hist = yf.Ticker(symbol).history(period="7d")
        if hist is None or hist.empty:
            raise ValueError("Empty history")
        hist = hist.dropna(subset=["Close"])
        if hist.empty:
            raise ValueError("No valid close prices")

        if lock_prev_close_intraday and len(hist) >= 2:
            if hist.index[-1].date() == now_tw.date() and (now_tw.hour < 13 or (now_tw.hour == 13 and now_tw.minute < 35)):
                hist = hist.iloc[:-1]

        last_val = float(hist["Close"].iloc[-1])
        last_date = hist.index[-1].date()

        if is_us and last_date < expected_us_date:
            return {
                "name": name,
                "value": "休市",
                "change": f"前收 {last_date.strftime('%m/%d')}",
                "pts": "",
                "status": "休市",
                "trend": "flat",
                "is_extreme": False,
                "pct_num": 0.0,
                "date": last_date.strftime("%m/%d"),
            }

        prev_val = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else last_val
        diff = last_val - prev_val
        pct = (diff / prev_val * 100.0) if prev_val else 0.0

        if is_yield:
            val_str = f"{last_val:.2f}%"
            chg_str = f"{diff * 100.0:+.1f} bps"
            pts_str = ""
        else:
            val_str = f"{last_val:,.2f}"
            chg_str = f"{pct:+.2f}%"
            pts_str = f"({diff:+,.0f}點)" if (show_pts and abs(diff) >= 1) else ""

        trend = "up" if pct > 0.01 else ("down" if pct < -0.01 else "flat")
        return {
            "name": name,
            "value": val_str,
            "change": chg_str,
            "pts": pts_str,
            "status": classify_move(pct),
            "trend": trend,
            "is_extreme": abs(pct) >= 2.5,
            "pct_num": abs(pct),
            "date": last_date.strftime("%m/%d"),
        }
    except Exception as e:
        print(f"[WARN] Quote failed for {symbol} ({name}): {e}")
        return {
            "name": name,
            "value": "暫無報價",
            "change": "--",
            "pts": "",
            "status": "待更新",
            "trend": "flat",
            "is_extreme": False,
            "pct_num": 0.0,
            "date": "--",
        }


def fetch_twse_index():
    """優先直連證交所 FMTQIK 官方 API 抓台灣加權指數，避免 yfinance 更新延遲"""
    try:
        r = requests.get(
            "https://www.twse.com.tw/rwd/zh/afterTrading/FMTQIK?response=json",
            headers=HTTP_HEADERS,
            timeout=15,
        )
        r.raise_for_status()
        j = r.json()
        if j.get("stat") != "OK" or not j.get("data"):
            raise ValueError(f"TWSE FMTQIK stat={j.get('stat')}")

        last_row = j["data"][-1]
        date_parts = str(last_row[0]).strip().split("/")
        d_fmt = f"{int(date_parts[1]):02d}/{int(date_parts[2]):02d}" if len(date_parts) == 3 else "--"

        last_val = float(str(last_row[4]).replace(",", ""))
        diff = float(str(last_row[5]).replace(",", ""))
        prev_val = last_val - diff
        pct = (diff / prev_val * 100.0) if prev_val else 0.0
        trend = "up" if pct > 0.01 else ("down" if pct < -0.01 else "flat")

        return {
            "name": "台灣加權指數",
            "value": f"{last_val:,.2f}",
            "change": f"{pct:+.2f}%",
            "pts": f"({diff:+,.0f}點)" if abs(diff) >= 1 else "",
            "status": classify_move(pct),
            "trend": trend,
            "is_extreme": abs(pct) >= 2.5,
            "pct_num": abs(pct),
            "date": d_fmt,
        }
    except Exception as e:
        print(f"[WARN] TWSE FMTQIK failed, fallback to yfinance: {e}")
        return fetch_quote("^TWII", "台灣加權指數", is_us=False, show_pts=True, lock_prev_close_intraday=True)


def fetch_twse_spot():
    """證交所三大法人現貨買賣超，遇跨月初或暫時空值自動帶 type=day&dayDate 往回推最多 5 天重試"""
    candidate_urls = ["https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json"]
    for offset in range(1, 6):
        d = (now_tw - datetime.timedelta(days=offset)).strftime("%Y%m%d")
        candidate_urls.append(f"https://www.twse.com.tw/rwd/zh/fund/BFI82U?response=json&type=day&dayDate={d}")

    for url in candidate_urls:
        try:
            r = requests.get(url, headers=HTTP_HEADERS, timeout=15)
            r.raise_for_status()
            j = r.json()
            if j.get("stat") != "OK" or not j.get("data"):
                continue

            d_raw = str(j.get("date", ""))
            d_fmt = f"{d_raw[4:6]}/{d_raw[6:8]}" if len(d_raw) == 8 else ""

            foreign_net = 0.0
            trust_net = 0.0
            dealer_net = 0.0
            total_net = None

            for row in j["data"]:
                name = str(row[0])
                diff = float(str(row[3]).replace(",", "")) / 1e8
                if "外資及陸資" in name and "不含" in name:
                    foreign_net = diff
                elif "投信" in name:
                    trust_net = diff
                elif "自營商" in name and "外資" not in name:
                    dealer_net += diff
                elif "合計" in name:
                    total_net = diff

            if total_net is None:
                total_net = foreign_net + trust_net + dealer_net

            def make_pill(label, val):
                t = "up" if val > 0.01 else ("down" if val < -0.01 else "flat")
                return {"label": label, "value": f"{val:+.1f}億", "trend": t}

            total_trend = "up" if total_net > 0 else ("down" if total_net < 0 else "flat")
            action = "買超" if total_net >= 0 else "賣超"
            return {
                "headline": f"合計{action} {abs(total_net):,.1f} 億",
                "trend": total_trend,
                "date": d_fmt,
                "breakdown": [
                    make_pill("外資", foreign_net),
                    make_pill("投信", trust_net),
                    make_pill("自營商", dealer_net),
                ],
            }
        except Exception as e:
            print(f"[WARN] TWSE spot attempt failed ({url}): {e}")
            time.sleep(1)

    return {
        "headline": "暫無資料",
        "trend": "flat",
        "date": "--",
        "breakdown": [],
    }


def _format_oi_result(net_oi, d_fmt):
    status = "淨多單" if net_oi > 0 else ("淨空單" if net_oi < 0 else "中性")
    is_alert = net_oi <= -40000
    if net_oi <= -100000:
        note = f"資料日 {d_fmt} ・ 突破十萬口警戒"
    elif net_oi <= -40000:
        note = f"資料日 {d_fmt} ・ 逾四萬口高空單警戒"
    else:
        note = f"資料日 {d_fmt} ・ 外資期貨{status}"

    return {
        "title": f"外資台指期{status}",
        "value": f"{abs(net_oi):,}",
        "unit": "口",
        "badge": "警戒" if is_alert else status,
        "is_alert": is_alert,
        "note": note,
        "raw_net": net_oi,
    }


def fetch_taifex_foreign_oi(expected_md=None):
    """比對 OpenAPI 與 CSV 日期，取最新者"""
    candidates = []

    try:
        r = requests.get(
            "https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate",
            headers=HTTP_HEADERS,
            timeout=20,
        )
        r.raise_for_status()
        data = r.json()
        matched = []
        for item in data:
            contract = str(item.get("ContractCode") or item.get("Contract") or "")
            trader = str(item.get("Item") or item.get("TraderType") or "")
            if ("臺股期貨" in contract or "台股期貨" in contract or contract.strip() == "TX") and "外資" in trader:
                d_clean = re.sub(r"\D", "", str(item.get("Date", "")))
                matched.append((d_clean, item))

        if matched:
            matched.sort(key=lambda x: x[0])
            d_clean, latest_item = matched[-1]
            raw_net = (
                latest_item.get("NetOiVolume")
                or latest_item.get("NetOpenInterest")
                or latest_item.get("OpenInterestNet")
            )
            if raw_net is None:
                for k, v in latest_item.items():
                    kl = k.lower()
                    if "net" in kl and ("oi" in kl or "open" in kl) and "val" not in kl and "amt" not in kl and "amount" not in kl:
                        raw_net = v
                        break

            if raw_net is not None and str(raw_net).strip() not in ("", "-", "None"):
                net_oi = int(float(str(raw_net).replace(",", "").strip()))
                d_fmt = f"{d_clean[4:6]}/{d_clean[6:8]}" if len(d_clean) == 8 else d_clean
                candidates.append((d_clean, net_oi, d_fmt))
                if expected_md and d_fmt == expected_md:
                    return _format_oi_result(net_oi, d_fmt)
                print(f"[INFO] TAIFEX OpenAPI OI date ({d_fmt}) != expected ({expected_md}), checking CSV...")
    except Exception as e:
        print(f"[WARN] TAIFEX OpenAPI OI failed: {e}")

    end_d = now_tw.date()
    start_d = end_d - datetime.timedelta(days=7)
    payload = {
        "queryStartDate": start_d.strftime("%Y/%m/%d"),
        "queryEndDate": end_d.strftime("%Y/%m/%d"),
        "commodityId": "TXF",
    }
    try:
        r = requests.post(
            "https://www.taifex.com.tw/cht/3/futContractsDateDown",
            data=payload,
            headers=HTTP_HEADERS,
            timeout=20,
        )
        r.raise_for_status()
        text = r.content.decode("cp950", errors="ignore")
        rows = [row for row in csv.reader(io.StringIO(text)) if row]
        if len(rows) >= 2:
            header = [h.strip() for h in rows[0]]
            net_idx = next((i for i, h in enumerate(header) if "多空未平倉口數淨額" in h), 13)
            csv_matched = []
            for row in rows[1:]:
                if len(row) > net_idx:
                    c_name = row[1].strip()
                    t_name = row[2].strip()
                    if ("臺股期貨" in c_name or "台股期貨" in c_name or c_name == "TXF") and "外資" in t_name:
                        parts = row[0].strip().split("/")
                        if len(parts) == 3:
                            d_clean = f"{int(parts[0]):04d}{int(parts[1]):02d}{int(parts[2]):02d}"
                            d_fmt = f"{int(parts[1]):02d}/{int(parts[2]):02d}"
                            net_oi = int(float(row[net_idx].replace(",", "").strip()))
                            csv_matched.append((d_clean, net_oi, d_fmt))
            if csv_matched:
                csv_matched.sort(key=lambda x: x[0])
                print(f"[INFO] TAIFEX CSV OI matched latest: {csv_matched[-1]}")
                candidates.append(csv_matched[-1])
            else:
                print(f"[WARN] TAIFEX CSV OI no match. Header={header[:5]}, Sample={rows[1:3]}")
        else:
            print(f"[WARN] TAIFEX CSV OI empty/short response: {text[:120]}")
    except Exception as e:
        print(f"[WARN] TAIFEX CSV OI fallback failed: {e}")

    if candidates:
        candidates.sort(key=lambda x: x[0])
        _, best_net, best_fmt = candidates[-1]
        return _format_oi_result(best_net, best_fmt)

    return {
        "title": "外資台指期未平倉",
        "value": "暫無",
        "unit": "",
        "badge": "待更新",
        "is_alert": False,
        "note": "期交所資料待更新",
        "raw_net": 0,
    }


def fetch_taifex_night():
    """優先使用 Playwright 讀取 Yahoo 奇摩台指近盤後公開頁面，失敗再退回期交所接口"""
    is_monday_pre = (now_tw.weekday() == 0 and now_tw.hour < 15)
    badge_prefix = "週六收 " if is_monday_pre else ""
    expected_attr_date = now_tw.date()

    # 1. 第一順位：Playwright 開啟 Yahoo 奇摩台指近盤後公開網頁 (WTXP&)
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(user_agent=HTTP_HEADERS["User-Agent"])
            page.goto("https://tw.stock.yahoo.com/future/WTXP%26", wait_until="domcontentloaded", timeout=20000)
            page.wait_for_timeout(3000)
            title = page.title()
            body_text = page.inner_text("body")
            browser.close()

        # 從頁面文字中抓取「台指近盤後」後方的 5 位數點位、漲跌點與漲跌幅
        m = re.search(
            r"WTXP&[\s\S]{0,120}?(\d{2},\d{3}(?:\.\d+)?)\s*([+\-▲▼]?\s*\d[\d,]*(?:\.\d+)?)\s*\(([+\-]?\d+(?:\.\d+)?)%\)",
            body_text,
        )
        if not m:
            # 備用格式：直接找 5 位數點位緊接漲跌與百分比
            m = re.search(
                r"(\d{2},\d{3}(?:\.\d+)?)\s+([+\-▲▼]?\s*\d[\d,]*(?:\.\d+)?)\s*\(([+\-]?\d+(?:\.\d+)?)%\)",
                body_text[:2000],
            )

        if m:
            last_val = float(m.group(1).replace(",", ""))
            raw_diff = m.group(2).replace(",", "").replace(" ", "").replace("▲", "+").replace("▼", "-")
            pct_val = float(m.group(3))
            diff_val = float(raw_diff)
            if pct_val < 0 and diff_val > 0:
                diff_val = -diff_val
            trend = "up" if diff_val > 0 else ("down" if diff_val < 0 else "flat")
            print(f"[INFO] Playwright Yahoo WTXP& ok: {last_val} ({diff_val:+.0f}, {pct_val:+.2f}%)")
            return {
                "value": f"{last_val:,.0f}",
                "unit": "點",
                "badge": f"{badge_prefix}{diff_val:+,.0f}點 ({pct_val:+.2f}%)",
                "trend": trend,
                "is_extreme": abs(pct_val) >= 2.0,
            }
        snippet = re.sub(r"\s+", " ", body_text)[:240]
        print(f"[WARN] Playwright Yahoo WTXP& regex no match. Title={title} | Snippet={snippet}")
    except Exception as e:
        print(f"[WARN] Playwright Yahoo WTXP& failed: {e}")

    # 2. 第二順位：期交所即時報價 API
    if not is_monday_pre:
        try:
            payload = {
                "MarketType": "1",
                "SymbolType": "F",
                "KindID": "1",
                "CID": "TXF",
                "ExpireMonth": "",
                "RowSize": "全部",
                "PageNo": "",
                "SortColumn": "",
                "AscDesc": "A",
            }
            r = requests.post(
                "https://mis.taifex.com.tw/futures/api/getQuoteList",
                json=payload,
                headers={**HTTP_HEADERS, "Content-Type": "application/json"},
                timeout=15,
            )
            r.raise_for_status()
            qlist = r.json().get("RtData", {}).get("QuoteList", [])
            for q in qlist:
                cname = str(q.get("DispCName", ""))
                last_p = str(q.get("CLastPrice", "")).strip()
                if "臺股期貨" in cname and "/" not in cname and "現貨" not in cname and last_p not in ("", "-"):
                    last_val = float(last_p)
                    diff_val = float(q["CDiff"])
                    pct_val = float(q["CDiffRate"])
                    trend = "up" if diff_val > 0 else ("down" if diff_val < 0 else "flat")
                    return {
                        "value": f"{last_val:,.0f}",
                        "unit": "點",
                        "badge": f"{badge_prefix}{diff_val:+,.0f}點 ({pct_val:+.2f}%)",
                        "trend": trend,
                        "is_extreme": abs(pct_val) >= 2.0,
                    }
        except Exception as e:
            print(f"[WARN] TAIFEX MIS night failed: {e}")

    # 3. 第三順位：期交所盤後 CSV（嚴格比對歸屬交易日）
    try:
        q_date = expected_attr_date.strftime("%Y/%m/%d")
        r = requests.post(
            "https://www.taifex.com.tw/cht/3/futDailyMarketDown",
            data={
                "down_type": "1",
                "commodity_id": "TX",
                "queryDate": q_date,
                "MarketCode": "1",
            },
            headers=HTTP_HEADERS,
            timeout=15,
        )
        r.raise_for_status()
        text = r.content.decode("cp950", errors="ignore")
        rows = list(csv.reader(io.StringIO(text)))
        if len(rows) >= 2:
            valid_csv_rows = [
                row for row in rows[1:]
                if len(row) >= 9 and row[0].strip() == q_date and row[1].strip() == "TX" and "/" not in row[2]
                and row[6].replace(",", "").strip() not in ("", "-")
            ]
            if valid_csv_rows:
                valid_csv_rows.sort(key=lambda x: x[2].strip())
                best = valid_csv_rows[0]
                last_val = float(best[6].replace(",", "").strip())
                diff_str = best[7].replace(",", "").replace("▲", "").replace("▼", "-").strip()
                pct_str = best[8].replace("%", "").replace(",", "").replace("▲", "").replace("▼", "-").strip()
                diff_val = float(diff_str) if diff_str not in ("", "-") else 0.0
                pct_val = float(pct_str) if pct_str not in ("", "-") else 0.0
                trend = "up" if diff_val > 0 else ("down" if diff_val < 0 else "flat")
                return {
                    "value": f"{last_val:,.0f}",
                    "unit": "點",
                    "badge": f"{badge_prefix}{diff_val:+,.0f}點 ({pct_val:+.2f}%)",
                    "trend": trend,
                    "is_extreme": abs(pct_val) >= 2.0,
                }
    except Exception as e:
        print(f"[WARN] TAIFEX CSV night failed: {e}")

    return {
        "value": "待更新",
        "unit": "",
        "badge": "夜盤資料待更新",
        "trend": "flat",
        "is_extreme": False,
    }


def fetch_all_market_data():
    print("Fetching market data...")
    tw_idx = fetch_twse_index()
    return {
        "us_indices": [
            fetch_quote("^DJI", "道瓊工業", is_us=True, show_pts=True),
            fetch_quote("^GSPC", "S&P 500", is_us=True, show_pts=False),
            fetch_quote("^IXIC", "那斯達克", is_us=True, show_pts=False),
            fetch_quote("^SOX", "費城半導體", is_us=True, show_pts=True),
        ],
        "barometer": {
            "tsm": fetch_quote("TSM", "台積電 ADR (TSM)", is_us=True),
            "nvda": fetch_quote("NVDA", "輝達 (NVDA)", is_us=True),
        },
        "macro": [
            fetch_quote("^TNX", "10Y 美債殖利率", is_us=False, is_yield=True),
            fetch_quote("DX-Y.NYB", "美元指數 (DXY)", is_us=False),
            fetch_quote("^VIX", "VIX 恐慌指數", is_us=False),
        ],
        "tw_night": fetch_taifex_night(),
        "tw_index": tw_idx,
        "nikkei": fetch_quote("^N225", "日經 225", is_us=False, show_pts=False),
        "tw_spot": fetch_twse_spot(),
        "tw_oi": fetch_taifex_foreign_oi(expected_md=tw_idx.get("date")),
    }


def fetch_rss_news(max_items=24):
    print("Fetching RSS news...")
    cutoff = now_utc - datetime.timedelta(hours=24)
    items = []
    seen_titles = set()

    for default_source, url in RSS_FEEDS:
        try:
            r = requests.get(url, headers=HTTP_HEADERS, timeout=12)
            r.raise_for_status()
            feed = feedparser.parse(r.content)
            for entry in feed.entries[:18]:
                raw_title = html.unescape(entry.get("title", "")).strip()
                if not raw_title or raw_title in seen_titles:
                    continue

                pub_struct = entry.get("published_parsed") or entry.get("updated_parsed")
                if pub_struct:
                    pub_dt = datetime.datetime.fromtimestamp(calendar.timegm(pub_struct), tz=datetime.timezone.utc)
                    if pub_dt < cutoff:
                        continue

                source = default_source
                title = raw_title
                if hasattr(entry, "source") and getattr(entry.source, "title", None):
                    source = entry.source.title
                if " - " in raw_title and default_source.startswith("Google"):
                    parts = raw_title.rsplit(" - ", 1)
                    title, source = parts[0].strip(), parts[1].strip()

                raw_summary = html.unescape(entry.get("summary", ""))
                clean_summary = re.sub(r"<[^>]+>", " ", raw_summary)
                clean_summary = re.sub(r"\s+", " ", clean_summary).strip()[:360]

                seen_titles.add(raw_title)
                items.append({
                    "title": title,
                    "source": source,
                    "summary": clean_summary,
                })
        except Exception as e:
            print(f"[WARN] RSS failed ({default_source}): {e}")

    return items[:max_items]


def fetch_auto_calendar():
    today_d = now_tw.date()
    end_d = today_d + datetime.timedelta(days=7)
    events = []
    seen = set()

    for url in [
        "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
        "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
    ]:
        try:
            r = requests.get(url, headers=HTTP_HEADERS, timeout=12)
            if r.status_code == 404:
                continue
            r.raise_for_status()
            for ev in r.json():
                if ev.get("country") != "USD" or ev.get("impact") not in ("High", "Holiday"):
                    continue
                d_raw = ev.get("date", "")
                if not d_raw:
                    continue
                dt_tw = datetime.datetime.fromisoformat(d_raw).astimezone(tz_tw)
                if today_d <= dt_tw.date() <= end_d:
                    is_today = (dt_tw.date() == today_d)
                    t_label = "全日" if ev.get("impact") == "Holiday" else dt_tw.strftime("%H:%M")
                    d_label = f"今日 {t_label}" if is_today else f"{dt_tw.strftime('%m/%d')} ({t_label})"
                    key = f"{dt_tw.strftime('%Y-%m-%d')}-{ev.get('title', '').strip()}"
                    if key not in seen:
                        seen.add(key)
                        events.append({
                            "sort_key": dt_tw.strftime("%Y-%m-%d %H:%M"),
                            "time_label": d_label,
                            "title": f"[US] {ev.get('title', '').strip()}",
                            "is_today": is_today,
                        })
        except Exception as e:
            print(f"[WARN] ForexFactory calendar failed ({url}): {e}")

    for y in {today_d.year, end_d.year}:
        try:
            r = requests.get(f"https://api.pin-yi.me/taiwan-calendar/{y}?isHoliday=true", headers=HTTP_HEADERS, timeout=10)
            r.raise_for_status()
            for item in r.json():
                desc = str(item.get("description") or "").strip()
                if not desc:
                    continue
                d_str = str(item.get("date", ""))
                if len(d_str) == 8:
                    ev_d = datetime.date(int(d_str[:4]), int(d_str[4:6]), int(d_str[6:8]))
                    if today_d <= ev_d <= end_d:
                        is_today = (ev_d == today_d)
                        key = f"{ev_d.isoformat()}-{desc}"
                        if key not in seen:
                            seen.add(key)
                            events.append({
                                "sort_key": f"{ev_d.isoformat()} 00:00",
                                "time_label": "今日 (全日)" if is_today else f"{ev_d.strftime('%m/%d')} (全日)",
                                "title": f"[TW] {desc}",
                                "is_today": is_today,
                            })
        except Exception as e:
            print(f"[WARN] Taiwan holiday API failed ({y}): {e}")

    cal_path = Path("calendar.json")
    if cal_path.exists():
        try:
            for ev in json.loads(cal_path.read_text(encoding="utf-8")):
                if "範例" in ev.get("event", ""):
                    continue
                ev_d = datetime.date.fromisoformat(ev.get("date", ""))
                if today_d <= ev_d <= end_d:
                    is_today = (ev_d == today_d)
                    t_str = ev.get("time_tw") or "全日"
                    key = f"{ev_d.isoformat()}-{ev.get('event', '')}"
                    if key not in seen:
                        seen.add(key)
                        events.append({
                            "sort_key": f"{ev_d.isoformat()} 00:00",
                            "time_label": f"今日 ({t_str})" if is_today else f"{ev_d.strftime('%m/%d')} ({t_str})",
                            "title": ev.get("event", "").strip(),
                            "is_today": is_today,
                        })
        except Exception as e:
            print(f"[WARN] calendar.json load failed: {e}")

    events.sort(key=lambda x: x["sort_key"])
    return events


def fetch_tw_event_previews(max_items=10):
    cutoff = now_utc - datetime.timedelta(days=5)
    previews = []
    seen = set()
    try:
        r = requests.get(TW_EVENT_PREVIEW_RSS, headers=HTTP_HEADERS, timeout=12)
        r.raise_for_status()
        feed = feedparser.parse(r.content)
        for entry in feed.entries[:18]:
            raw_title = html.unescape(entry.get("title", "")).strip()
            if not raw_title or raw_title in seen:
                continue
            pub_struct = entry.get("published_parsed") or entry.get("updated_parsed")
            if pub_struct:
                pub_dt = datetime.datetime.fromtimestamp(calendar.timegm(pub_struct), tz=datetime.timezone.utc)
                if pub_dt < cutoff:
                    continue
            raw_summary = html.unescape(entry.get("summary", ""))
            clean_summary = re.sub(r"<[^>]+>", " ", raw_summary)
            clean_summary = re.sub(r"\s+", " ", clean_summary).strip()[:220]
            seen.add(raw_title)
            previews.append(f"{raw_title}｜{clean_summary}")
    except Exception as e:
        print(f"[WARN] TW preview RSS failed: {e}")
    return previews[:max_items]


def build_prompt(market, news, structured_cal, tw_previews):
    news_lines = "\n".join(
        f"{idx+1}. [{n['source']}] {n['title']}｜摘要：{n['summary']}"
        for idx, n in enumerate(news)
    ) or "今日暫無抓到 24 小時內 RSS 新聞。"

    preview_lines = "\n".join(f"- {p}" for p in tw_previews) or "無"

    monday_rule = ""
    if is_monday:
        monday_rule = (
            "\n7. 【週一專屬：48 小時定價落差檢核】今日為週一，美股收盤與台指期夜盤皆為「上週五（週六 05:00 收盤）」的前交易日基準，"
            "尚未計入週末（週六、日）新發事件。嚴禁將週五行情稱為「昨夜／隔夜」；"
            "請務必在盤前焦點或盲點分析中，對照週末新發生的總經／政治變數與週五定價之間是否存在落差或背離。"
        )

    return f"""
你是一位客觀中立的資深財經主編。今天是台灣時間 {today_str}（週{weekday_str}）。
以下所有行情數字、台股籌碼、行事曆與新聞清單均由程式即時抓取，請「嚴格只依據提供資料」產出深度濃縮晨報：

【核心規範】
1. 嚴禁自行編造或補充任何未出現在資料中的數字、點位、稅率、日期或事件。
2. 嚴禁使用任何 Emoji 或表情符號。
3. 語氣純陳述事實，不做買賣建議、不做多空預測，禁用「史詩級」「崩盤」「暴漲暴跌」等煽動字眼。
4. 全球關鍵 3 大事（top_news）：請將相關多則新聞「整合成 3 個完整主題」，每則配一個 2-5 字英文大寫分類碼（如 US / TW / AI / SEMI / MACRO）。**嚴禁將「美股四大指數漲跌收盤總結」當成一則新聞**（指數已在上方呈現），3 則事件必須聚焦背後的實質驅動原因（如通膨 PCE/CPI、GDP、關稅政策、央行利率、科技巨頭或產業鏈動態）。
5. 未來 7 天行事曆（calendar_events）：整合下方自動抓取的總經行事曆，並從【台灣焦點預告新聞】中擷取「未來 7 天內且有明確日期」的台灣重大事件（選舉、央行、重要法說會等），統一翻成繁體中文，按時間順序最多列 4 項。**務必去重與合併：若同一天出現意義重疊的休市／假期，或同一時間點發布多項關聯總經數據（例如同時公布非農就業、失業率、平均時薪），請合併成一筆精簡項目（如「美國非農就業報告（含失業率與時薪）」），以清出空間顯示其他日期的關鍵事件**。若事件在今天（{today_md}），is_today 設為 true。
6. 盲點與反面視角（blindspots）：固定產出「2 則」結構化深度觀察（每則含短標題與 1-2 句說明），結合美股分化、殖利率、VIX 與台股法人／期貨籌碼的背離訊號，並嚴格核對各數據的資料日期，勿混淆不同交易日。{monday_rule}

【行情與籌碼數據】
{json.dumps(market, ensure_ascii=False)}

【過去 24 小時財經新聞】
{news_lines}

【自動抓取總經與休市行事曆（未來 7 天）】
{json.dumps(structured_cal, ensure_ascii=False)}

【台灣焦點預告新聞】
{preview_lines}

請只輸出一段合法 JSON（不要加 markdown 標記以外的多餘說明）：
{{
  "regime_tag": "4-6字客觀現象標籤",
  "premarket_focus": "盤前焦點一句話總結盤勢主軸與台股觀察重點（50字內）",
  "top_news": [
    {{
      "tag": "US 或 TW 或 AI 或 SEMI 或 MACRO",
      "source": "媒體名稱",
      "title": "整合後精簡主題標題（22字內）",
      "fact": "整合多篇報導的具體客觀事實（60字內）",
      "impact": "受影響板塊與供應鏈傳導邏輯（55字內）"
    }}
  ],
  "calendar_events": [
    {{
      "time_label": "今日 21:30 或 11/27 (五) 等簡潔時間標註",
      "title": "繁體中文事件名稱（勿加 [US]/[TW] 前綴）",
      "is_today": false
    }}
  ],
  "blindspots": [
    {{
      "title": "盲點短標題（14字內）",
      "detail": "具體數據佐證與反面結構視角（65字內）"
    }}
  ]
}}
"""


def generate_ai_summary(market, news, structured_cal, tw_previews):
    client = genai.Client()
    prompt = build_prompt(market, news, structured_cal, tw_previews)

    for model_name in MODELS:
        for attempt in range(2):
            try:
                print(f"Calling {model_name} (attempt {attempt + 1})...")
                resp = client.models.generate_content(
                    model=model_name,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.2,
                        response_mime_type="application/json",
                    ),
                )
                text = (resp.text or "").strip()
                if not text:
                    raise ValueError("Empty AI response")
                match = re.search(r"```json\s*(\{.*?\})\s*```", text, re.DOTALL)
                json_str = match.group(1) if match else text[text.find("{"):text.rfind("}") + 1]
                parsed = json.loads(json_str)
                print(f"AI summary generated by {model_name}")
                return parsed, False
            except Exception as e:
                print(f"[WARN] {model_name} attempt {attempt + 1} failed: {e}")
                time.sleep(4 * (attempt + 1))

    print("[FALLBACK] AI unavailable, generating pure-data card.")
    fallback_news = [
        {
            "tag": f"0{idx+1}",
            "source": n["source"],
            "title": n["title"][:26],
            "fact": n["summary"][:65] or "請參閱各媒體原始報導。",
            "impact": "AI 摘要服務暫時忙碌，目前以原始財經快訊直出。",
        }
        for idx, n in enumerate(news[:3])
    ]
    fallback_cal = [
        {
            "time_label": c["time_label"],
            "title": c["title"],
            "is_today": c["is_today"],
        }
        for c in structured_cal[:4]
    ]
    return {
        "regime_tag": "純數據速報",
        "premarket_focus": "AI 摘要服務暫時忙碌，已自動切換為即時市場數據、法人籌碼與原始快訊直出模式。",
        "top_news": fallback_news,
        "calendar_events": fallback_cal,
        "blindspots": [
            {
                "title": "系統容錯模式啟動",
                "detail": "因模型端高流量暫時無法回應，今日由程式直接輸出最新行情、三大法人與期貨未平倉數據。",
            }
        ],
    }, True


def render_and_screenshot(payload):
    docs_dir = Path("docs")
    docs_dir.mkdir(exist_ok=True)

    template = Path("template.html").read_text(encoding="utf-8")
    html_content = template.replace("__BRIEF_DATA__", json.dumps(payload, ensure_ascii=False))
    rendered_html = docs_dir / "index.html"
    rendered_html.write_text(html_content, encoding="utf-8")

    date_file = f"{now_tw.strftime('%Y-%m-%d')}.png"
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 760, "height": 100}, device_scale_factor=2)
        page.goto(f"file://{rendered_html.resolve()}")
        page.evaluate("document.fonts.ready")
        page.wait_for_timeout(500)
        card = page.locator("#brief-card")
        card.screenshot(path=str(docs_dir / "latest.png"))
        card.screenshot(path=str(docs_dir / date_file))
        browser.close()

    meta = {
        "date": now_tw.strftime("%Y-%m-%d"),
        "image_file": date_file,
        "timestamp": int(now_tw.timestamp()),
        "mode": payload.get("mode_label", "精簡版"),
        "ai_fallback": payload.get("ai_fallback", False),
    }
    (docs_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    market_data = fetch_all_market_data()
    rss_news = fetch_rss_news()
    structured_cal = fetch_auto_calendar()
    tw_previews = fetch_tw_event_previews()
    ai_data, is_fallback = generate_ai_summary(market_data, rss_news, structured_cal, tw_previews)

    big_move = (
        any(i.get("pct_num", 0) >= 2.0 for i in market_data["us_indices"])
        or market_data["tw_index"].get("pct_num", 0) >= 2.0
    )
    if big_move:
        mode_label = "重大事件日・深度版"
    elif is_monday:
        mode_label = "週一盤前・前交易日基準"
    else:
        mode_label = "常態盤前・精簡版"

    us_dates = sorted({i["date"] for i in market_data["us_indices"] if i["date"] != "--"})
    us_date_str = us_dates[-1] if us_dates else "--"
    tw_date = market_data["tw_index"]["date"]

    if is_monday:
        data_basis = f"前交易日基準：美股 {us_date_str} 收盤 ＆ 台股 {tw_date} 盤後／週六 05:00 夜盤"
    else:
        data_basis = f"美股 {us_date_str} 收盤 ＆ 台股 {tw_date} 盤後／夜盤"

    cal_events = ai_data.get("calendar_events") or [
        {"time_label": c["time_label"], "title": c["title"], "is_today": c["is_today"]}
        for c in structured_cal[:4]
    ]

    payload = {
        "title_date": f"{today_str} ({weekday_str})",
        "mode_label": mode_label,
        "is_deep": big_move,
        "data_basis": data_basis,
        "tw_date": tw_date,
        "regime_tag": ai_data.get("regime_tag", "盤前總覽"),
        "premarket_focus": ai_data.get("premarket_focus", ""),
        "us_indices": market_data["us_indices"],
        "barometer": market_data["barometer"],
        "macro": market_data["macro"],
        "tw_night": market_data["tw_night"],
        "tw_index": market_data["tw_index"],
        "nikkei": market_data["nikkei"],
        "tw_spot": market_data["tw_spot"],
        "tw_oi": market_data["tw_oi"],
        "top_news": ai_data.get("top_news", [])[:3],
        "calendar_events": cal_events[:4],
        "blindspots": ai_data.get("blindspots", [])[:2],
        "ai_fallback": is_fallback,
    }

    render_and_screenshot(payload)
    print("Successfully generated docs/latest.png")
