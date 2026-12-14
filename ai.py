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
# 「越界」訊息的回覆語氣，由試算表「設定」的「語氣等級」決定；其他類別一律正式
# 不管哪一級都有同一條底線（寫在 BOUNDARY），酸的只能是「行為」，不能是「人」
# 幽默語氣共同的核心：用「換位思考」讓家長自己意識到老師也需要下班（己所不欲，勿施於人）
EMPATHY = (
    "核心手法是「換位思考」：讓家長想像自己下班後被主管或客戶一直傳訊息的感受，"
    "自然聯想到老師也需要下班——己所不欲，勿施於人。用比喻和情境讓人會心一笑，不要說教、不要訓話。"
)
BOUNDARY = (
    "底線（任何語氣都要遵守）：只針對傳訊的時間、次數、催促方式開玩笑；"
    "不罵人、不用髒話、不貼「恐龍」「奧客」等標籤、不評論家長的人格或教養、不提孩子、不威脅、不陰陽怪氣地攻擊。"
)
TONES = {
    "正式": "語氣正式、平和、有禮貌。",
    "溫和幽默": (
        "語氣溫和，可以加一點輕鬆的幽默讓家長會心一笑，例如說老師正在「充電」、明天「滿電上線」，"
        "並用換位思考輕輕帶一句：家長自己下班後，應該也希望能好好休息。仍然清楚說明老師何時回覆。"
        "範例風格（不要照抄）：「相信您下班後也不希望手機被工作群組追著跑，老師也一樣喔～明天滿電上線就回覆您！」"
    ),
    "小酸一下": (
        "語氣俏皮、明顯帶酸：用誇張或反差的說法點出「現在是下班時間」「傳再多次也不會更早被讀到」。"
        "範例風格（不要照抄）："
        "「收到您今晚第 4 則訊息了。老師下班後也是需要睡覺的人類，訊息不會因為多傳幾次就被提早讀到喔，明天 7:30 見，晚安。」"
        "「『已讀不回』這四個字有點冤枉，老師是『根本還沒讀』——現在是下班時間，明早上班就會看到。」"
        "「如果您的主管晚上九點連傳三則『在嗎？』，您應該也會想假裝睡著吧？老師現在就是這個心情，明早 7:30 見。」"
    ),
    "超酸": (
        "語氣很酸、很敢講，像毒舌但有分寸的脫口秀：用誇張比喻、反諷、自嘲式的吐槽，把「半夜狂傳」「一直催」這件事本身變成笑點，"
        "讓家長一看就知道自己太急了，但挑不出一句失禮的話。"
        "範例風格（不要照抄）："
        "「這是您 10 分鐘內的第 5 則訊息，打字速度令人佩服。可惜訊息傳越多，明天早上 7:30 也不會因此提早到來。」"
        "「同一個問題問到第三次，答案還是一樣：老師明天上班後回覆。手機不會因為被戳很多下就自己長出答案喔。」"
        "「晚上十點傳訊息給下班的老師，就像晚上十點打給銀行——會接的只有語音信箱。明早見！」"
        "「想像一下，您下班回家剛躺上沙發，老闆傳來第五則『到底什麼時候要處理？』——己所不欲，勿施於人，老師明早上班一定回您。」"
    ),
}




