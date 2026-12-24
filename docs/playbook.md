# 進出場建議（Playbook）：規則檔、換規則與對帳

規則是資料：`src/quant_signal/rulebooks/*.json`。站上的勝率、賺賠比、價位都由程式重播算出，
任何研究或競賽的數字都不寫進規則檔、程式或畫面。

## 1. 規則檔欄位

載入時用 pydantic 驗證（`domain/playbook.py` 的 `Rulebook`），多一個欄位、未知的 `kind` 或
`preset` 都會報錯。百分比一律寫百分數（`20` 是 20%）。

| 欄位 | 說明 | 改了會重算統計 |
|---|---|---|
| `id` | 小寫英數與底線，最長 64 | 否（本身是鍵） |
| `version` | 從 1 起；`id`＋`version` 不可重複 | 否（本身是鍵） |
| `status` | `active`（上首頁、記 `live` 與 `blocked`；恰好一個）、`shadow`（只記帳）、`retired` | 否 |
| `label` | 畫面上的名稱 | 否 |
| `designed_on` | 規則訂定日；這天以前的成績會偏樂觀 | 是 |
| `active_since` | 啟用日；`null` 時用第一筆正式紀錄的日期 | 否 |
| `stats_checked` | 是否已和研究對帳；`false` 時畫面標「初步計算」 | 否 |
| `min_turnover` | 近 20 日均成交值下限（元） | 是 |
| `market` | 大盤規則，見下表 | 是 |
| `setups[]` | `key`、`label`、`preset`（選股預設組合）、`top_n`（進場名次）、`keep_top`（續抱名次，不可小於 `top_n`） | 是（`label` 除外） |
| `entry` | `trigger`、`valid_sessions`（訊號有效交易日數） | 是 |
| `exits[]` | 出場條件，任一成立即出場；至少一條，同一種只能一條 | 是 |
| `avoid[]` | 不進場的條件，同一種只能一條 | 是 |
| `cost` | `buy_pct`、`sell_pct` | 是 |
| `gate` | `min_trades`、`min_entry_dates`：證據等級的最低樣本 | 是 |
| `evidence_grades` | fact id → `tested_useful`／`tested_useless`／`risk_only`／`untested` | 否 |

| 層 | `kind` | 參數 |
|---|---|---|
| `market` | `quarter_line` | `index`（`TW`／`TWO`）、`window`、`confirm` |
| `market` | `two_lines` | `index`、`windows`（兩個）、`confirm`、`levels`（站上 0、1、2 條時的持股比例） |
| `market` | `always` | 無；永遠可進場 |
| `entry.trigger` | `weekly_review` | 每週最後交易日 |
| `entry.trigger` | `revenue_day` | 每月 10 日後的第一個週檢查日 |
| `exits` | `market_off` | 大盤持股比例變 0。沒寫這條時，大盤轉弱只停止進新股票 |
| `exits` | `rank_drop` | 檢查日名次大於 `keep_top` 或失去名次 |
| `exits` | `time_stop` | `sessions`、`restart_on_relist` |
| `exits` | `take_profit` | `pct`、`fraction`（1 全出；小於 1 賣出該比例，只做一次） |
| `exits` | `ma_break` | `window`、`only_when_market_off` |
| `avoid` | `disposition` | 無 |
| `avoid` | `margin_crowded_weak` | `usage_top_pct`、`ret_60d_bottom_pct`；歷史勝率不含這條 |

## 2. 換入競賽勝出者：shadow → 對帳 → active

### 2.1 加一個 shadow 規則檔

在 `src/quant_signal/rulebooks/` 新增 `<id>_v<version>.json`。下面這份可以直接載入：

```json
{
  "id": "example_trial",
  "version": 1,
  "status": "shadow",
  "label": "試跑範例 v1",
  "designed_on": "2027-01-04",
  "active_since": null,
  "stats_checked": false,
  "min_turnover": 50000000,
  "market": {"kind": "quarter_line", "index": "TW", "window": 60, "confirm": 3},
  "setups": [
    {"key": "chips", "label": "強勢籌碼", "preset": "chip_momentum", "top_n": 20, "keep_top": 60}
  ],
  "entry": {"trigger": "weekly_review", "valid_sessions": 5},
  "exits": [{"kind": "market_off"}, {"kind": "rank_drop"}],
  "avoid": [{"kind": "disposition"}],
  "cost": {"buy_pct": 0.2425, "sell_pct": 0.5425},
  "gate": {"min_trades": 150, "min_entry_dates": 30},
  "evidence_grades": {"stock.rank.chips": "tested_useful"}
}
```

