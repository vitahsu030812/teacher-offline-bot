"""
讀寫 Google 試算表：設定、課表、假日、FAQ、紀錄。

- 試算表讀進來後存在記憶體，每 10 分鐘自動重讀一次（不會每則訊息都去讀）
- 時間一律用台灣時間（Asia/Taipei），部署到國外伺服器也不會差 8 小時
"""
import json
import os
import re
import threading
import time
from datetime import date, datetime
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import gspread

TZ = ZoneInfo("Asia/Taipei")
CACHE_SECONDS = 600

# 試算表沒有「緊急關鍵字」分頁時用這份。寧可多抓（誤報只是多一則通知），不要漏抓。
DEFAULT_EMERGENCY_KEYWORDS = [
    "受傷", "流血", "骨折", "昏倒", "暈倒", "送醫", "急診", "救護車", "過敏",
    "沒到校", "還沒回家", "沒有回家", "找不到人", "找不到孩子", "找不到小孩", "失蹤", "失聯",
    "霸凌", "被打", "打人", "恐嚇", "性騷擾", "車禍", "綁架",
    "自殺", "自傷", "割腕", "想死", "不想活",
]
WEEKDAYS = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}

_lock = threading.Lock()
_cache = {"data": None, "loaded_at": 0.0}
_spreadsheet = None


def now():
    """現在的台灣時間。"""
    return datetime.now(TZ)


# ---------- 讀取試算表 ----------

def _open_spreadsheet():
    global _spreadsheet
    if _spreadsheet is None:
        raw_json = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON")  # 部署到 Render 時用
        if raw_json:
            gc = gspread.service_account_from_dict(json.loads(raw_json))
        else:  # 在自己電腦上用金鑰檔
            gc = gspread.service_account(filename=str(service_account_file()))
        _spreadsheet = gc.open_by_key(os.environ["GOOGLE_SHEET_ID"])
    return _spreadsheet


