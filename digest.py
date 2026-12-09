"""
第 5 步：每日摘要 — 把一段時間內的家長訊息，按類別整理成一則訊息給老師。

不用再呼叫 AI：每則訊息在收到時已經有 AI 寫好的一句摘要，這裡只負責排版，
所以不花 Groq 額度，推播也只用掉 1 則 LINE 額度。
"""
# (紀錄裡的類別, 統計用短名, 段落標題)
ORDER = [
    ("緊急", "緊急", "🔴 緊急（已即時通知過老師）"),
    ("越界", "越界", "🟠 越界／連續催促"),
    ("一般事務", "一般事務", "🔵 一般事務"),
    ("常見問題", "常見問題", "⚪ 常見問題"),
    ("", "未分類", "⚫ 未分類（AI 當時沒有回應）"),
]
MAX_ITEMS_PER_SECTION = 10  # LINE 一則文字訊息最多 5,000 字，太多就只列前 10 則


def build_digest(messages, since, until, name_of):
    """messages：sheets.read_log() 的結果；name_of：userId → 顯示名稱。"""
    header = f"【每日摘要】{since:%m/%d %H:%M} – {until:%m/%d %H:%M}"
    if not messages:
        return f"{header}\n這段時間沒有家長訊息。"

    lines = [header, f"共 {len(messages)} 則：" + "、".join(
        f"{short} {n}" for cat, short, _ in ORDER
        if (n := sum(1 for m in messages if m["category"] == cat))
    )]
    unanswered = sum(1 for m in messages if not m.get("replied", True))
    if unanswered:
        lines.append(f"其中 {unanswered} 則機器人沒有回覆，需要老師親自回")
    for cat, _, label in ORDER:
        items = [m for m in messages if m["category"] == cat]
        if not items:
            continue
        lines.append(f"\n{label}")
        for m in items[:MAX_ITEMS_PER_SECTION]:
            content = m["summary"] or _short(m["text"])
            mark = "" if cat == "緊急" else ("（機器人已回覆）" if m.get("replied", True) else "（機器人未回覆）")
            lines.append(f"• {m['time']:%m/%d %H:%M} {name_of(m['user_id'])}：{content}{mark}")
        if len(items) > MAX_ITEMS_PER_SECTION:
            lines.append(f"…還有 {len(items) - MAX_ITEMS_PER_SECTION} 則，請看試算表「紀錄」")

    # 誰在這段時間傳最多則（越界參考）
    counts = {}
    for m in messages:
        counts[m["user_id"]] = counts.get(m["user_id"], 0) + 1
    top_id, top_n = max(counts.items(), key=lambda kv: kv[1])
    if top_n >= 3:
        lines.append(f"\n傳最多則的是 {name_of(top_id)}（{top_n} 則）")
    return "\n".join(lines)


def _short(text, limit=30):
    text = text.replace("\n", " ")
    return text if len(text) <= limit else text[:limit] + "…"