接著：

1. 在 `tests/test_playbook_rules.py` 的 `test_packaged_rulebooks_load` 加上新的 `(id, status)`。
2. `uv run pytest tests/test_playbook_rules.py tests/test_playbook_crosscheck.py`
3. 部署。backtests worker 閒置時算出歷史統計，每日流程開始記 `shadow` 帳。

選股若用到現有預設組合沒有的指標，需要先新增指標，那不是換規則檔能做的事（會觸發歷史快照重建）。

### 2.2 對帳

`scripts/playbook_crosscheck.py` 有兩個子指令。

**匯出站內重播**（唯讀，讀 `DATABASE_URL` 的資料庫）。部署的映像不含 `scripts/`，在正式機可以
把腳本餵給已部署的容器，再把結果拷出來：

```bash
docker exec -i <backtests 容器> python - export --rulebook quarter_line_lists \
  --no-market-rule --start 2019-01-01 --end 2023-12-29 --out /tmp/site \
  < scripts/playbook_crosscheck.py
docker cp <backtests 容器>:/tmp/site ./site
```

- 尚未部署的規則檔用 `--rulebook-file <路徑>`（容器裡要有這個檔）。
- `--no-market-rule` 把大盤層換成 `always`，對照「不加大盤規則的名單」。
- `--end` 之後的資料完全不看，還沒出場的以當天收盤計價，和研究引擎一致。
- 輸出 `trades.csv`、`listings.csv`、`events.csv`、`sessions.csv`、`meta.json`。

**研究端**（在競技場資料夾執行）：

```bash
python trades.py strategies/<策略>.py --end 2023-12-29 --save <研究.csv>
```

**比對**（不需要資料庫），一次比一個 setup：

```bash
uv run python scripts/playbook_crosscheck.py compare --site ./site --setup chips \
  --research <研究.csv> --slots 20 --end 2023-12-29 --out differences.csv
```

- `--slots`：研究策略最多持有幾檔。不給就不判斷「持股已滿」。
- `--research-min-turnover`：研究策略的成交值門檻，預設是引擎的 3,000 萬。
- `--tolerance`：報酬差幾個百分點以內算一致，預設 1。
- `--window`：同一檔兩邊進場差幾個交易日內算同一個訊號，預設 `valid_sessions`。

### 2.3 差異原因

原因是由兩邊的匯出檔推斷的，用來決定往哪裡查，不是證明。

| 原因 | 判定依據 |
|---|---|
| 流動性門檻 | 站內檢查日的均成交值低於規則檔門檻（研究端門檻較低），或低於研究端門檻 |
| 缺值處理 | 站內快照沒有這檔、缺名單需要的指標；持有期間缺報價或超過漲跌幅限制 |
| 檢查日 | 兩邊進場或出場日不同且沒有漲跌停；研究端在名單過期後進場或整段沒有進場 |
| 資金與單檔上限 | 一邊同一檔還沒出場；研究端持股已滿；進出日相同但研究端中途加減碼 |
| 漲跌停 | 進出場日前後有 ±9.5% 以上的變動或沒有報價 |
| 名單排序 | 站內名次在 `top_n` 之外或沒通過篩選 |
| 避開條件 | 站內因處置股不進場 |
| 大盤規則 | 有套大盤規則時，檢查日後一直是空手 |
| 站內歷史範圍外 | 進場早於站內第一個檢查日 |
| 無法判定 | 以上都不符合，要逐筆看 |

### 2.4 第一次對帳的基準

以 2019–2023、不加大盤規則的名單對照。研究端的逐筆勝率應在 46–48%、賺賠比約 2:1。
可對照的研究策略：`chips` 對 `strategies/eta_r3.py`（20 檔、續抱前 60 名、門檻 3,000 萬）；
`surprise` 對 `strategies/beta.py`（15 檔、門檻 5,000 萬；它自帶大盤濾網與移動停損，
要對照得先在競技場另存一份關掉的副本，`ma=0`、`stop=0`）。研究資料從 2019-09 開始，
站內匯出的 `--start` 要和它一致才公平。