def service_account_file():
    name = os.environ.get("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
    return Path(__file__).with_name(name)


def _rows(tab_name):
    """回傳某個分頁除了標題列以外、第一欄不是空白的所有列。"""
    rows = _open_spreadsheet().worksheet(tab_name).get_all_values()[1:]
    return [r for r in rows if r and str(r[0]).strip()]


def _load():
    settings = {r[0].strip(): (r[1].strip() if len(r) > 1 else "") for r in _rows("設定")}

    classes = []
    for r in _rows("課表"):
        classes.append((parse_weekday(r[0]), parse_time(r[1]), parse_time(r[2])))

    holidays = {parse_date(r[0]) for r in _rows("假日")}
    faq = [(r[0].strip(), r[1].strip()) for r in _rows("FAQ") if len(r) > 1]

    try:  # 「緊急關鍵字」分頁是選用的，沒有就用預設清單
        keywords = [r[0].strip() for r in _rows("緊急關鍵字")]
    except gspread.WorksheetNotFound:
        keywords = DEFAULT_EMERGENCY_KEYWORDS

    return {
        "emergency_keywords": keywords or DEFAULT_EMERGENCY_KEYWORDS,
        "burst_count": int(settings.get("連續訊息則數") or 3),
        "burst_minutes": int(settings.get("連續訊息分鐘") or 10),
        "work_start": parse_time(settings.get("上班開始", "07:30")),
        "work_end": parse_time(settings.get("上班結束", "16:00")),
        "phone": settings.get("學校緊急電話", ""),
        "teacher_id": settings.get("老師userId", ""),
        "tone": settings.get("語氣等級", "正式"),
        "teacher_name": settings.get("老師稱呼", "") or "老師",
        "classes": classes,
        "holidays": holidays,
        "faq": faq,
    }


def get_config(force=False):
    """取得設定；超過 10 分鐘或 force=True 才重讀試算表。讀取失敗時沿用上一次的設定。"""
    with _lock:
        expired = time.time() - _cache["loaded_at"] > CACHE_SECONDS
        if force or _cache["data"] is None or expired:
            try:
                _cache["data"] = _load()
                _cache["loaded_at"] = time.time()
                print("[試算表] 已重新載入設定", flush=True)
            except Exception as e:
                if _cache["data"] is None:
                    raise
                print(f"[試算表] 重讀失敗，沿用舊設定：{e}", flush=True)
        return _cache["data"]


# ---------- 時段判斷 ----------

def get_period(when, cfg):
    """回傳：假日／下班／上課中／上班空堂。"""
    if when.weekday() >= 5 or when.date() in cfg["holidays"]:
        return "假日"
    t = when.time().replace(tzinfo=None)
    if not (cfg["work_start"] <= t < cfg["work_end"]):
        return "下班"
    weekday = when.weekday() + 1  # 星期一 = 1
    for wd, start, end in cfg["classes"]:
        if wd == weekday and start <= t < end:
            return "上課中"
    return "上班空堂"


# ---------- 每日摘要用 ----------

def read_log(since, until):
    """讀「紀錄」分頁中 since < 時間 <= until 的訊息。"""
    rows = _open_spreadsheet().worksheet("紀錄").get_all_values()[1:]
    result = []
    for r in rows:
        r = (list(r) + [""] * 7)[:7]
        try:
            when = parse_datetime(r[0])
        except ValueError:
            continue
        if since < when <= until:
            if r[6] in ("是", "否"):
                replied = r[6] == "是"
            else:  # 舊紀錄沒有這一欄：上班空堂機器人不回，其他時段當作有回
                replied = r[3] != "上班空堂"
            result.append({
                "time": when, "user_id": r[1], "text": r[2],
                "period": r[3], "category": r[4], "summary": r[5], "replied": replied,
            })
    return result


def get_last_digest():
    """讀「設定」分頁的「上次摘要」時間；沒有這一列回傳 None。"""
    ws = _open_spreadsheet().worksheet("設定")
    cell = ws.find("上次摘要", in_column=1)
    if not cell:
        return None
    try:
        return parse_datetime(ws.cell(cell.row, 2).value)
    except (ValueError, TypeError):
        return None


def set_last_digest(when):
    """把這次摘要的時間寫回「設定」分頁（沒有「上次摘要」這一列就自動新增）。"""
    ws = _open_spreadsheet().worksheet("設定")
    value = when.strftime("%Y-%m-%d %H:%M:%S")
    cell = ws.find("上次摘要", in_column=1)
    if cell:
        ws.update([[value]], f"B{cell.row}")
    else:
        ws.append_row(["上次摘要", value, "程式自動更新，不用改"], value_input_option="RAW")


# ---------- 寫入紀錄 ----------

def log_message(when, user_id, text, period, category="", summary="", replied=None):
    """replied：機器人有沒有回覆這則（True／False），每日摘要用來標「已回覆／未回覆」。"""
    replied_text = "" if replied is None else ("是" if replied else "否")
    try:
        _open_spreadsheet().worksheet("紀錄").append_row(
            [when.strftime("%Y-%m-%d %H:%M:%S"), user_id, text, period, category, summary, replied_text],
            value_input_option="RAW",
        )
    except Exception as e:
        print(f"[試算表] 寫入紀錄失敗：{e}", flush=True)


# ---------- 解析試算表裡的文字 ----------

def parse_time(value):
    """接受 07:30、7:30、7:30:00、上午 7:30:00、下午 4:00:00。"""
    s = str(value).strip()
    m = re.search(r"(\d{1,2}):(\d{2})", s)
    if not m:
        raise ValueError(f"看不懂的時間：{value!r}（請寫成 07:30 這種格式）")
    h, mi = int(m.group(1)), int(m.group(2))
    if ("下午" in s or s.upper().endswith("PM")) and h < 12:
        h += 12
    if ("上午" in s or s.upper().endswith("AM")) and h == 12:
        h = 0
    return dtime(h, mi)


def parse_date(value):
    """接受 2026-12-25、2026/12/25、2026.12.25。"""
    m = re.search(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", str(value))
    if not m:
        raise ValueError(f"看不懂的日期：{value!r}（請寫成 2026-12-25 這種格式）")
    return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))


def parse_datetime(value):
    """接受 2026-12-08 18:43:19、2026/12/8 下午 6:43:19 等格式，回傳台灣時間。"""
    d = parse_date(value)
    t = parse_time(value)
    m = re.search(r"\d{1,2}:\d{2}:(\d{2})", str(value))
    return datetime(d.year, d.month, d.day, t.hour, t.minute, int(m.group(1)) if m else 0, tzinfo=TZ)


def parse_weekday(value):
    """接受 1～7、一～日、週一、星期一。"""
    s = str(value).strip()
    if s.isdigit() and 1 <= int(s) <= 7:
        return int(s)
    for ch, n in WEEKDAYS.items():
        if s.endswith(ch):
            return n
    raise ValueError(f"看不懂的星期：{value!r}（請寫成 一、二…或 1、2…）")