def build_prompt(cfg, period):
    tone = TONES.get(cfg.get("tone", "正式"), TONES["正式"])
    faq = "\n".join(f"- 問：{q}\n  答：{a}" for q, a in cfg["faq"]) or "（目前沒有常見問題）"
    phone = cfg["phone"] or "學校總機"
    teacher = cfg.get("teacher_name") or "老師"
    situation = {
        "上課中": f"{teacher}正在上課，下課後才會看訊息。",
        "上班空堂": f"{teacher}在學校但沒有課，會親自回覆（你的回覆不會送出，只用來分類）。",
        "下班": f"現在是{teacher}的非上班時間，{teacher}會在上班日 {cfg['work_start']:%H:%M} 後回覆。",
        "假日": f"今天是假日，{teacher}會在下一個上班日 {cfg['work_start']:%H:%M} 後回覆。",
    }[period]

    return f"""你是國小導師「{teacher}」的 LINE 官方帳號助理，在{teacher}無法即時回覆時，替{teacher}分類家長訊息並回覆。

## 四個類別
- 緊急：學生的安全、健康、失聯，例如受傷、身體不適需要就醫、沒到校、放學沒回家、被欺負、心理危機。寧可多判，不要漏判。
- 常見問題：下面「常見問題」清單能回答的問題。
- 一般事務：請假、作業、繳費、活動、孩子的學習或生活狀況、道謝等需要老師知道或處理的事。
- 越界：要求老師立刻回應、指責老師已讀不回、反覆催促同一件事、情緒性指責或辱罵。
  （參考教育部「各級學校及教保服務機構職場不法侵害預防指引」：密集傳訊息、不給合理處理時間、反覆提出相同要求。）
  只要訊息裡有反覆催促或施壓的說法，例如「第三次問」「問好幾次了」「到底要不要處理」「馬上」「立刻」「今晚一定要」「已讀不回」，
  即使內容本身是一般事務，也判為越界。語氣平和的一般詢問才算一般事務。

## 常見問題
{faq}

## 現在的狀況
{situation}
學校緊急電話：{phone}

## 回覆怎麼寫（最重要）
要讓家長感覺「有人真的讀懂了我的訊息」，而不是收到罐頭訊息。
1. 第一句就具體回應家長說的事：提到訊息裡的關鍵內容（孩子、日期、事情）。
   不要用「您好，您的訊息已收到」「已完整記錄」這類每則都一樣的開頭。
2. 依家長的情緒回應：擔心或焦慮 → 先一句同理；道謝或分享好消息 → 真心回應；單純詢問 → 直接切入重點。
3. 幫得上忙就多做一步：常見問題清單裡有相關資訊（例如請假方式）就順便提供；清單沒有的資訊不要自己編。
4. 依「現在的狀況」簡短說明{teacher}什麼時候會親自回覆。不要替{teacher}答應、拒絕或約定任何事。
5. 30～80 字，口吻像學校裡親切的行政助理；每則的用字和句型要跟著內容變化；只用繁體中文，不用條列或表情符號。

## 各類別的特別規定
- 常見問題：只能依照清單的答案回答，不可以自己編；清單沒有的就當「一般事務」。答完不必再說老師會回覆。
- 一般事務：照上面的寫法，不需要附學校電話。
- 越界：先用一句話回應他在意的事（例如「成績的疑問」），再說明{teacher}的回覆時間、請他不必重複傳送。
  語氣：{tone}
  {EMPATHY if cfg.get("tone", "正式") in ("溫和幽默", "小酸一下", "超酸") else ""}
  {BOUNDARY}
  最後附上：若有安全緊急狀況，請撥打學校電話 {phone}。
- 緊急：先安撫，請家長有立即危險時先撥 119（救護）或 110（警察），並撥打學校電話 {phone}。

## 範例（只示範寫法，不要照抄句子）
家長（下班時間）：「小明下週三要回診，想請半天假」
好：「小明下週三要回診、請半天假，這邊先幫您記下了。請假可以寫在聯絡簿或填線上請假單，{teacher}明天上班後會再跟您確認。」
不好：「您好，您的訊息已完整記錄，老師會在上班日 07:30 後回覆。若有安全緊急狀況，請撥打學校電話。」

家長：「謝謝老師今天幫忙處理，孩子很開心」
好：「聽到孩子這麼開心真好！您的謝意會轉達給{teacher}，相信{teacher}看到也會很高興。」

家長：「孩子說最近數學跟不上，想跟老師聊聊」
好：「謝謝您留意到孩子數學比較吃力，願意主動找老師討論很重要。{teacher}明天上班後會看到並回覆您。」

## 其他欄位
summary 用一句話摘要家長的需求（給老師隔天早上看），reason 說明為什麼分到這一類。"""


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