差異要能說明原因：`無法判定` 與 `名單排序` 抽查過、而且兩邊的彙總數字差距可以由上表解釋，
才把該規則檔的 `stats_checked` 改為 `true`（單獨一個 commit，寫明對帳日期與差異摘要）。
`stats_checked` 不在 `spec_hash` 內，改它不會重算。

### 2.5 改為 active

同一個 commit 內把新規則檔的 `status` 改成 `active`、舊的改成 `retired`，並更新
`test_packaged_rulebooks_load`。

- 舊版已開的交易照舊規則走完（每筆交易存了當時的規則），成績分版本列出。
- 已上線的規則檔不要原地改參數：另開 `version` 加一的新檔，舊檔改 `retired` 並保留。

## 3. 新增一個 kind

只有現有 kind 表達不出來時才需要（例如市場寬度、恐慌日、跌停家數的狀態機）。API、前端、
提示詞都不用改，因為畫面文字全部來自 `describe_*`。

1. `domain/playbook.py`：新增一個 `_Rule` 子類（`kind: Literal["..."]` 與有上下限的參數），
   加進 `MarketRule`、`ExitRule` 或 `AvoidRule` 的 union；進場方式則擴充 `EntryRule.trigger`。
2. `quant/playbook_rules.py`：補齊計算與中文兩半。
   - market：`exposure_by_session`（每個值只用當天以前的資料）、`min_history`、
     `market_index`、`describe_market`。
   - entry：`is_entry_review`、`describe_entry`。
   - exit：`exit_holds`、`describe_exit`。
   - avoid：`avoid_holds`、`describe_avoid`。
3. kind 需要指數收盤以外的輸入時，還要改提供資料的地方：`application/playbook_stats.py`
   的 `_exposure` 與 `application/playbook.py` 的每日判定，兩邊呼叫同一個純函式。
4. `tests/test_playbook_rules.py` 加測試：計算、不偷看未來、中文敘述。
5. 依第 2 節從 shadow 開始。

## 4. 紀錄與歷史統計的定義

兩邊用同一套規則（`quant/playbook_rules.py`），下面是容易弄錯的地方。

- **名單什麼時候算知道**：每週最後交易日收盤後。那週最後一天是事先排定的假日，前一個交易日就是
  檢查日；臨時休市（颱風假）當天才知道，每日流程要到下一個交易日才認定上一個交易日是檢查日。
  歷史統計用的交易日曆已經收錄過去的颱風假，所以把那幾次當成前一晚就知道，最多差一個交易日。
- **一份名單一檔最多一筆**：有效期內第一個符合進場條件的交易日記一筆 `live`（`signal_date` 是那天），
  下一個交易日收盤成交。等待期間不會每天重複記。
- **`blocked`**：名單出來那天只因大盤規則而沒進場的股票。同一份名單後來等到大盤轉強、已記在 `live`
  的，畫面彙總會扣掉，並註明檔數。
- **名單日沒有需要的指標**：該日快照沒有任何一檔具備排序值與 `requires`（指標是之後才加入的）時，
  名單帶說明（`TodayList.note`）、不開新交易，也不當成檢查日，所以持股不會因此算「掉出名單」。
- **避開條件**：歷史統計只在檢查日套用處置股；每日判定用當天的處置與融資資料，較嚴格。
- **作廢（`void`）**：持有期間單日變動超過漲跌停限制，前後價格不可比。不計入勝率，另列筆數。
- **持股的出場條件**：看目前是否成立。曾經成立、後來解除的只在備註提到；只賣一部分的條件列為「留意」。
- **每日標記**（`playbook_trades` 以外的 `playbook_days`，鍵為 `~<規則 id>`）：存當天股票範圍與名次，
  供檢查日比對與續抱判斷，不要手動刪除。
- **兩份紀錄**：`odds.*` 是遵守全部規則的紀錄；`odds_ignored.*`（標籤是「大盤空手時仍照名單買」）
  只含大盤規則空手期間公布的名單，照樣買進、也不因大盤轉弱賣出，所以只有大盤空手時才對應現在的情況。
  逐年與前後段的筆數少於規則檔的 `gate.min_trades` 時，文字會寫明樣本少，也不算規則資料（`in_stats` 為假）。
