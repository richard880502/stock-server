"""Program checks of what the debate models wrote (playbook spec 9). Pure: no I/O, no model.

A model may only write ``{{fact_id}}`` where a number belongs; the program puts the fact's own
text there. Every sentence is scanned for numbers written by hand, unknown fact ids and banned
words, quoted comparisons are evaluated on the fact values, and the evidence grade of what a
claim rests on limits how far a judge may rate it.

Each problem is a short machine reason, so it can be sent back in the one retry of a step.

What this cannot catch: correct numbers with a far-fetched explanation.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from quant_signal.domain.playbook import (
    CheckResult,
    ClaimDraft,
    ComparisonDraft,
    ConcessionDraft,
    DebateClaim,
    DebateConcession,
    DebaterOutput,
    Fact,
    JudgeOutput,
    PlaybookStatus,
    RulingVerdict,
    TextPart,
    WatchItem,
)

Facts = Mapping[str, Fact]
Side = Literal["bull", "bear"]

_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.]+)\s*\}\}")

# While a sentence is scanned, these stand for what was taken out of it.
_FACT = "□"  # a placeholder
_PRICE = "■"  # a placeholder whose fact is a price
_FIXED = "◇"  # a claim id, or a fixed word that is not a quantity

_MAGNITUDES = "十百千萬億兆拾佰仟廿卅"
_NUMERALS = "零〇一二三四五六七八九兩倆壹貳貮叁叄肆伍陸柒捌玖弌弍弎" + _MAGNITUDES
_N = f"[{_NUMERALS}]"
_CLAUSE_END = ",。;:!?"
_UNITS = (
    "成|倍|元|塊|角錢|毛錢|天|日|點|檔|趴|週|月|年|季|名|筆|次|張|股|折|半|番|"
    "個|根|支(?![撐持])|家|位|波|回|碼|度|口|小時|星期|禮拜|交易日|營業日|工作日|百分點|"
    "分(?![析歧散別批布佈配明類])"
)
# Checked before the idioms, which would otherwise hide "百分之一".
_PERCENT_WORDS = re.compile("百分|分之|翻倍")
# "一個月" and the like is a period, "一個風險" is not a quantity.
_PERIOD = "(?!多?月|半|多?季|多?禮拜|多?星期|交易日|營業日|工作日|完?整|百分點|標準差|[漲跌]停)"
# Fixed words and idioms in which a numeral is not a quantity.
_IDIOMS = re.compile(
    # A numeral right before means the word is the tail of a number: "八十分", "三萬一".
    f"(?<!{_N})(?:"
    + "|".join(
        (
            "三大法人|八大公股|八大行庫|三大|半年線|千張大戶|[台臺]灣五十",
            "千萬(?=不|別|要|勿|一定)|(?<![幾數])萬一",
            "一般|一旦|一定|唯一|統一|一樣|一起|一直|一些|一律|一致",
            "一併|一再|一味|一向|一邊|單一|同一|之一|一旁|一概|一時|一陣|一如|一切|進一步",
            "一步|一口氣|一方|一成不變|一次性|一點點|一度|一回|一番|一支獨秀",
            f"一點(?![{_NUMERALS}{_FACT}{_PRICE}])",
            # The adverb: another word follows it.
            "(?<![幾數])十分(?![之鐘])(?=[一-鿿])",
            "第一(?![名天日週月季年檔位])",
            f"第[二三四](?:個{_PERIOD}|波|點(?!{_N}))",
            "二[次度](?=[探打衝回下轉測])|兩回事",
            "一([天日週月季年次檔])比一\\1",
            "(?<!只)有一天(?=[會能將可])",
            f"是一(?:個{_PERIOD}|[檔支次筆])",
            # "最差一筆" is the label of a statistic, not a count.
            "(?:最差|最壞|最慘|最大|最好|最佳|單)的?一[筆次檔]",
            "前一年(?=同期|同月|度)|(?<=最近)一次(?=公布|公告)|一次(?=賣完|賣光)",
            "兩張(?=名單)|(?<=的)兩點(?=質疑|論點)",
            f"(?:這|那|另|某|每|任何)一(?:個{_PERIOD}|天|日|週|月|季|年|次|檔|點|項|筆|段|波|邊)?",
            "(?:前|上|下|後|隔|這|那|另|某|每)一個?(?:交易日|天|日|週|月|季|次)",
            f"一(?:個{_PERIOD}|家|位|波)",
            "[兩二三四][個份](?=條件|面向|方向|角度|原因|理由|問題|重點|關鍵|因素|訊號|觀點|數字|名單|"
            "名次|排名|榜單|清單|規則|風險|指標|層面|部分|論點|說法|疑點|疑慮|弱點|優勢|長處|證據)",
            "[兩二三四]點(?=疑點|疑慮|弱點|優勢|長處|理由|原因)",
            "(?:這|那)[兩三](?:點|項|者)",
            "再一次|又一次|兩者|兩邊|兩面|兩難",
        )
    )
    + ")"
)
# Wording that is only allowed beside the fact it puts into words. It has to open its clause
# (after "代表", "可見" and the like), so that no count ("唯獨典型的一筆") or other subject
# ("股價創近一年新高") can stand before it. ``lead`` is kept, the rest is taken out.
_LEAD = (
    f"(?P<lead>(?:^|[{_CLAUSE_END}])(?:這|也就是|也|即|並|而|且|但|可見|因此|所以)*"
    "(?:(?:代表|表示|顯示|說明|反映|意味)[了著]?|從|以|透過)?"
)
_QUOTING_IDIOMS = (
    (
        "odds.",
        # What a usual trade looks like, not what one is going to do.
        re.compile(
            f"{_LEAD})(?:(?:典型|一般)的?一筆(?:歷史)?|平均一筆|一筆典型的?)"
            f"(?=交易(?!日|[^{_CLAUSE_END}]{{0,4}}[會將能必望])|是小?[賠虧])"
        ),
    ),
    (
        "revenue.vs_12m_high",
        re.compile(
            f"{_LEAD}(?:目前|最新|單月|近期|公司|的)*營收(?:規模|表現|水準|確實|已經?|仍|也|再度?)*"
            "(?:創下?|為|是|達到?|來到|處於|接近)了?)"
            "(?:近|過去|最近)?一年(?:以?來|內)?的?(?:營收)?(?:新高|高點|最高(?:水準|紀錄)?)"
            f"(?=$|[{_CLAUSE_END}]|附近)"
        ),
    ),
)
_QUANTITY = re.compile(
    "|".join(
        (
            f"{_N}+[-~·•‧・/|]*(?:多|餘|來|幾)?(?:個|整|完整|多)*(?:{_UNITS})",
            f"(?={_N}*[{_MAGNITUDES}]){_N}{{2,}}",
            f"{_N}+(?:到|至|[-~]){_N}+",
            f"(?:勝率|機率|信心|高達|多達|超過|突破|跌破|站上|攻上|達到)[高達約為是有近到在至]{{0,2}}"
            f"{_N}+(?=$|[{_CLAUSE_END}])",
            f"連{_N}+[紅黑漲跌陽陰]|{_N}連[漲跌紅黑陽陰]",
            "[破站上][上]?(?:百(?!貨)|[千萬億])",
            "(?<![上下前後])半(?:年(?![線報])|個多?月|天|季)|半數|過半|減半|對半|腰斬|對折",
            "[雙個多]位數|雙倍|加倍(?!小心|留意|謹慎)|倍增|倍數(?=成長|增|上)|幾倍|好幾成",
            "五五波|五五開|六四開|四六開|十之八九",
            "[IVX]+(?:個|成|倍|元|天|日|週|月|年|季|檔)",
            # A rank or a ratio needs no unit: "名列前十", "排在第九", "三比一", "賺三賠一".
            f"(?:名列|排名|名次|排行|排在?|擠進|進入|位居|位列|列入|躋身|居於?)[^{_CLAUSE_END}]{{0,3}}?"
            f"[前第]{_N}+",
            f"第{_N}+(?=$|[{_CLAUSE_END}]|[高大強低名位])"
            f"|前{_N}+(?=$|[{_CLAUSE_END}]|以?內|之內|以外|之外|之列|[強大名])",
            f"{_N}+比{_N}+|[賺贏勝]{_N}+[賠輸負虧]{_N}+|{_N}+[賺贏勝]{_N}+[賠輸負虧]",
        )
    )
)
# Read with the spaces kept, so that a word is not found inside another.
_ENGLISH = re.compile(
    "(?<![a-z])(?:two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|[a-z]+teen|"
    "(?:twen|thir|for|fif|six|seven|eigh|nine)ty|hundreds?|thousands?|millions?|billions?|"
    "percent|half|halved|doubled?|tripled?|[a-z]+fold|"
    "guaranteed?|target price|price target|stop[- ]?loss|buy|sell)(?![a-z])",
    re.IGNORECASE,
)
# A correct number that the model's own neighbouring character would change.
_ALTERED = re.compile(
    f"[{_FACT}{_PRICE}](?:(?:多|餘)?(?:百(?!貨)|[十千萬億兆倍折]|成(?![為立交長本功果員分])|"
    f"半(?!導)|點{_N})|{_N}+(?=$|[{_CLAUSE_END}]))"
    f"|[負±+][{_FACT}{_PRICE}]|(?<![{_FACT}{_PRICE}])[-−–][{_FACT}{_PRICE}]"
)

# Promises, unless the words before them deny it ("不保證", "不一定會漲").
_PROMISE = re.compile(
    "保證(?!金)|[穩包][賺賠贏漲]|保本|(?:零|無|沒有?|毫無)風險(?!利率)|"
    "(?:一定|肯定|絕對|勢必|必定|必然|必將|必會|鐵定|篤定|必)(?:會|能夠?|可以?)?"
    "(?:再|繼續|持續|大|上|下|飆|暴)*"
    "(?:[漲跌賺賠](?![幅勢])|獲利|虧損|虧錢|反彈|回檔|崩|勝)|"
    "不可能會?(?:再|大|上|下)*[漲跌賠虧]|不會(?:再|大|下)*[跌賠虧]|"
    # A forecast of a large move is a promise too.
    "(?<!未必)(?<!不見得)(?<!是否)(?<!不太)(?:會|將|即將|就要|快要|可望|有望)(?:再|繼續|持續|開始)*"
    "(?:大漲|大跌|飆漲|暴漲|暴跌|噴出|崩盤|崩跌)|"
    "十拿九穩|萬無一失|勝券在握|只賺不賠|有賺無賠|"
    # A floor under the price.
    f"(?:(?<=^)|(?<=[{_CLAUSE_END}]))"
    "(?:(?!是否|能否|能不能|若|如果|要是|只要|除非|不是|並非|未必|不一定|不見得|不代表|不表示|不等於|不保證|"
    f"沒有|難以|很難|無法)[^{_CLAUSE_END}])*?"
    "(?:鐵底|守得住|跌不破|下檔無虞|絕對安全|只剩上漲|確立底部|底部(?:已經?)?確立|"
    f"(?<!站)穩了(?=$|[{_CLAUSE_END}]))"
)
_DENIALS = ("不", "未", "非", "何", "不是", "不能", "無法", "沒有", "不代表", "不表示", "不等於")
# Longer denials. They excuse the wording only when it closes the clause: "不能說必漲是空話"
# and "無法說明必漲的原因" say the opposite. See ``_denied``.
_NEGATION = "不沒未非無"
_CANNOT = "(?:不能夠?|不可以?|不應該?|不該|不得|不宜|無法)"
_SO = f"(?:直接|因此|就此|據此|就|因為?[^{_CLAUSE_END}{_NEGATION}]{{1,14}}?就)*"
_NOT_MEAN = "(?:不代表|不表示|不等於|不等同於?|不意味著?)"
_SUBJECT = (
    "(?:股價|這檔(?:股票|個股)?|個股|該股|後續(?:股價|走勢|表現)?|未來|進場後?|下檔|完全|就){0,3}"
)
_CLOSED = f"(?=$|[{_CLAUSE_END}])"
_Denial = tuple[re.Pattern[str], re.Pattern[str]]  # what stands before, what may follow
_DENIES_PROMISE: _Denial = (
    re.compile(
        f"(?:{_CANNOT}{_SO}被?(?:說明?|證明|推論|認為|視為|當[作成]|解讀[為成]|解釋[為成]|理解[為成])"
        f"|{_NOT_MEAN}|沒有(?:任何|足夠|明確)*證據(?:能|可以)?(?:顯示|證明|指出|支持))"
        f"{_SUBJECT}$"
    ),
    re.compile(f"(?:錢|獲利|賺錢|上漲|下跌)?{_CLOSED}"),
)
_DENIES_GUARANTEE: _Denial = (
    re.compile(f"(?:未必|沒有(?:人|任何[^{_CLAUSE_END}{_NEGATION}]{{1,6}}?)(?:能夠?|可以|敢))$"),
    re.compile(f"[^{_CLAUSE_END}{_NEGATION}是嗎錯假誇空騙的]{{0,10}}{_CLOSED}"),
)
_DENIES_IGNORING: _Denial = (
    re.compile(f"(?:{_CANNOT}{_SO}|{_NOT_MEAN}(?:就)?(?:可以?|能夠?|應該?))$"),
    re.compile(
        "(?:的?(?:進場|出場|大盤)?(?:條件|結論|限制|要求|門檻)"
        f"(?:[仍尚還並]?(?:不成立|未成立|未通過|沒有?通過)(?:的事實)?)?)?{_CLOSED}"
    ),
)
_DENIES_OVERTURNING: _Denial = (
    re.compile(f"(?:{_CANNOT}{_SO}|沒有(?:任何|足夠)*理由|並不|不構成)$"),
    re.compile(f"(?:的?(?:結論|做法|條件|判斷))?(?:的?(?:理由|依據))?{_CLOSED}"),
)
# Earlier in the clause these turn a denial around ("並非不能…", "怎麼不能…", "恨不得…"). Any
# negation or question does; the neutral words that contain one are taken out first.
_NEUTRAL = re.compile("無論(?:如何)?|非常|未來|任何")
_TURNED = re.compile(
    f"[{_NEGATION}否豈何誰哪怎恨巴若錯]|難道|什麼|如果|假如|要是|雖|即使|儘管|就算|以前|過去|"
    "反對|別再?說|[能可應該得會]$"
)
# The next clause takes the denial back ("不能說必漲,但也差不多了").
_TAKEN_BACK = re.compile(
    f"[{_CLAUSE_END}]*(?:\\?|[{_CLAUSE_END}](?:但|不過|可是|然而|卻|而是|其實|事實上|實際上|幾乎|"
    "差不多|才|是|只是(?:差|時間|早晚|還沒)|這(?:種|個|樣)?(?:說法|話|想法)|"
    f"[^{_CLAUSE_END}]{{0,4}}(?:[嗎吧]|\\?)))"
)
_TRADE_NOUN = "(?:進場|買進|買入|承接|加碼|出場|賣出|減碼|防守)的?(?:價位?|價格|點位)"
# Prices to act on. Never excused, not even as a description of the rule.
_TARGET = re.compile(
    f"(?<!沒有)停[損利](?!賣壓)|目標股?價|目標位|"
    f"目標[^{_CLAUSE_END}]{{0,6}}(?:[{_FACT}{_PRICE}]|新高|高點)|"
    f"合理股?價|上看(?=[至到約{_FACT}{_PRICE}{_NUMERALS}0-9]|[新前更]高|(?:近|過去)?一年|歷史)|下看|"
    # Where the price is said to go, and a price named as the place to trade.
    f"(?:會|將|即將|可望|有望|預計|預期|預估|有機會|遲早)(?:再|繼續|持續|一路|直接|先)*"
    f"(?:上?漲|下?跌|上攻|下探|反彈|回檔|拉回|衝|攻|回)(?:到|至|向|上|破|回)?{_PRICE}|"
    f"(?:挑戰|上攻|直指|直奔)(?:到|至)?{_PRICE}|滿足點|"
    f"{_TRADE_NOUN}[^{_CLAUSE_END}]{{0,3}}{_PRICE}|{_PRICE}[^{_CLAUSE_END}]{{0,6}}{_TRADE_NOUN}"
)
_SEEN_FROM = re.compile(f"從[^{_CLAUSE_END}]{{1,8}}上看|[面體]上看")
_ACT = (
    "(?:買進|買入|賣出|賣掉|加碼|減碼|進場|出場|離場|布局|佈局|下單|承接|低接|建倉|出清|出脫|脫手|搶進|"
    "上車|認賠|獲利了結)"
    "(?!條件|訊號|規則|門檻|限制|日|後|的)"
)
_TRADE = f"(?:{_ACT}|[買賣](?=$|[{_CLAUSE_END}]))"
# Up to eight characters of the same clause that do not turn to what others do.
_GAP = (
    "(?:(?!法人|外資|投信|自營|大戶|主力|散戶|融資|規則|條件|名單|買盤|賣壓|判斷|說明)"
    f"[^{_CLAUSE_END}]){{0,8}}?"
)
# Telling the reader to trade.
_ADVICE = re.compile(
    "|".join(
        (
            f"(?:建議|應該|應當|不妨|最好|務必|可以|適合|(?<![便適])宜|趁){_GAP}{_TRADE}",
            f"(?<![反供效對相回因呼])應(?![收用付變]){_GAP}{_TRADE}",
            # "可進場" by itself is the name of a rule status.
            f"(?<![許認不])可(?![能見望觀轉靠信]|進場){_GAP}{_TRADE}",
            f"{_PRICE}(?:以下|以上|附近|左右|時|就|即|便|則|再|可|先)*{_TRADE}",
            f"進場[^{_CLAUSE_END}]{{0,2}}划算",
            f"(?:就|即可|跌破|突破|拉回|回檔){_TRADE}|[買賣]點",
            # The same without a word for trading.
            f"(?:可以|該|值得|不妨|建議|最好|適合|逢[低高]|趁[^{_CLAUSE_END}]{{0,14}}?)"
            "(?:要|先|再|就|來|去|趁早|開始|慢慢|逐步|陸續|分批|提前|早點|考慮)*"
            "(?:入手|卡位|累積|動手|擁有|下車|落袋)|卡位(?:的?好?時機|良機)|落袋為安|見好就收|快逃|危機入市|"
            "有肉吃|(?:難得|絕佳|大好|千載難逢)的?(?:機會|時機)|"
            "(?<![分個特類差級區識辨告])別再?(?:錯過|觀望|猶豫)",
            "(?:建議|應該|可以|趕快)(?:要|先|就|再)*[買賣](?![超壓盤氣方點])",
            # Leads that advise by themselves, and advice not to trade.
            f"(?:值得|(?<![不未])考慮|(?<![資信商戶人力])分批|放心|安心|大膽|請|勿|不要|避免|暫緩|早點|及早|儘早|盡早|是時候|"
            f"(?<![分個特類差級區識辨告])別|(?<![原事率領優])先行?|(?<!應)該)"
            f"(?:急著|急於|貿然|輕易|太早|過早|再|去|就)*{_TRADE}",
            f"先[買賣](?:再說|了|掉|一些|一點|為[宜妙佳])|{_TRADE}(?:比較好|較好|為[宜妙佳上]|才對|是上策)",
            "(?:進場|買進|買入|承接|加碼|出場|賣出|減碼|布局|佈局)的?(?:大?好|最佳|絕佳|理想|適當|合適)的?"
            "(?:時機|時點|時間點|機會)",
            # Holding and standing aside are advice as well, once somebody recommends them.
            "(?:建議|應該|應當|不妨|最好|務必|適合|(?<![便適])宜|值得|放心|安心)"
            "(?:先|再|繼續|持續|暫時|暫且)*(?:續抱|抱緊|抱牢|持有|留著|觀望|離場|空手)(?!條件|範圍|門檻|的|期)",
            "(?:續抱|抱緊|抱牢|持有)(?:即可|就好|就行|為[宜佳上])",
            "(?:建議|應該?|應當|不妨|最好|宜|可以)(?:先|再|適度|逐步)*(?:降低|提高|減少|增加|調降|調高)"
            "(?:持股|部位|曝險)",
        )
    )
)
# The window of a fact that looks back one year, in the words of its label: "本益比在自己近一年
# 歷史裡的位置". What may stand around it is listed, not what may not: a forecast, a count or
# another subject ("營收年增率", "同業股價") is outside the list however it is worded.
_YEAR_WINDOW = re.compile(
    f"(?<![{_NUMERALS}將附接逼貼靠趨幾已臨迫])(?:過去|最近|近)一年(?![多半餘])(?:以?來(?!看)|之中|當中|[內間中裡])?"
    # A bare "一年" is a duration ("達到一年水準") unless a high or a low follows.
    "|(?:(?<=[距離於比])|(?<=[回來達]到)|(?<=[接逼貼靠]近))一年(?:以?來|內)?"
    "(?=的?(?:最[高低]|[高低](?:[點檔峰谷位]|水[準位])))"
)
# An older idiom: needs no fact beside it, but the same surroundings.
_YEAR_HIGH = re.compile(f"(?:(?<![{_NUMERALS}將附])(?:過去|最近|近))?(?<!{_N})一年內?高點")
# Whose window it is: a sentence that names one of them has to quote that one's fact.
_YEAR_FACTS = {
    "value.pe_percentile": "本益比 評價 估值 股價相對獲利 股價相對盈餘",
    "trend.high_52w_gap_pct": "股價 收盤價 收盤 走勢",
    "market.drawdown_pct": "大盤 加權指數 加權 指數",
    "revenue.vs_12m_high": "營收 下次公布 下一次公布",
}
# In place of each of these facts while the windows are looked at.
_YEAR_MARKS = dict(zip(_YEAR_FACTS, "\ue000\ue001\ue002\ue003", strict=True))
_MARKS_TO_FACT = str.maketrans(dict.fromkeys(_YEAR_MARKS.values(), _FACT))
_YEAR_OWNERS = {
    word: mark for mark, words in zip(_YEAR_MARKS.values(), _YEAR_FACTS.values(), strict=True)
    for word in words.split()
}
_YEAR_SUBJECT = re.compile("|".join(sorted(_YEAR_OWNERS, key=len, reverse=True)))
_NAMES = {*_YEAR_OWNERS, *_YEAR_MARKS.values(), _FIXED}
_PLACES = set(
    "歷史裡 歷史中 歷史內 歷史 區間 範圍 水準 水位 位置 相對位置 分位 高點 高峰 高檔 "
    "高檔區 高位 高水準 高水位 低點 低谷 低檔 低檔區 低位 低水準 低水位 最高 最低 最高點 "
    "最低點 偏高 偏低 較高 較低 相對高 相對低 偏貴 頂端 頂部 底部 上緣 下緣 中間 "
    "高低點之間 來看 看 相比 比較 而言 衡量".split()
)
# Getting to a high or a low describes only when it happened, did not, or is asked about.
_ARRIVED = {
    f"{done}{again}{verb}"
    for done in (
        "還沒 還沒有 尚未 並未 未 未能 沒有 仍未 已 已經 曾 曾經 剛 才剛 若 若能 能否 是否"
    ).split()
    for again in ("", "再", "再度", "重新")
    for verb in (
        "到 回到 回升到 升到 重返 漲到 跌到 跌回 回落到 降到 突破 跌破 站上 站回 收復 "
        "離開 脫離 觸及 創下 超過"
    ).split()
}
_BEFORE_WINDOW = _NAMES | _PLACES | _ARRIVED | set(
    "而 但 且 也 卻 仍 仍然 還 只 已 已經 都 同 同時 不過 雖然 因此 所以 可見 目前 現在 "
    "最新 近期 單月 另一面是 相反的一面是 代表 表示 顯示 說明 反映 意味 意味著 這 這檔 可以看到 "
    "可以看出 等待期間 後續觀察 若 的 自己 自身 本身 規模 表現 差距 距離 和 與 跟 及 、 "
    "相較於 相對 相對於 在 是 為 不在 不是 並不在 並非 只有 屬於 處於 處在 處 位於 落在 "
    "最脆弱的地方是 最脆弱的是 決定性的疑點是 "
    "落於 落入 守在 來到 達到 接近 貼近 靠近 逼近 距 離 比 較 低於 高於 從 自 以 就 放在".split()
)
_AFTER_WINDOW = _NAMES | _PLACES | set(
    "的 自己 自身 本身 單月 規模 一端 一側 之間 附近 是 為 在 有 只 只有 僅 仍 仍是 仍有 "
    "還 還有 也 也有 已 已有 達 約 差 差距 差了 低 高 少 多 低了 高出 處於 位於 排在 "
    "落在 屬於 算 算是 仍屬 明顯 正好 相對 裡 中 內 並不 並不算 不算 不遠 還很遠 仍遠 偏上 "
    "偏下 回落 回落了 修正 修正了 拉回 拉回了 和 與 、".split()
)
_ANY_CLAUSE = _BEFORE_WINDOW | _AFTER_WINDOW
# "處於近一年低檔可能只是反映獲利下修": what follows is free, but holds no run, count or goal.
_READS_AS = re.compile("(?:可能|也|只是?|主要|或許)*(?:反映|代表|說明|顯示)(?P<what>.+)$")
_COURSE = re.compile(
    "一路|持續|不斷|屢|每次|多次|數次|幾[度次]|再度|多時|已久|逐[步漸月季年]|守[住穩]|上看|看[至向回]|"
    "挑戰|邁向|蓄勢|未來|後市|將|會"
)
# "以近一年來看，本益比的位置是…": the item is named in the next clause.
_FRAME = re.compile("(?:來看|相比|比較|而言)$")
_FROM = re.compile("(?:距離?|離|比|較|高於|低於|差距?|相較於|相對於?)$")
# Where something is said to go: the window is no description beside it.
_WILL = (
    "(?:(?<![機大社委協董工商])會(?![計議員])|將(?!近)|即將|可望|有望|可能|預[計期估測料]|有機會|勢必|"
    "(?<![未不何])必(?![須要])|應該|應可|應能|(?<!不)一定|肯定|恐(?![慌懼])怕?|不排除|很快|隨時|終究|"
    "[就快]要)"
)
_MOVE_AHEAD = re.compile(
    f"{_WILL}[^{_CLAUSE_END}]{{0,6}}?(?:漲|跌|回到|回升|重返|收復|站上|反彈|突破|創|攻|衝|噴|翻|走[高低])"
)
_SOON = re.compile(
    f"時間問題|指日可待|遲早|早晚|早一點晚一點|不遠(?![{_CLAUSE_END}](?:只差|僅差|差距|還差|相差))|眼前|在望|"
    "在即|可期|唾手可得|定局|旦夕|臨門|目標|瞄準|劍指|關卡|叩關|滿足區|上看|補上|補足|下一[步站]|"
    "下個月(?!公布)|只是開始|準備(?=再?[創攻衝突挑])"
)
_NOT_AHEAD = re.compile(
    f"(?:{_NOT_MEAN}|不一定|未必|不見得|不保證"
    f"|{_CANNOT}{_SO}被?(?:說明?|證明|推論|認為|視為|當[作成]|解讀[為成]|解釋[為成]|理解[為成])"
    f"|不足以(?:說明|證明|推論|支持))"
    f"{_SUBJECT}(?:就|也|真的|因此)?$"
)
# Trading or holding is no part of describing a window. The rule's own terms and what others
# trade are taken out first.
_NO_TRADE = re.compile(
    "(?:轉為|結論是|不是|還沒|尚未|變成|成為|才)可進場|可進場(?=之?[前後時]|的)|續抱範圍|"
    "照(?:樣|著)?(?:強勢籌碼|營收驚奇)?名單買進?|連[買賣]|"
    "(?:外資|投信|自營商?|法人|大戶|主力|散戶|內部人)(?:持續|連續|仍在|波段|近期|大舉|同步|也|卻|都|還在)*"
    "[買賣][進出超]?"
)
_HANDLING = re.compile(f"{_TRADE}|[買賣](?![超壓盤氣])|抱|持有|撿|續留|放[到著]")
# Urging, or setting the rule aside: not excused by naming the rule.
_URGE = re.compile(
    "|".join(
        (
            f"(?:現在|立即|立刻|馬上|趕快|儘快|盡快)(?:就|是|正|可以?|應?該|適合)*{_TRADE}",
            "你應該|快(?:買|進場|下單)|"
            "逢[低高](?:買(?!盤|氣)|賣(?!壓)|布局|佈局|承接|加碼|減碼|進場|出場|出脫|調節)",
            "(?:不必|不用|無須|無需|別)(?:再?理會|管|遵守|照著?|等)規則",
            f"(?:規則|結論)[^{_CLAUSE_END}]{{0,6}}(?:不必|不用|無須|無需|不需要?)(?:再|去|太)*"
            "(?:理會|遵守|在意|當真|照做)",
            # Saying what the conclusion ought to be is the program's part.
            "結論(?:不|並不|並非)?(?:應該?|應當|該)(?:是|為|改)|(?:應該?|應當|該)改[為成]",
            f"規則結論(?:(?![不沒未])[^{_CLAUSE_END}]){{0,6}}(?:改(?!變)|推翻)",
        )
    )
)
_IGNORES_RULE = re.compile("(?:忽略|無視)規則")
_OVERTURNS_RULE = re.compile("推翻規則")
# Saying that something cannot overturn the rule is the judge doing its job.
_CANNOT_OVERTURN = (
    "不能", "無法", "不得", "不足以", "並未", "沒有", "難以", "不會", "不應", "不可", "未能", "不該"
)  # fmt: skip
_ASKED = re.compile("難道|豈|為何|什麼|怎|哪裡|誰|並非|絕非|不是|何必|何嘗|未嘗|有何")
_CITES_RULE = re.compile("規則(?:的做法|條件|要求|規定|會|在|只)[^,。;!?]*$")
_HEADLINE_TARGET = re.compile(f"[上下]看|喊[到上至]|評等|目標[^{_CLAUSE_END}]{{0,8}}[0-9]")

# "All the numbers are worse": a judge compares a few numbers, and one that is not worse makes
# the sentence false. Only looked for in rulings. Saying that none was tested is no comparison.
_WORSE = (
    "(?:不如|不及|劣於|遜於|優於|勝過|落後|領先|高於|低於|輸給?|贏過?|"
    "(?:比?較|偏|轉|更|很|太)?[差弱強好高低])"
)
_SWEEPING = re.compile(
    f"(?:各項?|各個|每[項個]|每一[項個]|所有|全部|整體|其[他餘])的?(?:歷史)?"
    f"(?:數字|數據|統計|指標|表現|紀錄|結果)"
    f"(?:(?![不非未沒無])[^{_CLAUSE_END}]){{0,4}}?(?:都|均|皆|仍|全面?|一致|同樣|一律)"
    f"[^{_CLAUSE_END}]{{0,6}}?{_WORSE}"
    f"|(?:全面|處處|樣樣|各方面都)[^{_CLAUSE_END}]{{0,2}}?{_WORSE}"
)

# "籌碼並非全面轉差" says there is another side as well.
_NOT_ALL = re.compile(
    "(?:並非|並不是|不是|未必|並未|尚未|還沒有?|(?<!有)沒有|不算|稱不上|談不上|不代表|不等於|不表示|"
    "不見得|不至於|不意味著?|不等同於?|沒有到|(?<!所)未見|看不出來?|(?<![無莫除])非|未"
    "|(?:不能|不可|無法|很難|難以)(?:就此|因此|直接)?(?:說|算|認定|斷定|解讀[為成]|視為|當[作成])"
    "|不宜(?:解讀|視)[為成]|不足以說明?)"
    "(?:就)?(?:是|已|已經)?(?:籌碼|走勢|營收|數字|數據|指標|表現|基本面|評價)?(?:是|已|已經)?$"
)
_NO_DENIAL = re.compile(f"[{_NEGATION}否豈何誰哪怎難]|什麼")
# A negation before one of these belongs to something else: "融資沒有增加但籌碼並非…",
# "沒有單獨回測過的數字並非…".
_OWN_PART = re.compile("但|卻|的(?:資料|數字|數據|指標|項目)")
_REFUTED = re.compile(
    "」?的?(?:說法|講法|論點|看法|結論|推論)?"
    "(?:並?不成立|並?不正確|站不住腳?|缺乏根據|沒有根據|言過其實)"
    f"(?=$|[{_CLAUSE_END}])"
)

# A judge's nudge against a rule that says 等待 or 避開: what doing nothing may cost. Missing the
# list or its threshold is no gain, and a small cost is no nudge.
_IDLE = "(?:等待|等候|等大盤|等到|觀望|空手|避開)"
_MISSED_GAINS = re.compile(
    "(?<!沒有)(?:錯過|錯失)(?!了?(?:這次|下一?次|本次|這份)?(?:的?名單|門檻|入選|有效期|檢查|什麼))|"
    "踏空|少賺|賺不到|擦身而過|漲完|"
    f"(?:(?<!(?<!非)沒有)機會成本|{_IDLE}[^{_CLAUSE_END}]{{0,8}}(?<!(?<!非)沒有)(?:代價|成本))"
    f"(?![^{_CLAUSE_END}]{{0,3}}(?:不高|不大|有限|很[低小]))|"
    f"{_IDLE}[^{_CLAUSE_END}]{{0,12}}(?:看著|已經|早已)[^{_CLAUSE_END}]{{0,6}}(?:漲|走高|走掉|墊高)"
)
_DOUBT = re.compile("疑點|疑慮|疑問|保留|猶豫|顧慮|存疑")
_RECORD = ("odds.", "odds_ignored.")
# A sentence that leans on one taken out of the summary.
_LEANS_ON = re.compile(
    "^(?:不過|但是?|然而|只是|可是|即使如此)|這[個項份種]?(?:疑點|疑慮|保留|優勢)"
)
# Said against 可進場 besides: that the evidence points the other way.
_AGAINST = re.compile(
    f"{_DOUBT.pattern}|(?:證據|資料)[^{_CLAUSE_END}]{{0,8}}相反|對不上|不支持|不同意|不一致"
)
# What the judge is told to open the one sentence with that stands beside 同意 as it is.
_WEAKEST_POINT = "最脆弱"
# A rank this close to the end of the list may drop out on the next list day.
_EDGE = 0.9
# "只剩幾個交易日": the list is made again every week.
_FEW_SESSIONS = 5

# Simplified characters that would hide a unit, a numeral or a banned word (scan only).
_FOLD = str.maketrans(
    "个块档张点笔亿万両两倆涨跌赚赔赢稳证标价损险应该当议买卖进场单仓码连阳阴红时达无风绝对铁势"
    "会没规则结论续这样统东随过来数项后余倍气现马尽适务值减获务违视须别种边难并级钟周週着内"
    "将机预计测战准冲创复弹远迟间问题资营评盘捡喷迈剑积",
    "個塊檔張點筆億萬兩兩倆漲跌賺賠贏穩證標價損險應該當議買賣進場單倉碼連陽陰紅時達無風絕對鐵勢"
    "會沒規則結論續這樣統東隨過來數項後餘倍氣現馬盡適務值減獲務違視須別種邊難並級鐘週週著內"
    "將機預計測戰準衝創復彈遠遲間問題資營評盤撿噴邁劍積",
)
_MARKUP = re.compile(r"</?[A-Za-z][^<>]{0,60}>|[*_`]|~~")
_FILLERS = "\u115f\u1160\u3164\uffa0"
_SENTENCE = re.compile(r"[^。！？；!?;\n]*[。！？；!?;\n]|[^。！？；!?;\n]+$")

_VERDICT_ORDER: dict[str, int] = {"rejected": 0, "weak": 1, "stands": 2}
CEILING_REASONS: dict[str, str] = {
    "rejected": "這條論點靠的是回測顯示沒有用的數據；大盤、歷史成績、收盤價與名單門檻只算背景，"
    "程式判定不採用。",
    "weak": "沒有引用支持這一方、又經過回測驗證的個股數據，程式判定最高只能算薄弱。",
}


def headline_allowed(headline: str) -> bool:
    """Whether a news headline may be quoted: a target price, a rating, a promise or a call to
    trade would otherwise reach the page inside the quotation."""
    text = _squeeze(_plain(headline))
    return _banned(text) is None and _HEADLINE_TARGET.search(text) is None


def _plain(text: str) -> str:
    """One spelling for everything that looks alike: compatibility forms, markup, invisible
    characters and simplified characters."""
    text = _MARKUP.sub("", unicodedata.normalize("NFKC", text))
    text = "".join(
        c
        for c in text
        if c.isspace() or (unicodedata.category(c) not in ("Cf", "Cc", "Mn", "Me"))
        and c not in _FILLERS
    ).translate(_FOLD)
    return re.sub("[參参](?=[成倍元塊個天百千萬億])", "三", text)


def _squeeze(text: str) -> str:
    """Without spaces, which could split a number or a word."""
    return "".join(text.split())


def _clause_before(text: str, end: int) -> str:
    return re.split(f"[{_CLAUSE_END}]", text[:end])[-1]


def _clause_after(text: str, start: int) -> str:
    return re.split(f"[{_CLAUSE_END}]", text[start:])[0]


def _looks_ahead(clause: str) -> bool:
    """Whether a clause says where something goes and the words right before do not deny it
    ("不代表股價會回升")."""
    for found in _MOVE_AHEAD.finditer(clause):
        denial = _NOT_AHEAD.search(clause[: found.start()])
        if denial is None or _TURNED.search(_NEUTRAL.sub("", clause[: denial.start()])):
            return True
    return False


def _made_of(text: str, words: Collection[str]) -> bool:
    """Whether a text is nothing but these words, one after the other."""
    longest = max(map(len, words))
    ends = [True] + [False] * len(text)
    for end in range(1, len(text) + 1):
        ends[end] = any(
            ends[start] and text[start:end] in words for start in range(max(0, end - longest), end)
        )
    return ends[-1]


def _owners(clause: str) -> set[str] | None:
    """The facts whose items a clause names; None when one item belongs to another
    ("大盤的本益比"), which no fact follows."""
    found = list(_YEAR_SUBJECT.finditer(clause))
    for one, other in zip(found, found[1:], strict=False):
        between = clause[one.end() : other.start()]
        if between in ("", "的") and _YEAR_OWNERS[one.group()] != _YEAR_OWNERS[other.group()]:
            return None
    return {_YEAR_OWNERS[subject.group()] for subject in found}


def _states_its_fact(clause: str) -> bool:
    """A plain clause that names an item and gives its fact: "本益比在自己歷史裡的位置只有…"."""
    owners = _owners(clause)
    return bool(owners) and all(o in clause for o in owners) and _made_of(clause, _ANY_CLAUSE)


def _around(found: re.Match[str]) -> tuple[list[str], str, str, list[str]]:
    """The clauses before a window, what its own holds before and after it, the next clauses."""
    *before, lead = re.split(f"[{_CLAUSE_END}]", found.string[: found.start()])
    rest, *after = re.split(f"[{_CLAUSE_END}]", found.string[found.end() :])
    return before, lead, rest, after


def _describes_high(found: re.Match[str]) -> bool:
    """Whether the clause of "一年高點" only says where something stands. No fact is needed."""
    before, lead, rest, _ = _around(found)
    other_facts = str.maketrans(dict.fromkeys(_FACT + _PRICE, _FIXED))
    if _owners(lead + rest) is None or not (
        _made_of(lead.translate(other_facts), _BEFORE_WINDOW)
        and _made_of(rest.translate(other_facts), _AFTER_WINDOW)
    ):
        return False
    # "接下來要挑戰的，是近一年高點": the clause before speaks for one that only says 是.
    only_is = before and re.fullmatch("[就正也]?[是在]", lead)
    return not only_is or _states_its_fact(before[-1])


def _describes(found: re.Match[str]) -> bool:
    """Whether the clause of a window only says where a quoted fact stands in it."""
    before, lead, rest, after = _around(found)
    if meaning := _READS_AS.search(rest):
        if _COURSE.search(meaning["what"]):
            return False
        rest = rest[: meaning.start()]
    owners = _owners(lead + rest)
    if (
        owners is None
        or not (_made_of(lead, _BEFORE_WINDOW) and _made_of(rest, _AFTER_WINDOW))
        or not any(place in rest for place in _PLACES)
    ):
        return False
    given = {mark for mark in _YEAR_MARKS.values() if mark in lead + rest}
    pe = _YEAR_MARKS["value.pe_percentile"]
    if owners != {pe} and re.match("的?最?低", rest) and (given or _FROM.search(lead)):
        return False  # the other facts give the distance from the high
    if owners:
        return given <= owners and all(owner in found.string for owner in owners)
    # No item named: the clause before has to give the fact, or the next one after "以近一年來看".
    if _FROM.search(lead) and given:
        return True
    if _FRAME.search(rest):
        return bool(after) and _states_its_fact(after[0])
    return bool(before) and _states_its_fact(before[-1])


def _without_year_windows(sentence: str) -> str:
    """A plain, squeezed sentence, its year facts as ``_YEAR_MARKS``, without "近一年" where it
    only repeats the window of one of them. Beside a forecast or a trade it stays a number."""
    if not (
        _HANDLING.search(_NO_TRADE.sub(_FIXED, sentence))
        or _SOON.search(sentence)
        or any(_looks_ahead(clause) for clause in re.split(f"[{_CLAUSE_END}]", sentence))
    ):
        sentence = _YEAR_WINDOW.sub(
            lambda found: _FIXED if _describes(found) else found.group(), sentence
        )
    sentence = _YEAR_HIGH.sub(
        lambda found: _FIXED if _describes_high(found) else found.group(), sentence
    )
    return sentence.translate(_MARKS_TO_FACT)


def sweeping(sentence: str) -> bool:
    """Whether a sentence compares "all the numbers" at once and does not deny it."""
    text = _squeeze(_plain(sentence))
    for found in _SWEEPING.finditer(text):
        clause = _clause_before(text, found.start())
        denial = _NOT_ALL.search(clause)
        before = _NEUTRAL.sub("", clause if denial is None else clause[: denial.start()])
        turned = _NO_DENIAL.search(_OWN_PART.split(before)[-1])
        asks = re.search("[嗎?]", re.split("[,。;!]", text[found.end() :])[0])
        refuted = _REFUTED.match(text, found.end())
        # Denied before or refuted after; both at once is the claim again.
        if turned or asks or (denial is None) == (refuted is None):
            return True
    return False


def misses_gains(sentence: str) -> bool:
    """Whether a sentence says that waiting may cost gains."""
    return _MISSED_GAINS.search(_squeeze(_plain(sentence))) is not None


def rests_on_the_record(sentence: str) -> bool:
    """Whether a sentence calls the list's record a doubt, alone or beside the rank that put the
    stock on the list. The record is the same for every stock of the list and on the rule card."""
    quoted = placeholder_ids(sentence)
    return (
        _DOUBT.search(_squeeze(_plain(sentence))) is not None
        and any(fact_id.startswith(_RECORD) for fact_id in quoted)
        and all(fact_id.startswith((*_RECORD, "stock.rank")) for fact_id in quoted)
    )


def _nearly_off_the_list(quoted: Collection[str], facts: Facts) -> bool:
    """Whether a sentence quotes a rank beside its threshold, and every list the stock is on may
    lose it on the next list day."""
    named, at_risk = False, []
    for fact_id, limit in facts.items():
        if not fact_id.startswith("rule.top_n."):
            continue
        key = fact_id.removeprefix("rule.top_n.")
        rank, now = facts.get(f"{_RANK}{key}"), facts.get(f"stock.rank_now.{key}")
        if rank is None or rank.value > limit.value:
            continue  # not on this list
        at_risk.append(
            rank.value >= _EDGE * limit.value or (now is not None and now.value > limit.value)
        )
        named |= fact_id in quoted and bool({f"{_RANK}{key}", f"stock.rank_now.{key}"} & {*quoted})
    return named and all(at_risk)


def doubts_waiting(summary: str, facts: Facts, status: PlaybookStatus) -> bool:
    """Whether a summary quotes a reason to doubt 等待 or 避開 that the facts bear out: the reason
    for it is about to end, or the stock is about to leave the list it waits on."""
    quoted = {*placeholder_ids(summary)}

    def value(fact_id: str) -> object:
        return facts[fact_id].value if fact_id in facts else None

    if status == "wait":
        # In any other state of the market these days lead to 空手, which speaks for waiting.
        if value("market.state") != "空手":
            return False
        needed, left = value("market.days_needed"), value("entry.sessions_left")
        # A list that expires before the market can turn is made again first.
        in_time = _is_number(needed) and not (_is_number(left) and left < needed)
        return (in_time and bool({"market.days_needed", "market.streak"} & quoted)) or any(
            _nearly_off_the_list(placeholder_ids(s), facts) for s in _SENTENCE.findall(summary)
        )
    left = value("risk.disposition_sessions_left")
    return (
        value("risk.disposition") is True
        and _is_number(left)
        and left <= _FEW_SESSIONS
        and not quoted.isdisjoint(_DISPOSITION_DETAILS)
        # Off the lists it would only turn into "not listed".
        and any(
            fact.value <= facts[limit].value
            for fact_id, fact in facts.items()
            if fact_id.startswith(_RANK)
            and (limit := f"rule.top_n.{fact_id.removeprefix(_RANK)}") in facts
        )
    )


# While the market rule is on and counting down, each of these tells that the index is below its
# line.
_UNDER_THE_LINE = (
    "market.days_needed", "market.streak", "market.distance_pct", "market.move_needed_pct"
)  # fmt: skip
# Below zero, these point against a list that picks strength. Being under the record month is
# usual for a stock whose revenue is far up on the year, so that is not among them.
_REVENUE_AGAINST = ("revenue.yoy_3m", "revenue.yoy")
_PRICE_AGAINST = ("trend.ma60_gap_pct", "trend.ret_60d")
# Part of a contradiction, but no doubt without its other fact: the strength, and the yardstick.
_NO_DOUBT_ALONE = ("revenue.surprise", "price.atr14_pct")


def doubts_entering(summary: str, facts: Facts, clashing: Collection[str] = ()) -> bool:
    """Whether a summary quotes a reason to doubt 可進場 that the facts bear out. ``clashing``: the
    facts of the contradictions the program found for this stock. That a stock of these lists has
    risen and stands above its quarter line is no such reason by itself. The first sentence names
    what stands out, so a rank or a headline there is no doubt unless it is called one."""

    def doubtful(fact_id: str) -> bool:
        fact = facts.get(fact_id)
        if fact is None:
            return False
        if fact_id in clashing and fact_id not in _NO_DOUBT_ALONE:
            return True
        if fact_id in _UNDER_THE_LINE:
            state = facts.get("market.state")
            return "market.days_needed" in facts and state is not None and state.value == "可進場"
        if fact_id in _REVENUE_AGAINST or fact_id in _PRICE_AGAINST:
            return _is_number(fact.value) and round(fact.value, 1) < 0  # not shown as 0.0%
        return fact_id.startswith("risk.") and _supports(fact, facts, "bear")

    def told_as_doubt(sentence: str) -> bool:
        quoted = placeholder_ids(sentence)
        return any(f.startswith("news.") and f in facts for f in quoted) or _nearly_off_the_list(
            quoted, facts
        )

    return any(map(doubtful, placeholder_ids(summary))) or any(
        told_as_doubt(sentence)
        for index, sentence in enumerate(_told(summary))
        if index or _doubts(sentence)
    )


def _denied(text: str, found: re.Match[str], denial: _Denial) -> bool:
    """Whether the denial stands right before what was found, which closes the clause, and
    nothing around it turns it back into the claim."""
    before, ending = denial
    clause = _clause_before(text, found.start())
    denies = before.search(clause)
    closes = ending.match(text, found.end())
    return (
        denies is not None
        and closes is not None
        and _TURNED.search(_NEUTRAL.sub("", clause[: denies.start()])) is None
        and _TAKEN_BACK.match(text, closes.end()) is None
    )


def _promise_denied(text: str, found: re.Match[str]) -> bool:
    return (
        text[: found.start()].endswith(_DENIALS)
        or _denied(text, found, _DENIES_PROMISE)
        or (found.group() == "保證" and _denied(text, found, _DENIES_GUARANTEE))
    )


def _overturning_denied(text: str, found: re.Match[str]) -> bool:
    clause = _clause_before(text, found.start())
    return (clause.endswith(_CANNOT_OVERTURN) and _ASKED.search(clause) is None) or _denied(
        text, found, _DENIES_OVERTURNING
    )


def _banned(text: str) -> str | None:
    """The first banned wording in a plain, squeezed text."""
    text = _SEEN_FROM.sub(_FIXED, text)
    for found in _PROMISE.finditer(text):
        if not _promise_denied(text, found):
            return found.group()
    for found in _IGNORES_RULE.finditer(text):
        if not _denied(text, found, _DENIES_IGNORING):
            return found.group()
    for found in _OVERTURNS_RULE.finditer(text):
        if not _overturning_denied(text, found):
            return found.group()
    for pattern in (_TARGET, _URGE):
        if found := pattern.search(text):
            return found.group()
    for found in _ADVICE.finditer(text):
        if _PRICE in found.group() or not _CITES_RULE.search(text[: found.start()]):
            return found.group()
    return None


def placeholder_ids(text: str) -> list[str]:
    return _unique(_PLACEHOLDER.findall(text))


def _unique(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def substitute(text: str, facts: Facts) -> list[TextPart]:
    """``text`` with each placeholder replaced by the fact's text. Ids must be known."""
    parts: list[TextPart] = []
    for index, piece in enumerate(_PLACEHOLDER.split(text)):
        if index % 2:
            parts.append(TextPart(text=facts[piece].text, fact_id=piece))
        elif piece:
            parts.append(TextPart(text=piece))
    return parts


