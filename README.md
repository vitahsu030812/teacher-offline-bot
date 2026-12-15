# 老師下班了 🌙

> 讓老師安心下班，讓重要的事不被漏接。

「老師下班了」是一個 **LINE 官方帳號 AI 小幫手**。老師上課或下班時，由它代替老師回覆家長訊息：

- 用 AI 讀懂家長在問什麼，具體回應、幫忙記下來；
- 遇到「受傷」「霸凌」等緊急字眼，不管幾點都**立即推播給老師**；
- 遇到半夜連環催促的「恐龍家長」，用一點幽默請家長換位思考——**己所不欲，勿施於人**；
- 隔天早上 07:30，把所有訊息整理成一份**每日摘要**傳給老師。

本專案為期末專案作品，以 2026 年 10 月教育部指引明定的「**教師離線權**」為出發點：除了緊急事件，不在下班時間打擾老師。

> ⚠️ 目前為 **Demo 測試階段**，展示用的老師為虛構的「惠惠老師」，家長與學生名稱皆已匿名化。

---

## 功能

| 功能 | 說明 |
|---|---|
| 🚨 緊急關鍵字 | 訊息含「受傷、霸凌、流血…」等關鍵字（可在試算表自訂），立即推播給老師並提醒家長撥打 119／110。同一位家長 5 分鐘內不重複推播。 |
| 🤖 AI 分類與回覆 | 使用 Groq（`openai/gpt-oss-120b`）將訊息分成 **緊急／常見問題／一般事務／越界** 四類，並依內容寫出客製化回覆。AI 只是助理，**不會替老師答應或安排任何事**。 |
| ⏱️ 連續催促偵測 | 預設 10 分鐘內第 3 則訊息時回覆一次提醒，之後保持安靜，避免機器人跟家長對吵。 |
| 🕐 依時段回覆 | 依試算表的上班時間、課表、假日判斷目前是「上課中」「上班空堂」「下班」「假日」。上班空堂不回覆，讓老師親自處理。 |
| 🎚️ 四段語氣 | 正式 → 溫和幽默 → 小酸一下 → 超酸，由老師在試算表自己選。 |
| 📋 每日摘要 | 每天 07:30 推播前一天的訊息摘要，依類別分組，並標示機器人是否已回覆。 |
| 📝 訊息紀錄 | 每則訊息的時間、時段、分類、摘要、是否已回覆都寫入 Google 試算表。 |

### 回覆範例

**一般事務（下班時間）**
> 家長：今天小宇說營養午餐有蔥，我不是早就說過我們小宇不吃蔥？
> 🤖：小宇午餐吃到不喜歡的蔥，讓您擔心了。這件事已經幫您記下來，惠惠老師明天上班後會看到並跟您確認。

**連續催促（語氣：小酸一下）**
> 家長：搞什麼啊／為什麼不回訊息啊／到底在幹嘛？
> 🤖：看來您已經發出第 3 則深夜訊息，鍵盤敲得比早上鬧鐘還響亮。可惜老師明天 07:30 才會上班，訊息再多也不會讓答案提前出現。

---

## 系統架構

```
家長 LINE 訊息
      │
      ▼
LINE Messaging API ──Webhook──▶ Flask（Render）
                                  │  2 秒內回 200，背景執行緒處理
                                  ▼
                 ① 緊急關鍵字 ──命中──▶ 推播老師 + 回覆家長
                                  ▼
                 ② 連續催促計數
                                  ▼
                 ③ Groq AI 分類 + 撰寫回覆（JSON Schema 輸出）
                                  ▼
                 ④ 依時段決定是否回覆、怎麼回覆
                                  ▼
                 Google 試算表（設定／課表／假日／FAQ／關鍵字／紀錄）

cron-job.org ──每 10 分鐘──▶ /        （喚醒免費主機）
cron-job.org ──平日 07:30──▶ /digest  （每日摘要推播）
```

