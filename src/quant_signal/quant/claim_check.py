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
from collections.abc import Collection, Iterable, Mapping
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
            "一步|一口氣|一方|一成不變|一次性|一年內?高點|一點點|一度|一回|一番|一支獨秀",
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
    "十拿九穩|萬無一失|勝券在握|只賺不賠|有賺無賠"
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
# 歷史裡的位置". Only a place inside the window: "近一年漲勢明顯" and "近一年新低" say more than
# the fact does, and "新高" has its own idiom above.
_YEAR_WINDOW = re.compile(
    f"(?:(?<![{_NUMERALS}將附])(?:過去|最近|近)|(?<=[距離於比])|(?<=[回來達]到))"
    "一年(?:以?來|內|間)?的?(?="
    "歷史(?:區間|位置|水準|範圍|[高低][點檔峰谷位]|[裡中內](?!的?勝率)|來看)|"
    "[高低](?:[點檔峰谷位]|水[準位])|(?:偏|較|相對)[高低]|最[高低](?:點|位置|水準)|"
    "區間|水[準位]|範圍|位置|分位|來看)"
)
# Whose window it is. A sentence that names one of them has to quote that one's fact.
_YEAR_FACTS = {
    "value.pe_percentile": "本益比|評價|估值",
    "trend.high_52w_gap_pct": "股價|收盤|走勢",
    "market.drawdown_pct": "大盤|加權|指數",
    "revenue.vs_12m_high": "營收",
}
_YEAR_SUBJECT = re.compile(
    "|".join(f"(?P<s{n}>{words})" for n, words in enumerate(_YEAR_FACTS.values()))
    # Things no fact follows over a year.
    + "|外資|投信|自營|法人|大戶|主力|持股|籌碼|融資|融券|毛利|獲利|盈餘|殖利率|淨值|"
    "成交|存貨|股利|配息|(?:報酬|漲幅|跌幅)(?=[仍也已正還都]*(?:處|位於|落|在|來到|創|是|為))"
)
_JOINED = re.compile(f"[^{_CLAUSE_END}]{{0,4}}?(?:與|和|及|跟|同|、|以及|連同)")
# Where something is said to go: the window is no description then.
_WILL = (
    "(?:(?<![機大社委協董工商])會(?![計議員])|將(?!近)|即將|可望|有望|可能|預[計期估測料]|有機會|勢必|"
    "(?<![未不何])必(?![須要])|應該|應可|(?<!不)一定|肯定)"
)
_AHEAD = re.compile(
    f"{_WILL}|[上下]看|看[到至向好]|挑戰|目標|瞄準|劍指|直[指奔]|邁向|蓄勢|等[著到待]|準備|未來|後[續市]|"
    "明年|下[週月次一]|喊|朝|衝"
)
_MOVE_AHEAD = re.compile(
    f"{_WILL}[^{_CLAUSE_END}]{{0,6}}?(?:漲|跌|回到|回升|重返|收復|站上|反彈|突破|創|攻|衝|噴|翻|走[高低])"
)
_SOON = re.compile("時間問題|指日可待|遲早|早晚|不遠|近在眼前|在望|可期|唾手可得")
_NOT_AHEAD = re.compile(
    f"(?:{_NOT_MEAN}|不一定|未必|不見得|不保證)[^{_CLAUSE_END}{_NEGATION}]*$"
)
# Trading or holding: no part of describing a window.
_HANDLING = re.compile(f"{_TRADE}|[買賣](?![超壓盤氣])|抱|持有|撿")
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
    "不見得|不至於|(?<![無莫除])非|未)(?:是|已|已經)?$"
)
_NO_DENIAL = re.compile(f"[{_NEGATION}否豈何誰哪怎]|難道|什麼")

# A judge's nudge against a rule that says 等待 or 避開: what doing nothing may cost.
_MISSED_GAINS = re.compile(
    f"錯過|錯失|踏空|少賺|機會成本|(?:等待|等候|觀望|空手|避開)[^{_CLAUSE_END}]{{0,8}}代價"
)
_DOUBT = re.compile("疑點|疑慮|疑問|有保留")
_RECORD = ("odds.", "odds_ignored.")
# Facts that say the conclusion itself is about to change.
_TIMING = ("market.days_needed", "market.streak", "risk.disposition_sessions_left")

