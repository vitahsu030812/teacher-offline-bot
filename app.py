"""
老師下班了 — 第 5 步：語氣等級 + 每日摘要

新增（第 5 步）：
- 越界訊息的回覆語氣跟著試算表「設定」的「語氣等級」：正式／溫和幽默／小酸一下
- 每日摘要：打開 /digest?key=你的DIGEST_KEY，機器人把「上次摘要」到現在的訊息整理成一則推播給老師
  （第 7 步會用 cron-job.org 每個上學日 07:30 自動打開這個網址）

以下是第 4 步：規則 + Groq AI 分類

收到家長訊息後，依序：
1. 緊急關鍵字 → 回覆學校緊急電話，並立刻推播給老師（任何時段都會，不等 AI）
2. Groq AI 分類：緊急／常見問題／一般事務／越界，並寫出回覆
   - AI 判為緊急 → 和第 1 點一樣處理（補抓沒有關鍵字的緊急訊息）
3. 連續轟炸（N 分鐘內 M 則以上）→ 不管 AI 怎麼判，都算「越界」，只提醒一次
4. 上課中、下班、假日 → 送出 AI 的回覆（AI 失敗就用固定的時段回覆）
   上班空堂 → 機器人不回，讓老師自己回
每則訊息都寫進試算表的「紀錄」分頁（含 AI 的一句摘要，第 5 步每日摘要會用）。

測試指令（在 LINE 裡傳給官方帳號，不會寫進紀錄）：
  /測試                    → 重新載入試算表，並回覆「現在」是什麼時段
  /測試 2026-12-09 10:00   → 回覆指定時間是什麼時段
  /分類 老師在嗎？          → 只看 AI 怎麼分類、會怎麼回，不會推播
  /摘要                    → 預覽每日摘要（只有老師本人能用，不推播、不更新「上次摘要」）
"""
import os
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, abort, request
from linebot.v3 import WebhookParser
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    PushMessageRequest,
    ReplyMessageRequest,
    TextMessage,
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

from rules import BurstCounter, Cooldown, find_emergency_keyword

# 從和 app.py 同一個資料夾的 .env 讀取金鑰，不要把金鑰直接寫在程式裡
ENV_PATH = Path(__file__).with_name(".env")
load_dotenv(ENV_PATH, encoding="utf-8-sig")  # utf-8-sig：記事本存檔多出的 BOM 也能讀

import ai  # noqa: E402  （要在讀完 .env 之後才 import）
import sheets  # noqa: E402
from digest import build_digest  # noqa: E402

missing = [
    k for k in ("LINE_CHANNEL_SECRET", "LINE_CHANNEL_ACCESS_TOKEN", "GOOGLE_SHEET_ID", "GROQ_API_KEY")
    if not os.environ.get(k)
]
if missing:
    print(f"找不到金鑰：{', '.join(missing)}")
    print(f"請確認這個檔案存在而且有填值：{ENV_PATH}")
    print("（Windows 常見問題：檔案其實叫 .env.txt，或 = 後面沒貼上值）")
    sys.exit(1)
if not os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON") and not sheets.service_account_file().exists():
    print(f"找不到 Google 服務帳戶金鑰檔：{sheets.service_account_file()}")
    print("請把從 Google Cloud 下載的 JSON 金鑰改名成 service_account.json，放在 app.py 旁邊")
    sys.exit(1)

CHANNEL_SECRET = os.environ["LINE_CHANNEL_SECRET"]
CHANNEL_ACCESS_TOKEN = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]

app = Flask(__name__)
parser = WebhookParser(CHANNEL_SECRET)
configuration = Configuration(access_token=CHANNEL_ACCESS_TOKEN)
burst_counter = BurstCounter()
emergency_cooldown = Cooldown(minutes=5)


@app.get("/")
def health():
    """給 cron-job.org 定時呼叫用，讓 Render 不會休眠（第 7 步部署時才用得到）。"""
    return "OK"