## 使用技術（全部免費方案）

| 項目 | 服務 |
|---|---|
| 聊天介面 | LINE Official Account + Messaging API（line-bot-sdk v3） |
| 後端 | Python 3 + Flask + gunicorn |
| AI | Groq API（`openai/gpt-oss-120b`，備援 `openai/gpt-oss-20b`），透過 OpenAI 相容介面呼叫 |
| 資料／設定 | Google Sheets（gspread + 服務帳戶） |
| 部署 | Render 免費 Web Service |
| 排程 | cron-job.org |
| 本機測試 | ngrok |

---

## 專案結構

```
├── app.py               # Flask 主程式：Webhook、指令、回覆流程、/digest
├── ai.py                # Groq 呼叫、提示詞、語氣設定、重試與備援模型
├── sheets.py            # Google 試算表讀寫、設定快取、時段判斷
├── rules.py             # 緊急關鍵字、連續訊息計數、推播冷卻
├── digest.py            # 每日摘要內容
├── test_groq.py         # 測試 Groq 金鑰是否可用
├── test_ai.py           # 50 則訊息的分類準確度測試
├── test_reply.py        # 產生回覆範例（python test_reply.py 酸 → 比較四種語氣）
├── requirements.txt
├── .env.example         # 環境變數範本
└── 老師下班了_設定範本.xlsx  # Google 試算表範本
```

---

## 安裝與執行

### 1. 事前準備