# Simplified characters that would hide a unit, a numeral or a banned word (scan only).
_FOLD = str.maketrans(
    "个块档张点笔亿万両两倆涨跌赚赔赢稳证标价损险应该当议买卖进场单仓码连阳阴红时达无风绝对铁势"
    "会没规则结论续这样统东随过来数项后余倍气现马尽适务值减获务违视须别种边难并级钟周週着内",
    "個塊檔張點筆億萬兩兩倆漲跌賺賠贏穩證標價損險應該當議買賣進場單倉碼連陽陰紅時達無風絕對鐵勢"
    "會沒規則結論續這樣統東隨過來數項後餘倍氣現馬盡適務值減獲務違視須別種邊難並級鐘週週著內",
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


def _looks_ahead(clause: str, pattern: re.Pattern[str]) -> bool:
    """Whether a clause says where something goes and does not deny it ("不代表會回升")."""
    for found in pattern.finditer(clause):
        denial = _NOT_AHEAD.search(clause[: found.start()])
        if denial is None or _TURNED.search(_NEUTRAL.sub("", clause[: denial.start()])):
            return True
    return False


def _names_a_quoted_fact(sentence: str, found: re.Match[str], quoted: Collection[str]) -> bool:
    """Whether the window belongs to a quoted fact: the subject named last before it (with those
    joined to it), or else the first one after it. A sentence that names none is believed."""
    ids = list(_YEAR_FACTS)

    def belongs(subject: re.Match[str]) -> bool:
        return subject.lastgroup is not None and ids[int(subject.lastgroup[1:])] in quoted

    before = list(_YEAR_SUBJECT.finditer(sentence, 0, found.start()))
    if not before:
        after = _YEAR_SUBJECT.search(sentence, found.end())
        return after is None or belongs(after)
    subjects = [before.pop()]
    while before and _JOINED.fullmatch(sentence, before[-1].end(), subjects[-1].start()):
        subjects.append(before.pop())
    return all(belongs(subject) for subject in subjects)


def _without_year_windows(sentence: str, quoted: Collection[str]) -> str:
    """A plain, squeezed sentence without "近一年" where it only repeats the window of a fact the
    sentence quotes. Beside a forecast, a trade or another subject it stays a number."""
    if (
        not any(fact_id in _YEAR_FACTS for fact_id in quoted)
        or _HANDLING.search(sentence)
        or _SOON.search(sentence)
        or any(_looks_ahead(c, _MOVE_AHEAD) for c in re.split(f"[{_CLAUSE_END}]", sentence))
    ):
        return sentence

    def taken_out(found: re.Match[str]) -> str:
        clause = _clause_before(sentence, found.start()) + _clause_after(sentence, found.start())
        describes = _names_a_quoted_fact(sentence, found, quoted) and not _looks_ahead(
            clause, _AHEAD
        )
        return _FIXED if describes else found.group()

    return _YEAR_WINDOW.sub(taken_out, sentence)


def sweeping(sentence: str) -> bool:
    """Whether a sentence compares "all the numbers" at once and does not deny it."""
    text = _squeeze(_plain(sentence))
    for found in _SWEEPING.finditer(text):
        clause = _clause_before(text, found.start())
        denial = _NOT_ALL.search(clause)
        asks = re.search("[嗎?]", re.split("[,。;!]", text[found.end() :])[0])
        if denial is None or asks or _NO_DENIAL.search(clause[: denial.start()]):
            return True
    return False


def misses_gains(sentence: str) -> bool:
    """Whether a sentence says that waiting may cost gains."""
    return _MISSED_GAINS.search(_squeeze(_plain(sentence))) is not None


def rests_on_the_record(sentence: str) -> bool:
    """Whether a sentence calls the list's record alone a doubt. It is the same for every stock
    on the list and on the rule card already."""
    quoted = placeholder_ids(sentence)
    return (
        _DOUBT.search(_squeeze(_plain(sentence))) is not None
        and bool(quoted)
        and all(fact_id.startswith(_RECORD) for fact_id in quoted)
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

    def marker(match: re.Match[str]) -> str:
        fact = facts.get(match.group(1))
        return _PRICE if fact is not None and fact.unit == "元" else _FACT

    def marked(piece: str) -> str:
        piece = _PLACEHOLDER.sub(marker, piece)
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
        (_squeeze(_plain(marked(piece))), placeholder_ids(piece))
        for piece in _SENTENCE.findall(text)
    ]
    counted = rest
    if "".join(sentence for sentence, _ in sentences) == rest:
        counted = "".join(_without_year_windows(*sentence) for sentence in sentences)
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
    # Left out without a retry: sweeping sentences of rulings, nudges against waiting.
    swept: list[str] = field(default_factory=list)
    record_only: bool = False  # the doubt about waiting is the list's record, not this stock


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


def check_judge(
    output: JudgeOutput,
    facts: Facts,
    *,
    bull: Collection[str],
    bear: Collection[str],
    waiting: bool = False,
) -> CheckedJudge:
    """``bull`` and ``bear``: the ids of the claims the judge was shown. ``waiting``: the rule says
    等待 or 避開, where the summary may not hold the list's record against it."""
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
    if waiting:
        nudges = [s for s in _SENTENCE.findall(told) if misses_gains(s) or rests_on_the_record(s)]
        result.swept += nudges
        result.record_only = bool(nudges) and not any(
            fact_id in _TIMING for fact_id in placeholder_ids(told)
        )
        told = "".join(s for s in _SENTENCE.findall(told) if s not in nudges)
    summary = _sentences(told, facts, ids, "summary", result.reasons)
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