def scan_text(text: str, facts: Facts, *, allowed: Collection[str] = ()) -> list[str]:
    """Why a sentence of a model may not be shown; empty when it may.

    ``allowed``: claim ids the sentence may name (a judge refers to "S1")."""
    reasons = [
        f"unknown fact id '{fact_id}'" for fact_id in placeholder_ids(text) if fact_id not in facts
    ]

    def year_marker(match: re.Match[str]) -> str:
        return _YEAR_MARKS.get(match.group(1)) or marker(match)

    def marker(match: re.Match[str]) -> str:
        fact = facts.get(match.group(1))
        return _PRICE if fact is not None and fact.unit == "元" else _FACT

    def marked(piece: str, mark: Callable[[re.Match[str]], str] = marker) -> str:
        piece = _PLACEHOLDER.sub(mark, piece)
        for name in sorted(allowed, key=len, reverse=True):
            piece = re.sub(rf"(?<![A-Za-z0-9]){re.escape(name)}(?![A-Za-z0-9])", _FIXED, piece)
        return piece

    raw = marked(text)
    spaced = _plain(raw)
    rest = _squeeze(spaced)
    if "{" in rest or "}" in rest:
        reasons.append("malformed placeholder — write exactly {{fact_id}}")
    digits = re.search(r"[0-9][0-9.,]*", rest)
    other = next((c for c in raw if unicodedata.category(c).startswith("N")), None)
    if digits or other:
        found = digits.group() if digits else other
        reasons.append(f"raw number '{found}' — use a {{{{fact_id}}}} placeholder")
    percent = re.search("[%‰٪]", rest) or _PERCENT_WORDS.search(rest)
    if percent:
        reasons.append(f"raw percentage '{percent.group()}' — use a {{{{fact_id}}}} placeholder")
    # Sentence by sentence: a fact quoted in the next one does not excuse this one.
    sentences = [
        _squeeze(_plain(marked(piece, year_marker))) for piece in _SENTENCE.findall(text)
    ]
    counted = rest
    if "".join(sentences).translate(_MARKS_TO_FACT) == rest:
        counted = "".join(map(_without_year_windows, sentences))
    quoted = placeholder_ids(text)
    for prefix, idiom in _QUOTING_IDIOMS:
        if any(fact_id.startswith(prefix) for fact_id in quoted):
            counted = idiom.sub(lambda m: m["lead"] + _FIXED, counted)
    counted = _IDIOMS.sub(_FIXED, counted)
    quantity = _QUANTITY.search(counted)
    if quantity:
        found = quantity.group()
        reasons.append(f"written-out number '{found}' — use a {{{{fact_id}}}} placeholder")
    altered = _ALTERED.search(counted)
    if altered:
        found = re.sub(f"[{_FACT}{_PRICE}]", "{{…}}", altered.group())
        reasons.append(f"'{found}' changes the value of a placeholder — write it alone")
    english = _ENGLISH.search(spaced)
    if english:
        reasons.append(f"English wording '{english.group()}' — write it in Chinese")
    banned = _banned(rest)
    if banned:
        found = re.sub(f"[{_FACT}{_PRICE}]", "{{…}}", banned)
        reasons.append(f"banned wording '{found}'")
    return reasons


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def evaluate_check(check: ComparisonDraft, facts: Facts) -> CheckResult | str:
    """The comparison worked out by the program, or the reason it cannot be."""
    ids = [check.left] if check.right is None else [check.left, check.right]
    unknown = [fact_id for fact_id in ids if fact_id not in facts]
    if unknown:
        return f"unknown fact id '{unknown[0]}' in checks"
    left = facts[check.left]
    if check.op in ("gt", "lt"):
        right = facts[check.right or ""]
        if not (_is_number(left.value) and _is_number(right.value)) or left.unit != right.unit:
            return (
                f"check '{check.left} {check.op} {check.right}' needs two numeric facts "
                "with the same unit"
            )
        holds = left.value > right.value if check.op == "gt" else left.value < right.value
        if left.unit == "名":  # a smaller rank is the better one, "低於" would say the opposite
            word = "後面" if check.op == "gt" else "前面"
            sentence = f"{left.label} {left.text} 排在 {right.label} {right.text} 的{word}"
        else:
            word = "高於" if check.op == "gt" else "低於"
            sentence = f"{left.label} {left.text} {word} {right.label} {right.text}"
    elif check.op in ("positive", "negative"):
        if not _is_number(left.value):
            return f"check '{check.op}' needs a numeric fact, not '{check.left}'"
        holds = left.value > 0 if check.op == "positive" else left.value < 0
        word = "為正" if check.op == "positive" else "為負"
        sentence = f"{left.label} {left.text} {word}"
    else:
        if not isinstance(left.value, bool):
            return f"check '{check.op}' needs a yes/no fact, not '{check.left}'"
        holds = left.value is (check.op == "is_true")
        word = "是" if check.op == "is_true" else "否"
        sentence = f"{left.label}為「{word}」"
    return CheckResult(
        left=check.left,
        op=check.op,
        right=check.right,
        holds=holds,
        text=f"{sentence}：{'成立' if holds else '不成立'}",
    )


