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

## 5. 設定

| 環境變數 | 預設 | 說明 |
|---|---|---|
| `PLAYBOOK_ENABLED` | `true` | 關掉後 API 回 503、不記帳、不算統計。api、mcp、worker（算統計）、quotes（每日流程）都要一致 |
| `PLAYBOOK_DEBATE_ENABLED` | `false` | 正反辯論，第二階段 |
| `PLAYBOOK_MAX_HOLDINGS` | `50` | 每位使用者最多標記幾檔持股。compose 沒有傳這個變數，要改得先加到 api 的 environment |
| `ADVICE_REVIEW_ENABLED` | `true` | 只管 AI 成績單；關掉不影響進出場紀錄 |
