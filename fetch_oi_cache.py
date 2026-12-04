import re
import sys
import json
import html
import time
import datetime
from pathlib import Path
import requests

sys.stdout.reconfigure(line_buffering=True)

TZ_TW = datetime.timezone(datetime.timedelta(hours=8))
NOW_TW = datetime.datetime.now(TZ_TW)
TODAY_STR = NOW_TW.strftime("%Y-%m-%d")
CACHE_PATH = Path("data/foreign_oi.json")

URL = "https://www.taifex.com.tw/cht/3/futContractsDate"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36",
    "Referer": "https://www.taifex.com.tw/cht/3/futContractsDate",
}


def load_cache():
    if CACHE_PATH.exists():
        try:
            return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def parse_taifex_html(html_text):
    # 1. 抓取頁面上的資料日期（格式如 2026/12/03）
    date_m = re.search(r"日期\s*[:：]?\s*(\d{4})/(\d{1,2})/(\d{1,2})", html_text)
    if not date_m:
        date_m = re.search(r"(\d{4})/(\d{2})/(\d{2})", html_text)
    if not date_m:
        raise ValueError("無法從頁面解析資料日期")

    y, m, d = int(date_m.group(1)), int(date_m.group(2)), int(date_m.group(3))
    page_date = f"{y:04d}-{m:02d}-{d:02d}"

    # 2. 定位「臺股期貨」區塊後的第一個「外資」列
    tx_idx = html_text.find("臺股期貨")
    if tx_idx == -1:
        tx_idx = html_text.find("台股期貨")
    if tx_idx == -1:
        raise ValueError("頁面找不到臺股期貨區塊（可能為非交易日或格式變更）")

    sub = html_text[tx_idx:tx_idx + 12000]
    row_m = re.search(r"<tr[^>]*>[\s\S]*?外資[\s\S]*?</tr>", sub)
    if not row_m:
        raise ValueError("臺股期貨區塊內找不到外資列")

    cells = re.findall(r"<td[^>]*>([\s\S]*?)</td>", row_m.group(0))
    clean_cells = [
        re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", c)))
        for c in cells
    ]

    # 外資列欄位：[外資, 交易多口, 交易多額, 交易空口, 交易空額, 交易淨口, 交易淨額, 未平倉多口, 未平倉多額, 未平倉空口, 未平倉空額, 未平倉淨口, 未平倉淨額]
    if len(clean_cells) < 12:
        raise ValueError(f"外資列欄位數不足：{clean_cells}")

    long_oi = int(clean_cells[7].replace(",", ""))
    short_oi = int(clean_cells[9].replace(",", ""))
    net_oi = int(clean_cells[11].replace(",", ""))

    # 內建驗算防呆：確保欄位沒有位移
    if long_oi - short_oi != net_oi:
        raise ValueError(f"欄位驗算不符：long({long_oi}) - short({short_oi}) != net({net_oi})")

    return {
        "date": page_date,
        "date_md": f"{m:02d}/{d:02d}",
        "long": long_oi,
        "short": short_oi,
        "net": net_oi,
        "updated_at": NOW_TW.isoformat(),
    }


def main():
    cache = load_cache()
    if cache.get("date") == TODAY_STR:
        print(f"[INFO] Cache already up-to-date for {TODAY_STR} (net={cache.get('net')}), skipping.")
        return

    last_err = None
    for attempt in range(1, 4):
        try:
            print(f"[INFO] Fetching TAIFEX HTML (attempt {attempt}/3, timeout=45s)...")
            r = requests.get(URL, headers=HEADERS, timeout=45)
            r.raise_for_status()
            result = parse_taifex_html(r.text)

            if cache.get("date") and result["date"] < cache["date"]:
                print(f"[WARN] Fetched date {result['date']} older than cache {cache['date']}, skipping.")
                return

            CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
            CACHE_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"[INFO] Saved {CACHE_PATH}: date={result['date']}, net={result['net']:,} (long={result['long']:,}, short={result['short']:,})")
            return
        except Exception as e:
            last_err = e
            print(f"[WARN] Attempt {attempt} failed: {e}")
            if attempt < 3:
                time.sleep(10 * attempt)

    print(f"[WARN] All attempts failed (last error: {last_err}). Exiting cleanly without breaking schedule.")


if __name__ == "__main__":
    main()