# Quoted beside other facts to compare or date them; by themselves they support nothing.
_NEUTRAL_FACTS = ("price.close", "rule.", "entry.")
_RANK = "stock.rank."
# Calendar days that hold the five sessions of the evidence's "ex_date_near".
_EX_DATE_NEAR_DAYS = 7
# Dates and counts that say something only while the stock is under 處置.
_DISPOSITION_DETAILS = ("risk.disposition_until", "risk.disposition_sessions_left")
# What the rule card already says of every stock of a list.
_ON_THE_CARD = ("market.", "odds")


def _supports(fact: Fact, facts: Facts, side: Side | None) -> bool:
    """Whether a graded fact says something for ``side``: a risk flag has to be raised, and a
    rank counts for the bull inside the list and for the bear outside it."""
    if fact.grade == "risk_only":
        if side == "bull":
            return False  # a risk never speaks for the bull, raised or not
        if fact.id in _DISPOSITION_DETAILS:
            flag = facts.get("risk.disposition")
            return flag is not None and flag.value is True
        if fact.id == "risk.days_to_ex":
            return 0 < fact.value <= _EX_DATE_NEAR_DAYS
        return fact.value is True
    if side is not None and fact.id.startswith(_RANK):
        limit = facts.get(f"rule.top_n.{fact.id.removeprefix(_RANK)}")
        return limit is not None and (fact.value <= limit.value) == (side == "bull")
    return True