- [LINE Developers](https://developers.line.biz/) 建立 Messaging API channel，取得 **Channel secret** 與 **Channel access token**
- [Groq Console](https://console.groq.com/) 建立 API Key
- [Google Cloud Console](https://console.cloud.google.com/) 建立服務帳戶、啟用 Google Sheets API 與 Google Drive API，下載 JSON 金鑰
- 把 `老師下班了_設定範本.xlsx` 上傳到 Google 雲端硬碟，**另存為 Google 試算表**，並共用給服務帳戶的 email（編輯者）

### 2. 本機執行

```bash
git clone https://github.com/<你的帳號>/<repo 名稱>.git
cd <repo 名稱>

python -m venv linebot-env
# Windows
linebot-env\Scripts\activate
# macOS / Linux
source linebot-env/bin/activate

python -m pip install -r requirements.txt

copy .env.example .env      # macOS / Linux 用 cp
# 編輯 .env 填入金鑰，並把服務帳戶金鑰放在 app.py 旁邊，命名為 service_account.json

python app.py               # 伺服器跑在 http://127.0.0.1:8000
```

另開一個終端機用 ngrok 建立對外網址，並把 `https://<ngrok 網址>/callback` 填到 LINE Developers 的 **Webhook URL**：

```bash
ngrok http 8000
```

### 3. 環境變數

| 變數 | 說明 |
|---|---|
| `LINE_CHANNEL_SECRET` | LINE channel 的 Channel secret（不是 Channel ID） |
| `LINE_CHANNEL_ACCESS_TOKEN` | LINE channel 的 long-lived access token |
| `GROQ_API_KEY` | Groq API Key |
| `GOOGLE_SHEET_ID` | 試算表網址中 `/d/` 與 `/edit` 之間的字串 |
| `GOOGLE_SERVICE_ACCOUNT_FILE` | 本機用：服務帳戶金鑰檔名（預設 `service_account.json`） |
| `GOOGLE_SERVICE_ACCOUNT_JSON` | 部署用：直接貼上整份服務帳戶 JSON 內容 |
| `DIGEST_KEY` | 每日摘要網址的密碼，自己取一串英數字 |

### 4. 部署到 Render

1. 在 Render 建立 **Web Service**，連結這個 GitHub repo
2. Build Command：`pip install -r requirements.txt`
3. Start Command：
   ```
   gunicorn app:app --bind 0.0.0.0:$PORT --workers 1 --threads 4 --timeout 120
   ```
4. 在 Environment 填入上表的環境變數（用 `GOOGLE_SERVICE_ACCOUNT_JSON`，不要上傳金鑰檔）
5. 把 LINE Webhook URL 改成 `https://<你的服務>.onrender.com/callback`，並開啟 **Use webhook** 與 **Webhook redelivery**

### 5. 設定排程（cron-job.org）

| 工作 | 網址 | 時間 |
|---|---|---|
| 保持喚醒 | `https://<你的服務>.onrender.com/` | 每 10 分鐘 |
| 每日摘要 | `https://<你的服務>.onrender.com/digest?key=<DIGEST_KEY>` | 週一至週五 07:30（時區 Asia/Taipei） |

---

## Google 試算表設定

| 工作表 | 內容 |
|---|---|
| **設定** | 上班開始、上班結束、連續訊息則數、連續訊息分鐘、語氣等級、老師稱呼、老師userId、學校緊急電話 |
| **課表** | 星期、開始、結束（上課時段） |
| **假日** | 不上班的日期 |
| **FAQ** | 常見問題與標準答案，AI 回覆時會參考 |
| **緊急關鍵字** | 一行一個；留空則使用內建 29 個關鍵字 |
| **紀錄** | 程式自動寫入：時間、userId、訊息、時段、分類、摘要、機器人回覆 |

設定修改後最多 10 分鐘生效（有快取），用 `/測試` 指令可立即重新載入。

## LINE 指令（僅限老師本人）

| 指令 | 用途 |
|---|---|
| `/測試` | 顯示現在的時段、語氣與老師稱呼，並重新載入試算表 |
| `/測試 2026-12-09 22:00` | 模擬指定時間的時段判斷 |
| `/分類 訊息內容` | 只看 AI 的分類與回覆，不推播、不寫紀錄 |
| `/摘要` | 立即查看目前的摘要（不推播、不更新「上次摘要」） |

> 老師的 userId 可在第一次傳訊息給官方帳號時，從伺服器 log 中找到 `U` 開頭的字串，填入「設定」的 `老師userId`。

---

## 測試結果

以 `test_ai.py` 測試 50 則模擬家長訊息：

| 指標 | 結果 |
|---|---|
| 整體分類準確率 | **49 / 50（98%）** |
| 緊急訊息 | 12 / 12，**0 次誤報** |
| 越界訊息 | 14 / 15 |
| 平均每則用量 | 約 1,600 tokens |

## 免費額度與限制

- **LINE**：回覆（reply）免費；推播（push）免費方案每月 200 則，緊急通知與每日摘要會用到
- **Groq**：免費方案約 30 次／分鐘、1,000 次／日；遇到 429 會自動等待重試，再改用備援模型
- **Render**：免費主機閒置會休眠，靠 cron-job.org 每 10 分鐘喚醒
- AI 判斷仍可能出錯，緊急狀況以關鍵字比對為主要保障；本系統**不取代**學校正式的通報流程

## 安全性

以下檔案已列入 `.gitignore`，**請勿上傳到 GitHub**：

```
.env
service_account.json
linebot-env/
ngrok.exe
ai_test_results.csv
```

如果金鑰不小心外流，請到對應的後台重新產生（LINE、Groq、Google Cloud、ngrok）。

---

## 設計理念

韓劇《鐵拳教育》用強硬的手段替老師出氣；這個專案想做的是另一種保護——
**保護老師，不一定需要鐵拳。好好劃清界線，也是一種溫柔的力量。**

機器人回覆的原則：

- 不罵人、不貼標籤、不評論家長或孩子
- 只說明老師什麼時候會親自回覆，不替老師做任何承諾
- 對連環催促用幽默提醒，請家長換位思考：您下班後，應該也不希望主管一直傳「在嗎？」吧？

---

*期末專案作品｜LINE 官方帳號 × Groq AI*