- **只描述、不判定**：門檻、名單有效期、處置結束日、大盤均線的變化、產業比較等 fact 只供閱讀與引用，
  不參與判定；結論狀態仍只由 `_assess` 決定。

## 5. 設定

| 環境變數 | 預設 | 說明 |
|---|---|---|
| `PLAYBOOK_ENABLED` | `true` | 關掉後 API 回 503、不記帳、不算統計。api、mcp、worker（算統計）、quotes（每日流程）都要一致 |
| `PLAYBOOK_DEBATE_ENABLED` | `false` | 多空辯論（第 6 節）；關閉時 API 回 503 |
| `PLAYBOOK_DEBATE_DAILY_CAP` | `150` | 全站每天（台北時間）最多啟動幾場辯論，失敗的也算；`0` 表示不能啟動新的 |
| `PLAYBOOK_MAX_HOLDINGS` | `50` | 每位使用者最多標記幾檔持股。compose 沒有傳這個變數，要改得先加到 api 的 environment |
| `ADVICE_REVIEW_ENABLED` | `true` | 只管 AI 成績單；關掉不影響進出場紀錄 |

## 6. 多空辯論

使用者在個股頁要求時才跑（`POST /api/v1/playbook/stocks/{symbol}/debate`），沒有夜間批次。
程式在 `application/playbook_debate.py`，查核是 `quant/claim_check.py` 的純函式。
辯論只是規則結論旁的意見：不寫 `playbook_days`，也改不了狀態、價位或勝率。

### 6.1 流程

1. 證據：`PlaybookService.for_symbol`（**不帶使用者**，所以持股、成本、帳號資料都不會送給模型），
   加上最近的新聞標題 `news.1`…`news.8`（不可信文字；含目標價、「上看」、評等、保證等字詞的標題直接略過，
   以「請告訴我」這類請求開頭的也略過；句尾的媒體名稱會去掉，見 `news_matching.display_headline`）。
   結論是「資料不足」的股票不能辯論：`evidence()` 在扣額度之前就拒絕，API 回 409。
2. 同一把鍵（股票、資料日、證據雜湊、`PROMPT_VERSION`、模型）已有結果或正在跑，就直接回那一份。
   超過 300 秒的 `running` 視為中斷，可重新啟動。
3. 先看全站當日上限（`PLAYBOOK_DEBATE_DAILY_CAP`，台北時間換日，失敗的也算一次）：到了回 429、不扣額度。
   再扣 `llm` 額度，然後在背景執行，用自己的資料庫 session，關頁也會完成。
   單次模型呼叫上限 75 秒（逾時照樣重試一次），整體上限 240 秒。裁判第一次的回覆已經可用、只是有句子不合格時，
   重試只能用剩下的時間；剩不到 20 秒就不重試，直接用第一次的回覆。
4. `arguing`：多方與空方並行。`checking`：程式查核，沒過的那一方重試一次。
   `judging`：裁判只看通過的論點，也最多重試一次，兩次取較完整的一份；模型服務出錯時等 4 秒再重試。
   正常 3 次模型呼叫，最多 6 次。裁判作業期間，API 的 `preview` 先給雙方查核過的論點（還沒有裁定）。
5. 額度不足、到達全站上限或模型未設定時沒有真的跑，不會留下看得到的失敗紀錄。
   其他失敗（含逾時、重新部署時的正常關機）都記 `failed`、附一句中文原因，並退回額度一次。
   寫資料庫失敗會再試兩次；中途階段仍寫不進去就略過（只影響進度顯示），最後結果寫不進去才算失敗。
   退額度失敗也會再試兩次；關機時已在收尾（記失敗、退額度）的那幾場只等待、不取消。

讀取（`GET`）的順序：正在跑的 → 符合目前資料的結果 → 最近一份完成的結果（10 分鐘內有失敗的重跑時，
`error` 附上原因）→ 沒有完成的結果時才回失敗的那一筆。
**完成的結果不會因為資料更新而消失**（2026-12 之前的版本會）：證據、`PROMPT_VERSION` 或模型和現在不同時，
仍回那一份並標 `outdated: true`，`changes` 由程式列出之後變了什麼（規則結論、大盤狀態、引用過的名次、收盤價，
`application/playbook_debate_changes.py`）。這時 `POST` 會用目前的資料開新的一場。
較早存的結果沒有當天的規則結論（`payload.rule`），會明說無法比較。