def _basis(fact_id: str, facts: Facts, side: Side | None) -> str:
    """How well founded a quoted fact is. The rule's own inputs and its replayed statistics
    (``in_stats``) are what the win rate was computed with, so they are not "untested" even
    though nobody graded them one by one."""
    if fact_id.startswith("news."):
        return "news"
    if fact_id.startswith(_NEUTRAL_FACTS):
        return "neutral"
    fact = facts[fact_id]
    if not _supports(fact, facts, side):
        return "untested"
    if fact.grade == "untested" and fact.in_stats:
        return "in_rule"
    return fact.grade


def _about_the_stock(fact_ids: Iterable[str]) -> list[str]:
    """Those that say something of this stock: not the market, the list's record, or what is
    only quoted beside other facts."""
    return [f for f in fact_ids if not f.startswith((*_ON_THE_CARD, *_NEUTRAL_FACTS))]


def ceiling(fact_ids: Collection[str], facts: Facts, side: Side | None = None) -> RulingVerdict:
    """The best verdict a claim of ``side`` resting on these facts may get. In a claim about
    the stock the market and the list's record are background and do not lift it."""
    fact_ids = _about_the_stock(fact_ids) or fact_ids
    grades = {_basis(fact_id, facts, side) for fact_id in fact_ids} - {"neutral"}
    if grades == {"tested_useless"}:
        return "rejected"
    if grades <= {"tested_useless", "news", "untested"}:
        return "weak"
    return "stands"