@app.get("/digest")
def digest_endpoint():
    """每日摘要。網址要帶正確的 key，避免別人亂開就把摘要推播出去。"""
    key = os.environ.get("DIGEST_KEY", "")
    if not key or request.args.get("key") != key:
        abort(403)
    # 立刻回應（cron-job.org 等超過 30 秒會當失敗），整理和推播放背景做
    threading.Thread(target=send_daily_digest, daemon=True).start()
    return "OK，摘要整理中，請看 LINE"


def send_daily_digest():
    try:
        cfg = sheets.get_config()
        until = sheets.now()
        since = sheets.get_last_digest() or until - timedelta(hours=24)
        messages = sheets.read_log(since, until)
        if not messages:
            print(f"[摘要] {since:%m/%d %H:%M} 之後沒有新訊息，不推播（省額度）", flush=True)
        elif not notify_teacher(cfg, build_digest(messages, since, until, cached_name)):
            return  # 推播失敗就不更新「上次摘要」，下次會再包含這些訊息
        sheets.set_last_digest(until)
        print(f"[摘要] 完成，共 {len(messages)} 則", flush=True)
    except Exception as e:
        print(f"[摘要失敗] {type(e).__name__}: {e}", flush=True)


def digest_preview(user_id):
    """/摘要：只有老師本人能看，不推播、不更新「上次摘要」。"""
    cfg = sheets.get_config()
    if user_id != cfg["teacher_id"]:
        return "這個指令只有老師本人可以使用。"
    until = sheets.now()
    since = sheets.get_last_digest() or until - timedelta(hours=24)
    return build_digest(sheets.read_log(since, until), since, until, cached_name)


_names = {}


def cached_name(user_id):
    """摘要裡同一位家長會出現很多次，名稱查一次就記住。"""
    if user_id not in _names:
        _names[user_id] = display_name(user_id)
    return _names[user_id]


@app.post("/callback")
def callback():
    signature = request.headers.get("X-Line-Signature", "")
    body = request.get_data(as_text=True)

    try:
        events = parser.parse(body, signature)
    except InvalidSignatureError:
        abort(400)

    # 先回 200，真正的處理丟到背景執行緒（LINE 要求 2 秒內回 200）
    threading.Thread(target=process_events, args=(events,), daemon=True).start()
    return "OK"


def process_events(events):
    for event in events:
        if isinstance(event, MessageEvent) and isinstance(event.message, TextMessageContent):
            try:
                handle_text(event)
            except Exception as e:
                print(f"[處理失敗] {e}", flush=True)


def handle_text(event):
    user_id = event.source.user_id
    text = event.message.text.strip()
    print(f"[收到訊息] userId={user_id} 內容={text}", flush=True)

    if text.startswith("/測試"):
        reply(event.reply_token, test_command(text))
        return
    if text.startswith("/分類"):
        reply(event.reply_token, classify_command(text))
        return
    if text.startswith("/摘要"):
        reply(event.reply_token, digest_preview(user_id))
        return

    when = sheets.now()
    cfg = sheets.get_config()
    period = sheets.get_period(when, cfg)

    # 規則 1：緊急關鍵字（最優先，不等 AI）
    keyword = find_emergency_keyword(text, cfg["emergency_keywords"])
    if keyword:
        handle_emergency(event, cfg, when, period, f"關鍵字：{keyword}", summary="")
        return

    # 規則 2：連續轟炸（先記下次數）
    count = burst_counter.add(user_id, when, cfg["burst_minutes"])
    burst = count >= cfg["burst_count"]
    print(f"[時段] {when:%Y-%m-%d %H:%M} → {period}（{cfg['burst_minutes']} 分鐘內第 {count} 則）", flush=True)

    # AI 分類
    result = ai.classify(text, cfg, period)
    if result:
        print(f"[AI] {result['category']}（{result['reason']}）{result['model']}，{result['tokens']} tokens", flush=True)
        if result["category"] == "緊急":
            handle_emergency(event, cfg, when, period, f"AI 判斷：{result['reason']}", result["summary"])
            return
    else:
        print("[AI] 兩個模型都失敗，改用固定回覆", flush=True)

    category = "越界" if burst else (result["category"] if result else "")
    summary = result["summary"] if result else ""

    if period == "上班空堂":
        message = None  # 老師上班中，機器人不插話
    elif burst:
        # 只在剛好達到門檻那一則提醒一次，之後同一段時間內不再回，避免一來一往越回越多
        message = burst_reply(count, cfg, period) if count == cfg["burst_count"] else None
    else:
        message = result["reply"] if result else period_reply(period, cfg)

    if message:
        reply(event.reply_token, message)  # 先回覆（reply token 有時效），再寫紀錄
    sheets.log_message(when, user_id, text, period, category, summary, replied=bool(message))


