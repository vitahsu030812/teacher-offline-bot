"""
第 4 步：用 Groq 把家長訊息分成四類，並寫出回覆。

- 主力模型 openai/gpt-oss-120b，出錯或額度用完自動改用 openai/gpt-oss-20b
- 用 JSON Schema 規定輸出格式，程式拿到的一定是固定欄位
- 推理強度設 low：分類不需要想太久，回應比較快，也比較省 tokens
- 兩個模型都失敗 → 回傳 None，app.py 會改用固定的時段回覆，家長一定收得到回應
"""
import json
import os
import re
import time

from openai import OpenAI, RateLimitError

MODELS = [
    os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b"),
    os.environ.get("GROQ_FALLBACK_MODEL", "openai/gpt-oss-20b"),
]
TIMEOUT_SECONDS = 15  # 每次呼叫最多等 15 秒
MAX_RATE_LIMIT_WAIT = 6  # 碰到每分鐘上限時，Groq 說幾秒內可以再試，就等一下重試（最多 6 秒）
# 最壞情況：主力 15 秒 + 等 6 秒 + 重試 15 秒 + 備援 15 秒 ≈ 51 秒，仍在 reply token 的 1 分鐘內
CATEGORIES = ["緊急", "常見問題", "一般事務", "越界"]

_client = None


def _get_client():
    global _client
    if _client is None:
        _client = OpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=os.environ["GROQ_API_KEY"],
            max_retries=0,  # 不要自動重試，失敗就直接換下一個模型
        )
    return _client


SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": CATEGORIES},
        "reason": {"type": "string"},
        "summary": {"type": "string"},
        "reply": {"type": "string"},
    },
    "required": ["category", "reason", "summary", "reply"],
    "additionalProperties": False,
}


# 「越界」訊息的回覆語氣，由試算表「設定」的「語氣等級」決定；其他類別一律正式
TONES = {
    "正式": "語氣正式、平和、有禮貌。",
    "溫和幽默": (
        "語氣溫和，可以加一點輕鬆的幽默讓家長會心一笑，例如說老師正在「充電」、明天「滿電上線」，"
        "但仍然清楚說明老師何時回覆。"
    ),
    "小酸一下": (
        "語氣俏皮、帶一點點小酸：幽默地點出現在不是老師的上班時間、訊息多傳幾次也不會更早被讀到。"
        "範例風格：「已收到您今晚的第 4 則訊息。老師下班後也是需要睡覺的人類，訊息不會因為多傳幾次就被提早讀到喔。明天 8 點見，晚安。」"
        "仍然要有禮貌：只酸「傳訊的時間與方式」，絕對不罵人、不嘲笑、不評論家長本人或孩子。"
    ),
}


def build_prompt(cfg, period):
    tone = TONES.get(cfg.get("tone", "正式"), TONES["正式"])
    faq = "\n".join(f"- 問：{q}\n  答：{a}" for q, a in cfg["faq"]) or "（目前沒有常見問題）"
    phone = cfg["phone"] or "學校總機"
    situation = {
        "上課中": "老師正在上課，下課後才會看訊息。",
        "上班空堂": "老師在學校但沒有課，會親自回覆（你的回覆不會送出，只用來分類）。",
        "下班": f"現在是老師的非上班時間，老師會在上班日 {cfg['work_start']:%H:%M} 後回覆。",
        "假日": f"今天是假日，老師會在下一個上班日 {cfg['work_start']:%H:%M} 後回覆。",
    }[period]

    return f"""你是國小導師的 LINE 官方帳號助理，在老師無法即時回覆時，替老師分類家長訊息並禮貌回覆。

## 四個類別
- 緊急：學生的安全、健康、失聯，例如受傷、身體不適需要就醫、沒到校、放學沒回家、被欺負、心理危機。寧可多判，不要漏判。
- 常見問題：下面「常見問題」清單能回答的問題。
- 一般事務：請假、作業、繳費、活動、孩子的學習或生活狀況等需要老師親自處理的事。
- 越界：要求老師立刻回應、指責老師已讀不回、反覆催促同一件事、情緒性指責或辱罵。
  （參考教育部「各級學校及教保服務機構職場不法侵害預防指引」：密集傳訊息、不給合理處理時間、反覆提出相同要求。）
  只要訊息裡有反覆催促或施壓的說法，例如「第三次問」「問好幾次了」「到底要不要處理」「馬上」「立刻」「今晚一定要」「已讀不回」，
  即使內容本身是一般事務，也判為越界。語氣平和的一般詢問才算一般事務。

## 常見問題
{faq}

## 現在的狀況
{situation}
學校緊急電話：{phone}

## 回覆規則
1. 只用繁體中文，100 字以內。緊急、常見問題、一般事務的語氣正式、有禮貌。
2. 常見問題：只能依照上面清單的答案回答，不可以自己編答案；清單沒有的就當「一般事務」。
3. 一般事務：說明訊息已記錄、老師何時會回覆，不要替老師答應或拒絕任何事。
4. 越界：說明老師的回覆時間，請家長不必重複傳送。語氣：{tone}
   無論哪種語氣，都只談傳訊的時間與方式，不評論家長本人，不用「恐龍」等標籤，不提孩子的狀況。
5. 緊急：請家長有立即危險時先撥 119（救護）或 110（警察），並撥打學校緊急電話。
6. 一般事務和越界的回覆最後都附上一句：若有安全緊急狀況，請撥打學校電話 {phone}。
7. summary 用一句話摘要家長的需求（給老師隔天早上看），reason 說明為什麼分到這一類。"""


def classify(text, cfg, period):
    """回傳 dict（category, reason, summary, reply, model, tokens）；兩個模型都失敗回傳 None。"""
    messages = [
        {"role": "system", "content": build_prompt(cfg, period)},
        {"role": "user", "content": text},
    ]
    for model in MODELS:
        for attempt in range(2):
            try:
                return _call(model, messages)
            except RateLimitError as e:
                wait = _retry_after(e)
                if attempt == 0 and wait is not None and wait <= MAX_RATE_LIMIT_WAIT:
                    print(f"[AI] {model} 碰到每分鐘上限，等 {wait:.1f} 秒後重試", flush=True)
                    time.sleep(wait + 0.5)
                    continue
                print(f"[AI] {model} 額度用完，改用下一個模型", flush=True)
                break
            except Exception as e:
                print(f"[AI] {model} 失敗：{type(e).__name__}: {e}", flush=True)
                break
    return None


def _call(model, messages):
    response = _get_client().chat.completions.create(
        model=model,
        messages=messages,
        response_format={
            "type": "json_schema",
            "json_schema": {"name": "parent_message", "schema": SCHEMA},
        },
        extra_body={"reasoning_effort": "low"},
        timeout=TIMEOUT_SECONDS,
    )
    result = json.loads(response.choices[0].message.content)
    if result.get("category") not in CATEGORIES:
        raise ValueError(f"AI 回了不存在的類別：{result.get('category')}")
    result["model"] = model
    result["tokens"] = response.usage.total_tokens if response.usage else 0
    return result


def _retry_after(error):
    """從 Groq 的錯誤裡找出「幾秒後可以再試」；找不到回傳 None。"""
    try:
        value = error.response.headers.get("retry-after")
        if value:
            return float(value)
    except Exception:
        pass
    match = re.search(r"try again in ([\d.]+)s", str(error))
    return float(match.group(1)) if match else None