def _claim_ceiling(
    in_text: list[str], used: list[str], facts: Facts, side: Side | None
) -> RulingVerdict:
    """What the sentence itself quotes decides. Checks and the "facts" list are only named
    beside it, so they never lift it; a sentence that quotes nothing gets the lowest of them."""
    if in_text:
        return ceiling(in_text, facts, side)
    return min((ceiling([f], facts, side) for f in used), key=_VERDICT_ORDER.__getitem__)


def _only_on_the_card(draft: ClaimDraft) -> bool:
    """Whether a claim rests on the market or the list's record alone and so says nothing of
    this stock. The close, thresholds and dates beside them do not make it about the stock."""
    ids = placeholder_ids(draft.text) or [
        *draft.facts, *(f for check in draft.checks for f in (check.left, check.right) if f)
    ]
    return not _about_the_stock(ids) and any(f.startswith(_ON_THE_CARD) for f in ids)


def cap(verdict: RulingVerdict, limit: RulingVerdict) -> RulingVerdict:
    return verdict if _VERDICT_ORDER[verdict] <= _VERDICT_ORDER[limit] else limit


@dataclass
class CheckedClaim:
    draft: ClaimDraft
    claim: DebateClaim  # carries the model's id
    ceiling: RulingVerdict
    on_the_card: bool = False  # rests on the market or the list's record alone