def handle_emergency(event, cfg, when, period, why, summary):
    """緊急：推播給老師（同一位家長 5 分鐘內只推一次）＋回覆家長緊急電話。"""
    user_id, text = event.source.user_id, event.message.text.strip()
    print(f"[緊急] {why}", flush=True)
    if emergency_cooldown.ready(user_id, when):
        notified = notify_teacher(
            cfg, f"【緊急】{when:%m/%d %H:%M} {display_name(user_id)}：\n{text}\n（{why}）"
        )
    else:
        print("[緊急] 5 分鐘內已通知過老師，這次不重複推播", flush=True)
        notified = True
    reply(event.reply_token, emergency_reply(cfg, notified))
    sheets.log_message(when, user_id, text, period, "緊急", summary, replied=True)


def classify_command(text):
    """/分類 訊息內容 → 只看 AI 的分類和回覆，不推播、不寫紀錄。"""
    message = text[len("/分類"):].strip()
    if not message:
        return "用法：/分類 要測試的家長訊息"
    cfg = sheets.get_config()
    when = sheets.now()
    period = sheets.get_period(when, cfg)
    keyword = find_emergency_keyword(message, cfg["emergency_keywords"])
    result = ai.classify(message, cfg, period)
    if not result:
        return "AI 兩個模型都失敗了，請看電腦上的終端機錯誤訊息"
    rule = f"（規則已先命中緊急關鍵字「{keyword}」）\n" if keyword else ""
    return (
        f"{rule}類別：{result['category']}\n理由：{result['reason']}\n摘要：{result['summary']}\n"
        f"模型：{result['model']}，{result['tokens']} tokens\n\n"
        f"現在時段「{period}」家長會收到：\n{result['reply']}"
    )


def emergency_reply(cfg, notified):
    phone = cfg["phone"] or "學校總機"
    t = cfg.get("teacher_name") or "老師"
    first = f"已收到，系統已立即通知{t}。" if notified else f"已收到。目前無法即時通知{t}，請直接聯絡學校。"
    return (
        f"{first}\n"
        "若有立即危險，請先撥打 119（救護）或 110（警察），"
        f"並聯絡學校：{phone}"
    )


def burst_reply(count, cfg, period):
    """連續傳訊的提醒，語氣跟著試算表的「語氣等級」。"""
    phone = cfg["phone"] or "學校總機"
    in_class = period == "上課中"
    later = "下課後" if in_class else f"上班日 {cfg['work_start']:%H:%M} 後"
    tone = cfg.get("tone", "正式")
    t = cfg.get("teacher_name") or "老師"

    if tone == "溫和幽默":
        state = "正在上課中，暫時無法分身" if in_class else "已經進入充電模式"
        body = (
            f"{t}{state}，{later}會滿電上線。您這段時間的 {count} 則訊息都已整理好，"
            f"{t}一次就能看完，不用再補傳囉。相信您下班後也想好好休息，老師也一樣～"
        )
    elif tone == "小酸一下":
        state = "正在上課，手機不在手上" if in_class else "下班後也是需要睡覺的人類"
        body = (
            f"這是您這段時間的第 {count} 則訊息了。{t}{state}，"
            f"就像您下班後也不想一直收到主管的「在嗎？」一樣。訊息不會因為多傳幾次就被提早讀到喔，{later}見！"
        )
    elif tone == "超酸":
        if in_class:
            body = (
                f"這是您這段時間的第 {count} 則訊息，傳訊速度比{t}點名還快。"
                f"不過{t}正在上課，手機不會因為被戳很多下就自己回話，下課後見！"
            )
        else:
            body = (
                f"這是您這段時間的第 {count} 則訊息，打字速度令人佩服。"
                f"想像一下您下班後，主管也這樣連環傳訊息給您——己所不欲，勿施於人。"
                f"{t}{later}會一次看完，晚安！"
            )
    else:  # 正式
        body = (
            f"已收到您這段時間的第 {count} 則訊息，所有訊息都已完整記錄，"
            f"{t}會在{later}一次看完並回覆，不需要重複傳送。"
        )
    return f"{body}\n若有安全緊急狀況，請撥打學校電話：{phone}"