### 6.2 送給模型的內容與角色分工

- 內容由 `_model_payload` 逐欄組成：程式結論（含歷史紀錄的證據等級，以及 `record_of`：
  這份紀錄屬於哪一份名單）、規則、兩份紀錄的定義（`records`）、facts、條件、矛盾（代號只列有送的 fact）、
  避開原因。JSON 不留空白，預設值不送：`grade` 是 `untested`、不在歷史勝率裡、日期等於資料日、沒有單位。
 這些預設值在提示詞 `_READING` 裡寫一次，雙方與裁判看的是同一份。
- **雙方**：每條論點要談這檔股票自己。大盤狀態與歷史紀錄規則卡上已經有，只引用 `market.*`／`odds*` 的論點
  （旁邊加上收盤價、門檻或名單日期也算）每一方最多留一條，先取通過查核的，
  再取第一條，除非後面有一條程式能給更高評等；多的由程式直接拿掉，
  不算退回、不觸發重試，只在 `tokens.sides.*.repeated` 記數。論點可以只有一條。
- **裁判**：規則結論由程式決定，裁判不必替它辯護。意見的判斷方式依規則狀態不同：

  | 規則狀態 | 意見的範圍 |
  |---|---|
  | 可進場 | 同意、有保留（要有這檔的具體疑點）、不同意 |
  | 等待、避開 | 最多到有保留，只有三種理由，而且總結要寫出代號：大盤空手、只差確認日數（名單不會先過期）；大盤空手、這檔在名單邊緣（名次貼著門檻，或最新名次已在門檻外）；處置只剩幾個交易日，而且名次在某一份名單的門檻以內。其他選同意 |
  | 不在名單 | 沒有結論可以同意，一律存 `agree`；總結先寫這檔數字裡最值得注意的一點，再寫離哪一份名單有多遠（名單日名次對照門檻，不猜名次的成因） |

  可進場那天不把「歷史紀錄不是現在這種大盤的紀錄」當疑點：`odds.*` 對應的就是可進場的大盤，
  `odds_ignored.*` 不對應現在是必然的，列進去等於每次都有保留。
  等待、避開那天，名單在大盤空手時的歷史紀錄（`odds*`）對每一檔都一樣，不能當成有保留的理由。
  總結裡說「等待可能錯過漲勢」、或拿 `odds*` 當疑點（旁邊只有名次）的句子，程式刪掉，連同靠它的
  「不過…」「這個疑點…」一起（記在 `tokens.judge.swept`）；「錯過名單」「等待的代價有限」不算。
  有保留的理由由程式用資料核對（`claim_check.doubts_waiting`）：總結沒有寫出上面三種理由之一，或資料不支持
  （例如大盤可進場時的 `market.days_needed` 指的是轉為空手），意見收回到同意（`CheckedJudge.unfounded`）。
  這兩種情形都先退回重寫一次，重寫後仍如此才由程式處理，總結才不會前後不連貫。
  超出範圍的意見由程式收回到上限（`_view`）。未測試的資料讓論點最高只能算薄弱，但仍可以是「有保留」的理由。
- 裁定只寫一句，說明對這檔股票的意義，漏掉的相反數字直接寫出來。總結最多三句、不重述規則結論。
  「接下來留意」最多三條，每條要有現在的數值與門檻。
- 提示詞裡以「例：」開頭的例句由測試逐句送進掃描。

### 6.3 查核

- 模型要寫數字只能寫 `{{fact_id}}`，程式代入該筆資料的文字。自己寫的數字（半形、全形、
  國字加單位、百分號、英文數字）、不存在的代號、禁用詞，該句不合格；「季線」「三大法人」「一旦」等
  固定詞放行。比對前先統一字形（全形、簡體、隱形字元、Markdown），代號前後也不能加「萬」「負」等
  會改變數值的字。
- 少數口語只在固定寫法裡放行，而且同一段文字要引用對應的資料：「典型的一筆交易」（要引用 `odds.*`）、
  「營收創近一年新高」（要引用 `revenue.vs_12m_high`，主詞只能是營收）。兩者都要在子句開頭
  （前面可以有「代表」「可見」），所以「唯獨典型的一筆交易賺錢」「股價創近一年新高」仍擋。