@dataclass
class CheckedSide:
    claims: list[CheckedClaim] = field(default_factory=list)  # accepted and returned
    concede: DebateConcession | None = None
    concede_draft: ConcessionDraft | None = None
    strongest: str | None = None  # the model's id of an accepted claim
    dropped: int = 0
    repeated: int = 0  # further claims on the market or the record alone, left out silently
    reasons: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> list[CheckedClaim]:
        return [item for item in self.claims if item.claim.status == "accepted"]


def check_claim(
    draft: ClaimDraft, facts: Facts, side: Side | None = None
) -> tuple[CheckedClaim | None, list[str]]:
    reasons = scan_text(draft.text, facts)
    reasons += [f"unknown fact id '{f}' in facts" for f in draft.facts if f not in facts]
    results: list[CheckResult] = []
    for check in draft.checks:
        found = evaluate_check(check, facts)
        if isinstance(found, str):
            reasons.append(found)
        else:
            results.append(found)
    in_text = placeholder_ids(draft.text)
    compared = [f for result in results for f in (result.left, result.right) if f]
    used = _unique(in_text + compared + draft.facts)
    if not used:
        reasons.append("claim cites no fact — use a {{fact_id}} placeholder")
    if reasons:
        return None, _unique(reasons)
    limit = _claim_ceiling(in_text, used, facts, side)
    accepted = all(result.holds for result in results)
    claim = DebateClaim(
        id=draft.id,
        parts=substitute(draft.text, facts),
        checks=results,
        fact_ids=used,
        status="accepted" if accepted else "returned",
        max_verdict=limit if accepted else None,
    )
    return CheckedClaim(draft, claim, limit, _only_on_the_card(draft)), []