def notify_teacher(cfg, text):
    teacher_id = cfg["teacher_id"]
    if not teacher_id.startswith("U"):
        print("[推播] 試算表「設定」的老師userId 還沒填，無法通知老師", flush=True)
        return False
    try:
        with ApiClient(configuration) as api_client:
            MessagingApi(api_client).push_message(
                PushMessageRequest(to=teacher_id, messages=[TextMessage(text=text)])
            )
        print("[推播] 已通知老師", flush=True)
        return True
    except Exception as e:
        print(f"[推播失敗] {e}", flush=True)
        return False


def display_name(user_id):
    """取得家長的 LINE 顯示名稱，讓老師知道是誰傳的；拿不到就用 userId 後 6 碼。"""
    try:
        with ApiClient(configuration) as api_client:
            return MessagingApi(api_client).get_profile(user_id).display_name
    except Exception:
        return f"家長（…{user_id[-6:]}）"


def period_reply(period, cfg):
    phone = cfg["phone"] or "學校總機"
    t = cfg.get("teacher_name") or "老師"
    if period == "上課中":
        return (
            f"{t}正在上課，下課後會看訊息。\n"
            f"若有安全緊急狀況，請撥打學校電話：{phone}"
        )
    if period in ("下班", "假日"):
        return (
            f"您好，現在是{t}的非上班時間，您的訊息已完整記錄，"
            f"{t}會在上班日 {cfg['work_start']:%H:%M} 後回覆。\n"
            f"若有安全緊急狀況，請撥打學校電話：{phone}"
        )
    return None  # 上班空堂：機器人不插話，讓老師自己回


def test_command(text):
    """/測試 → 現在；/測試 2026-12-09 10:00 → 指定時間。每次都會重新載入試算表。"""
    try:
        cfg = sheets.get_config(force=True)
    except Exception as e:
        return f"讀不到試算表：{e}"

    parts = text.split()
    if len(parts) >= 3:
        try:
            d = sheets.parse_date(parts[1])
            t = sheets.parse_time(parts[2])
            when = datetime.combine(d, t, tzinfo=sheets.TZ)
        except ValueError as e:
            return str(e)
    else:
        when = sheets.now()

    weekday = "一二三四五六日"[when.weekday()]
    period = sheets.get_period(when, cfg)
    preview = period_reply(period, cfg) or "（上班空堂：機器人不回覆，由老師親自回）"
    teacher = "已填" if cfg["teacher_id"].startswith("U") else "未填（無法推播）"
    return (
        f"{when:%Y-%m-%d %H:%M}（星期{weekday}）→ {period}\n"
        f"課表 {len(cfg['classes'])} 節、假日 {len(cfg['holidays'])} 天、"
        f"緊急關鍵字 {len(cfg['emergency_keywords'])} 個\n"
        f"老師userId：{teacher}\n"
        f"連續訊息門檻：{cfg['burst_minutes']} 分鐘內 {cfg['burst_count']} 則\n"
        f"語氣等級：{cfg['tone']}、老師稱呼：{cfg['teacher_name']}\n\n"
        f"家長會收到：\n{preview}"
    )


def reply(reply_token, text):
    try:
        with ApiClient(configuration) as api_client:
            MessagingApi(api_client).reply_message(
                ReplyMessageRequest(reply_token=reply_token, messages=[TextMessage(text=text)])
            )
    except Exception as e:  # reply token 過期或金鑰錯誤時會到這裡
        print(f"[回覆失敗] {e}", flush=True)


if __name__ == "__main__":
    app.run(port=int(os.environ.get("PORT", 8000)))