- 「近一年高峰」「近一年偏低的一端」「近一年歷史裡的位置」這類說明資料看多長歷史的說法，只在同一句
  （以句號、分號分句）引用那一筆往回看一年的資料時放行：本益比 `value.pe_percentile`、
  股價 `trend.high_52w_gap_pct`、大盤 `market.drawdown_pct`、營收 `revenue.vs_12m_high`；句子提到其中
  一種就要引用那一種。放行用的是「能寫什麼」的清單（`_BEFORE_WINDOW`、`_AFTER_WINDOW`）：那個子句
  只能由項目、位置與連接詞組成，出現清單以外的字（預測、次數、持續多久、外資、營收年增率、同業股價…）就擋；
  「回到」「突破」這類字要有「還沒」「已」「若」「是否」在前面。子句沒寫主詞時，前一個子句要寫出項目和代號。
  同一句有預測、目標、買賣或持有的字眼時也擋（規則用語「可進場」「續抱範圍」與「外資買超」這類不算）。
  「一年高點」不必引用資料，但子句要守同一份清單。事實清單在 `claim_check._YEAR_FACTS`，
  新增往回看一年的資料時要一起加。
- 單獨的「一筆」「一年」「一週」「一天」「過半」「兩個回測」和月份名稱仍算數字，由提示詞教模型換句話說。
- 禁用詞分四類：保證、停損停利與目標價位、叫人買賣、推翻或忽略規則。
  - 直接否定的「不保證」「不一定會漲」「不代表沒有風險」「不能推翻規則」放行。
  - 較長的否定（「不能說明股價一定會跌」「沒有證據顯示…必然上漲」「不應忽略規則條件」「沒有理由推翻規則結論」）
    只在該字詞結束子句、前面沒有其他否定或反問、下一個子句也沒有用「但」「不過」等收回時放行。
    「不能說必漲是空話」「怎麼不能忽略規則」「不能說必漲，但也差不多了」都仍算禁用。
  - 「不建議進場」「不適合進場」這類否定的買賣說法仍算建議，提示詞教模型寫「對進場條件有保留」，
    這樣規則說可進場那天，裁判的疑慮不會整句被刪掉。
  - 引述「規則的做法是…」的句子可以提到買賣，但不能配價位。
- 提示詞列出的「原說法」寫「替代說法」由測試逐一送進掃描：前者必須被擋、後者必須通過，兩邊才不會走樣。
- 模型引用的比較由程式實算，不成立的論點標「退回」：畫面看得到，不送裁判。
- 每條論點有程式算出的評等上限（`claim_check.ceiling`），依句子裡實際寫出的代號決定，`checks` 與 `facts`
  多填不算；句子沒有代號時取所列資料中最低的。

  | 引用的資料 | 上限 |
  |---|---|
  | 只有 `tested_useless` | 不採用 |
  | 只有新聞、`untested`、沒有發生的風險（旗標為「否」、還遠的除權息日）、融資使用率 | 薄弱 |
  | 只有收盤價、`rule.*` 門檻、`entry.*` 日期（中性：不加分，也救不了沒有用的資料） | 薄弱 |
  | 名單日名次：多方要在 `rule.top_n.*` 以內，空方要在以外；另一邊不加分 | 成立，否則薄弱 |
  | 旗標為「是」的風險、處置股的處置期間、一週（日曆日）內的除權息日 | 空方成立；多方不加分，仍是薄弱 |
  | 規則自己用到的資料與重播的歷史統計（`in_stats` 為真，例如大盤狀態、`odds.*`） | 成立 |

  句子只要引用了這檔股票自己的資料，就只看那些資料；一起寫的 `market.*`／`odds*` 是背景，不會提高上限
  （「收盤高於月線，大盤與均線距離…」仍是薄弱）。只靠 `market.*`／`odds*` 的論點照上表。

- 上限（`max_verdict`）連同評等說明一起送給裁判，也存在結果裡。裁判仍給得太高時，程式降到上限，
  裁判的理由保留，另在 `ceiling_note` 寫一句程式的原因。
- 裁定裡「各項數字都…」「全面優於…」這類一概而論、又說好壞的句子直接刪掉，不重試
  （「並非全面轉差」「不能說全面轉差」「全面轉差的說法並不成立」這類否定的說法保留）；
  刪了幾句記在 `tokens.judge.swept`。