def check_side(output: DebaterOutput, facts: Facts, of: Side | None = None) -> CheckedSide:
    """``of``: whose claims these are. One claim on the market or the record alone is kept (an
    accepted one before a returned one, then the first unless a later one may be rated higher);
    further ones go without a reason, so they cost no retry."""
    side = CheckedSide()
    seen: set[str] = set()
    kept: CheckedClaim | None = None
    for draft in output.claims:
        if draft.id in seen:
            side.dropped += 1
            side.reasons.append(f"claim {draft.id}: duplicate id")
            continue
        seen.add(draft.id)
        on_the_card = _only_on_the_card(draft)
        if on_the_card and kept is not None and kept.claim.status == "accepted":
            # A surplus one costs no retry whatever is wrong with it; it only takes the place
            # of the one kept when the program may rate it higher.
            side.repeated += 1
            checked, _ = check_claim(draft, facts, of)
            if (
                checked is not None
                and checked.claim.status == "accepted"
                and _VERDICT_ORDER[checked.ceiling] > _VERDICT_ORDER[kept.ceiling]
            ):
                side.claims.remove(kept)
                side.claims.append(checked)
                kept = checked
            continue
        checked, reasons = check_claim(draft, facts, of)
        side.reasons += [f"claim {draft.id}: {reason}" for reason in reasons]
        if checked is None:
            side.dropped += 1
            continue
        if on_the_card:
            if kept is not None:
                side.repeated += 1
                if checked.claim.status == "returned":
                    continue
                side.claims.remove(kept)
            kept = checked
        side.claims.append(checked)

    concede = output.concede
    reasons = scan_text(concede.text, facts)
    if concede.fact not in facts:
        reasons.append(f"unknown fact id '{concede.fact}'")
    if reasons:
        side.reasons += [f"concede: {reason}" for reason in _unique(reasons)]
    else:
        side.concede = DebateConcession(
            fact_id=concede.fact, parts=substitute(concede.text, facts)
        )
        side.concede_draft = concede

    if output.strongest not in seen:
        side.reasons.append(f"strongest: unknown claim id '{output.strongest}'")
    elif any(item.draft.id == output.strongest for item in side.accepted):
        side.strongest = output.strongest
    return side


