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

    # 2. 逐列掃描表格 <tr>，避開頁面上方的下拉選單 <option>
    rows = re.findall(r"<tr[^>]*>([\s\S]*?)</tr>", html_text, flags=re.IGNORECASE)
    in_tx = False
    for row_html in rows:
        cells = re.findall(r"<t[dh][^>]*>([\s\S]*?)</t[dh]>", row_html, flags=re.IGNORECASE)
        clean_cells = [
            re.sub(r"\s+", "", html.unescape(re.sub(r"<[^>]+>", "", c)))
            for c in cells
        ]
        if not clean_cells:
            continue

        # 遇到「臺股期貨」那一列，標記進入台指期區塊
        if any(c in ("臺股期貨", "台股期貨") for c in clean_cells):
            in_tx = True

        # 在台指期區塊內找到「外資」列
        if in_tx and any("外資" in c for c in clean_cells):
            idx = next(i for i, c in enumerate(clean_cells) if "外資" in c)
            if len(clean_cells) <= idx + 11:
                raise ValueError(f"外資列欄位數不足：{clean_cells}")

            long_oi = int(clean_cells[idx + 7].replace(",", ""))
            short_oi = int(clean_cells[idx + 9].replace(",", ""))
            net_oi = int(clean_cells[idx + 11].replace(",", ""))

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

    raise ValueError("表格內找不到臺股期貨的外資列（可能為非交易日或格式變更）")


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