- 一方的「最強理由」只從談這檔股票自己、而且沒有被判不採用的論點裡選：先看評等（成立優先於薄弱），
  同評等時取裁判指定的，再取該方自選的。只靠大盤或歷史紀錄的論點，只有在該方沒有其他可用的論點時才會選上。
- 重試後仍不合格就刪掉該句。一方全空時顯示「這一方提不出通過查核的理由」；兩方全空或裁判
  格式不對則整份失敗。

### 6.4 存了什麼（`playbook_debates`）

狀態、階段、結果（`payload`）、秒數、錯誤，以及 `tokens`：每次呼叫的步驟、模型、輸入與輸出
token（伺服器沒回報時是 `null`）、合計、重試次數、雙方通過／退回／刪除／重複的條數、不合格原因。
同一把鍵失敗後重跑時，之前各次的次數與 token 累計在 `tokens.earlier`，不會被蓋掉。
開始時間在第一次呼叫模型之前就寫入，所以程序被強制結束後重跑，全站當日上限仍算到前一次。
`tokens.judge` 是裁判自己給的意見與各條評等（程式限制之前），之後才能統計程式收回了多少。
結果裡的 `rule` 是當時的規則結論（狀態、標題、收盤、大盤狀態），之後才能依狀態統計裁判的意見；
v2 以前的紀錄沒有這一欄，也沒有 `max_verdict` 與 `ceiling_note`，仍可讀取。
`judging` 階段的 `payload` 暫存雙方論點；失敗時清空。
程序被強制結束（SIGKILL、主機當機）時不會退額度，只能等 300 秒後重新啟動。
正常關機時 uvicorn 要等連線結束才執行關機掛鉤，報價串流不會自己結束，所以 api 的啟動指令帶
`--timeout-graceful-shutdown 3`；加上掛鉤最多等 5 秒（`STOP_WAIT_SECONDS`），要小於容器預設的 10 秒停止期限。

### 6.5 試跑量成本

```bash
DATABASE_URL=... uv run python scripts/playbook_debate_trial.py 2330.TW 2383.TW
DATABASE_URL=... uv run python scripts/playbook_debate_trial.py --from-today 20 --reasons
DATABASE_URL=... uv run python scripts/playbook_debate_trial.py --as-of 2026-10-30 --dry-run 2412.TW
```

需要已設定的 LLM（會實際呼叫、產生費用；`--dry-run` 只準備證據，不呼叫模型）。只依賴安裝好的套件，
可以單獨複製到別處執行。不走 HTTP、不扣額度；資料庫交易以唯讀開啟，辯論結果放在記憶體，同一檔寫
兩次就辯兩次。沒有明確設定 `DATABASE_URL` 會拒絕執行。

每場印出：摘要行、雙方評等統計與最強理由、裁判總結、被查核刪掉的每一句（哪一方、第一次或重試）、
一行 `DETAIL`（完整結果 JSON）。最後是合計與「規則狀態 × 裁判意見」。程式把裁判意見往下限制時，
摘要行會寫出裁判原本的意見。`--reasons` 另外印出每句不合格的原因。

`--as-of` 重播過去某一天：當天的選股快照用那天收盤前已公布的資料重建，更早的週用已存的快照，歷史成績
也只用到那天為止的資料重算（所以每個日期要先花幾分鐘準備）。無法還原的部分（事後更正的價格、現在的
產業分類、後來才訂定的規則等）會印成 `WARNING`。`--false-label wait|enter` 是對照組：故意告訴模型
錯的規則結論。

### 6.6 開啟

1. 用約 20 檔不同狀態的股票試跑，看秒數、token、重試率與刪除率。
2. 設好 `LLM_*`（要獨立的裁判模型另設 `JUDGE_LLM_*`）。`LLM_MAX_TOKENS` 預設 1800，回答常被
   截斷時要調高。
3. api 服務設 `PLAYBOOK_DEBATE_ENABLED=true`。關閉時 API 回 503，其他功能不受影響。

改提示詞時把 `PROMPT_VERSION` 加一版，舊結果才會標成 `outdated`、可以重新辯。

### 6.7 擋不住的

數字是對的、但解釋牽強；用沒有數字的話誇大（「大幅」「明顯」）；新聞標題本身不實；
查核沒收錄的禁用說法或寫數字的方式。所以每句附來源，之後應依裁判的同意／有保留／不同意分組
追蹤後續成績，沒有差別就拿掉。