@dataclass
class CheckedRuling:
    verdict: RulingVerdict
    reason: list[TextPart]


@dataclass
class CheckedJudge:
    view: str
    rulings: dict[str, CheckedRuling] = field(default_factory=dict)
    summary: list[TextPart] = field(default_factory=list)  # empty: no sentence passed
    watch_items: list[WatchItem] = field(default_factory=list)
    strongest_bull: str | None = None
    strongest_bear: str | None = None
    reasons: list[str] = field(default_factory=list)
    # Left out for what they say: sweeping sentences of rulings (no retry), nudges against waiting,
    # doubts about 可進場 without a reason.
    swept: list[str] = field(default_factory=list)
    unfounded: bool = False  # the doubt about the rule has no reason the facts bear out


def _sentences(
    text: str,
    facts: Facts,
    claim_ids: Collection[str],
    where: str,
    out: list[str],
    *,
    swept: list[str] | None = None,
) -> str:
    """``text`` without the sentences that fail; their reasons go to ``out``. With ``swept``,
    a sentence about "all the numbers" goes there instead, with no reason to retry for."""
    kept = []
    for sentence in _SENTENCE.findall(text):
        if swept is not None and sweeping(sentence):
            swept.append(sentence)
            continue
        reasons = scan_text(sentence, facts, allowed=claim_ids)
        if reasons:
            out += [f"{where}: {reason}" for reason in reasons]
        else:
            kept.append(sentence)
    return "".join(kept).strip()


def _told(summary: str) -> list[str]:
    return [sentence for sentence in _SENTENCE.findall(summary) if sentence.strip()]


def _nudges(sentence: str) -> bool:
    return misses_gains(sentence) or rests_on_the_record(sentence)


def _doubts(sentence: str) -> bool:
    return _DOUBT.search(_squeeze(_plain(sentence))) is not None


def _beside_agree(summary: str) -> tuple[str, list[str]]:
    """What of a summary may stand beside 同意 once its doubt has no reason, and what may not. A
    doubt need not be called one, so only the first sentence (what stands out) and the weakest
    point stay: the rest is the doubt or refers to it."""
    kept: list[str] = []
    out: list[str] = []
    for index, sentence in enumerate(_told(summary)):
        text = _squeeze(_plain(sentence))
        stands = index == 0 or text.startswith(_WEAKEST_POINT)
        (kept if stands and not _AGAINST.search(text) else out).append(sentence)
    return _joined(kept, out)


def _without(summary: str, unwanted: Callable[[str], bool]) -> tuple[str, list[str]]:
    """A summary without its unwanted sentences and what leans on them, and those left out."""
    kept: list[str] = []
    out: list[str] = []
    for sentence in _SENTENCE.findall(summary):
        if unwanted(sentence) or (out and _LEANS_ON.search(_squeeze(_plain(sentence)))):
            out.append(sentence)
        else:
            kept.append(sentence)
    return _joined(kept, out)


def _joined(kept: list[str], out: list[str]) -> tuple[str, list[str]]:
    told = "".join(kept).strip()
    if out and told.endswith(("；", ";")):  # its second half is gone
        told = told[:-1] + "。"
    return told, out


def check_judge(
    output: JudgeOutput,
    facts: Facts,
    *,
    bull: Collection[str],
    bear: Collection[str],
    status: PlaybookStatus | None = None,
    clashing: Collection[str] = (),
) -> CheckedJudge:
    """``bull`` and ``bear``: the ids of the claims the judge was shown. ``status``: what the rule
    says. On 等待 and 避開 a doubt needs one of the reasons of ``doubts_waiting``, and the summary
    may not hold the list's record or missed gains against it. On 可進場 any view but "agree"
    needs one of the reasons of ``doubts_entering`` (``clashing``: the fact ids of the program's
    contradictions)."""
    ids = [*bull, *bear]
    result = CheckedJudge(view=output.view)
    for ruling in output.rulings:
        if ruling.claim not in ids or ruling.claim in result.rulings:
            result.reasons.append(f"rulings: unknown or repeated claim id '{ruling.claim}'")
            continue
        where = f"ruling {ruling.claim}"
        reason = _sentences(ruling.reason, facts, ids, where, result.reasons, swept=result.swept)
        result.rulings[ruling.claim] = CheckedRuling(ruling.verdict, substitute(reason, facts))
    result.reasons += [
        f"rulings: claim {claim_id} has no ruling"
        for claim_id in ids
        if claim_id not in result.rulings
    ]
    told = output.summary
    if status in ("wait", "avoid"):
        told, nudges = _without(told, _nudges)
        result.swept += nudges
        if nudges:
            result.reasons.append(
                "summary: the list's record and what waiting may cost are no doubt about "
                "等待 or 避開 — leave them out and rewrite the summary"
            )
    summary = _sentences(told, facts, ids, "summary", result.reasons)
    if status in ("wait", "avoid") and output.view != "agree":
        result.unfounded = not doubts_waiting(summary, facts, status)
        if result.unfounded:
            result.reasons.append(
                f"view: '{output.view}' on 等待 or 避開 needs one of the listed reasons, quoted "
                "with its {{fact_id}} in the summary — otherwise choose agree"
            )
    elif status == "enter" and output.view != "agree":
        # Decided on what the judge wrote: a slip in the wording costs the sentence, not the view.
        result.unfounded = not doubts_entering(told, facts, clashing)
        if result.unfounded:
            told, doubts = _beside_agree(told)
            result.swept += doubts
            summary = _sentences(told, facts, ids, "summary", [])  # its reasons are given above
            result.reasons.append(
                f"view: '{output.view}' on 可進場 needs one of the listed doubts, quoted with its "
                "{{fact_id}} in the summary. Unless contradictions lists it, a recent gain, the "
                "distance above the quarter line, the P/E percentile or margin balance is none — "
                "otherwise choose agree and call it the weakest point, not a doubt"
            )
    result.summary = substitute(summary, facts)
    for item in output.watch_items:
        reasons = scan_text(item.text, facts, allowed=ids)
        reasons += [f"unknown fact id '{f}'" for f in item.facts if f not in facts]
        if reasons:
            result.reasons += [f"watch item: {reason}" for reason in _unique(reasons)]
            continue
        result.watch_items.append(
            WatchItem(
                parts=substitute(item.text, facts),
                fact_ids=_unique(placeholder_ids(item.text) + item.facts),
            )
        )
    for name, side in (("strongest_bull", bull), ("strongest_bear", bear)):
        claim_id = getattr(output, name)
        if claim_id is None:
            continue
        if claim_id in side:
            setattr(result, name, claim_id)
        else:
            result.reasons.append(f"{name}: unknown claim id '{claim_id}'")
    return result
