"""Deterministic, evidence-based style council for broad market context.

The named seats and reserve profiles are rule-based interpretations of public
investing styles. They are not real people, do not represent their views, and
do not produce personalized security recommendations.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

VOTE_LABELS = {
    "bullish": "偏积极",
    "neutral": "中性观察",
    "cautious": "偏谨慎",
    "abstain": "弃权",
}

ENGLISH_STYLE_LIBRARY: list[dict[str, str]] = [
    {"name": "Warren Buffett（沃伦·巴菲特）", "style": "企业护城河、稳定现金流与合理价格", "basis": "需多年财报、现金流、竞争优势和估值数据"},
    {"name": "Charlie Munger（查理·芒格）", "style": "优质企业、逆向思考与避免永久性损失", "basis": "需企业质量、资本回报、治理和估值数据"},
    {"name": "Peter Lynch（彼得·林奇）", "style": "理解企业、盈利增长与合理估值", "basis": "需公司业务、盈利增长和估值数据"},
    {"name": "Benjamin Graham（本杰明·格雷厄姆）", "style": "资产负债表、安全边际与价值折价", "basis": "需财务报表、资产价值和估值分位"},
    {"name": "Howard Marks（霍华德·马克斯）", "style": "市场周期、风险偏好与安全边际", "basis": "由市场广度与波动率交叉观察"},
    {"name": "Ray Dalio（瑞·达利欧）", "style": "宏观周期、跨资产关系与风险平衡", "basis": "由利率、美元、人民币及商品信号观察"},
    {"name": "George Soros（乔治·索罗斯）", "style": "反身性、价格趋势与资金反馈", "basis": "由市场广度与成交榜领涨结构观察"},
    {"name": "Stanley Druckenmiller（斯坦利·德鲁肯米勒）", "style": "宏观趋势、流动性与价格确认", "basis": "由港股指数趋势与宏观风险信号观察"},
    {"name": "Cathie Wood（凯茜·伍德）", "style": "颠覆式创新与长期成长", "basis": "需企业研发、收入成长和估值数据"},
    {"name": "John Bogle（约翰·博格）", "style": "低成本指数化与长期纪律", "basis": "本栏目不做指数配置比例与个人风险评估"},
]


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _pct(value: float | None) -> str:
    return "缺失" if value is None else f"{value:+.2f}%"


def _vote(name: str, style: str, stance: str, reason: str, evidence: list[str]) -> dict[str, Any]:
    return {
        "name": name,
        "style": style,
        "stance": stance,
        "label": VOTE_LABELS[stance],
        "reason": reason,
        "evidence": evidence,
    }


def _abstain(name: str, style: str, reason: str) -> dict[str, Any]:
    return _vote(name, style, "abstain", reason, [])


def _breadth_vote(top: dict[str, Any]) -> dict[str, Any]:
    name = "陈小群"
    style = "高辨识度龙头、情绪接力、顺势快进快出"
    summary = top.get("summary") or {}
    if top.get("fallback_used"):
        return _abstain(name, style, "成交榜为历史兜底数据，不用于本轮短线方向票。")
    total = _number(summary.get("count")) or 0
    advancers = _number(summary.get("advancers"))
    decliners = _number(summary.get("decliners"))
    positive_flow = _number(summary.get("main_inflow_positive"))
    high_volume = _number(summary.get("high_volume_ratio"))
    if not total or advancers is None or decliners is None or positive_flow is None:
        return _abstain(name, style, "成交榜缺少涨跌家数或主力流向统计，无法按短线情绪规则投票。")

    breadth = advancers / total
    flow = positive_flow / total
    score = int(breadth >= 0.56) - int(breadth <= 0.42)
    score += int(flow >= 0.55) - int(flow <= 0.40)
    stance = "bullish" if score == 2 else "cautious" if score == -2 else "neutral"
    reason = {
        "bullish": "涨多于跌且资金流入面较广，短线情绪与资金方向相互印证。",
        "cautious": "下跌家数或资金流出面占优，追逐情绪龙头的胜率条件不足。",
        "neutral": "涨跌与资金信号未形成同向共振，暂以观察为主。",
    }[stance]
    return _vote(name, style, stance, reason, [
        f"成交榜样本 {int(total)} 只：上涨 {int(advancers)}、下跌 {int(decliners)}，上涨占比 {breadth:.0%}。",
        f"主力净流入为正 {int(positive_flow)} 只，占样本 {flow:.0%}；量比≥1.5 的有 {int(high_volume or 0)} 只。",
    ])


def _leader_vote(top: dict[str, Any]) -> dict[str, Any]:
    name = "章建平（章盟主）"
    style = "主线热点题材、资金聚焦与趋势做多"
    if top.get("fallback_used"):
        return _abstain(name, style, "成交榜为历史兜底数据，不用于本轮主线强度投票。")
    rows = (top.get("rows") or [])[:5]
    if len(rows) < 3:
        return _abstain(name, style, "成交榜前排样本不足 3 只，无法判断是否出现资金聚焦的主线。")
    active: list[dict[str, Any]] = []
    for row in rows:
        change, ratio, inflow = (_number(row.get(key)) for key in ("change_pct", "volume_ratio", "main_inflow"))
        if change is not None and ratio is not None and inflow is not None:
            active.append({**row, "_change": change, "_ratio": ratio, "_inflow": inflow})
    if len(active) < 3:
        return _abstain(name, style, "榜单前排缺少完整涨幅、量比或资金数据，暂不能判断主线强度。")
    confirmed = [row for row in active if row["_change"] > 0 and row["_ratio"] >= 1.5 and row["_inflow"] > 0]
    weak = [row for row in active if row["_change"] <= 0 or row["_inflow"] <= 0]
    summary = top.get("summary") or {}
    advancers = _number(summary.get("advancers")) or 0
    decliners = _number(summary.get("decliners")) or 0
    if len(confirmed) >= 3:
        stance = "bullish"
        reason = "前排出现多只放量上涨且资金净流入的标的，短线主线有量价配合。"
    elif len(confirmed) <= 1 and len(weak) >= 3 and decliners > advancers:
        stance = "cautious"
        reason = "榜单前排缺少放量上涨与资金流入共振，且市场下跌家数占优。"
    else:
        stance = "neutral"
        reason = "前排强势标的数量不足以确认主线，暂不把个别异动外推为普遍趋势。"
    leaders = "、".join(str(row.get("name") or row.get("code")) for row in confirmed[:3]) or "暂无"
    return _vote(name, style, stance, reason, [
        f"成交榜前 {len(active)} 只中，放量上涨且主力净流入 {len(confirmed)} 只（量比≥1.5）；代表：{leaders}。",
        f"全榜上涨 {int(advancers)} 只、下跌 {int(decliners)} 只。",
    ])


def _macro_components(live: dict[str, Any]) -> tuple[int, list[str], int]:
    indicators = live.get("indicators") or {}
    specs = [("vix", "VIX", "volatility"), ("tnx", "美债10年收益率", "other"),
             ("dxy", "美元指数", "other"), ("cnh", "美元/离岸人民币", "other")]
    risk_score, evidence, available = 0, [], 0
    for key, label, kind in specs:
        item = indicators.get(key) or {}
        if item.get("missing") or item.get("stale"):
            continue
        value, change = _number(item.get("value")), _number(item.get("change_1d_pct"))
        if value is None and change is None:
            continue
        available += 1
        risk = 0
        if kind == "volatility":
            if (value is not None and value >= 25) or (change is not None and change >= 0.5):
                risk = -1
            elif change is not None and change <= -0.5:
                risk = 1
        elif change is not None:
            if change >= 0.3:
                risk = -1
            elif change <= -0.3:
                risk = 1
        risk_score += risk
        value_text = f"{value:.2f}" if value is not None else "--"
        evidence.append(f"{label} {value_text}，日变 {_pct(change)}。")
    return risk_score, evidence, available


def _macro_vote(live: dict[str, Any]) -> dict[str, Any]:
    name, style = "葛卫东", "宏观对冲与产业周期：商品/成长股逆向布局"
    score, evidence, available = _macro_components(live)
    if available < 2:
        return _abstain(name, style, "VIX、美债、美元及离岸人民币中可用数据不足两项，宏观信号不够交叉验证。")
    stance = "bullish" if score >= 2 else "cautious" if score <= -2 else "neutral"
    reason = {
        "bullish": "波动率、利率或美元压力整体缓和，宏观环境对风险资产相对友好。",
        "cautious": "波动率、利率或美元压力偏强，先控制风险敞口，等待更多确认。",
        "neutral": "宏观指标方向不一或变化有限，暂时看不出一致的风险偏好信号。",
    }[stance]
    return _vote(name, style, stance, reason, evidence)


def _marks_vote(payload: dict[str, Any]) -> dict[str, Any]:
    name, style = "Howard Marks（霍华德·马克斯）", "市场周期、风险偏好与安全边际"
    top = payload.get("top_volume") or {}
    summary = top.get("summary") or {}
    total = _number(summary.get("count")) or 0
    adv, dec = _number(summary.get("advancers")), _number(summary.get("decliners"))
    vix = ((payload.get("transmission_live") or {}).get("indicators") or {}).get("vix") or {}
    vix_value, vix_week = _number(vix.get("value")), _number(vix.get("change_5d_pct"))
    if top.get("fallback_used") or vix.get("stale"):
        return _abstain(name, style, "市场广度或 VIX 使用历史兜底数据，本轮不据此判断周期位置。")
    if not total or adv is None or dec is None or (vix_value is None and vix_week is None):
        return _abstain(name, style, "市场广度与波动率数据没有同时覆盖，无法判断周期位置。")
    breadth = (adv - dec) / total
    if breadth >= 0.25 and (vix_week is not None and vix_week <= -3):
        stance, reason = "bullish", "市场广度改善且波动率回落，周期压力有所缓和，但仍需观察持续性。"
    elif breadth <= -0.20 and ((vix_value is not None and vix_value >= 25) or (vix_week is not None and vix_week >= 5)):
        stance, reason = "cautious", "市场广度转弱并伴随波动率抬升，优先关注下行风险和安全边际。"
    else:
        stance, reason = "neutral", "市场广度与波动率尚未共同指向明确周期阶段，保留判断。"
    return _vote(name, style, stance, reason, [
        f"成交榜上涨 {int(adv)}、下跌 {int(dec)}（样本 {int(total)} 只）。",
        f"VIX {f'{vix_value:.2f}' if vix_value is not None else '--'}，5 日变 {_pct(vix_week)}。",
    ])


def _dalio_vote(live: dict[str, Any]) -> dict[str, Any]:
    name, style = "Ray Dalio（瑞·达利欧）", "宏观周期、跨资产关系与风险平衡"
    score, evidence, available = _macro_components(live)
    indicators = (live.get("indicators") or {})
    copper = indicators.get("copper") or {}
    copper_change = _number(copper.get("change_1d_pct"))
    if copper_change is not None and not copper.get("missing") and not copper.get("stale"):
        available += 1
        score += 1 if copper_change >= 0.5 else -1 if copper_change <= -0.5 else 0
        evidence.append(f"COMEX 铜日变 {_pct(copper_change)}，作为增长周期辅助信号。")
    if available < 3:
        return _abstain(name, style, "宏观交叉资产指标不足 3 项，无法判断周期组合。")
    stance = "bullish" if score >= 2 else "cautious" if score <= -2 else "neutral"
    reason = {
        "bullish": "跨资产信号整体偏向风险资产，宏观压力暂未形成一致逆风。",
        "cautious": "利率、美元或波动率压力占优，跨资产组合的防守信号较强。",
        "neutral": "增长与金融条件信号互有强弱，暂不押注单一宏观情景。",
    }[stance]
    return _vote(name, style, stance, reason, evidence)


def _soros_vote(top: dict[str, Any]) -> dict[str, Any]:
    name, style = "George Soros（乔治·索罗斯）", "反身性、价格趋势与资金反馈"
    summary = top.get("summary") or {}
    total = _number(summary.get("count")) or 0
    adv, dec = _number(summary.get("advancers")), _number(summary.get("decliners"))
    rows = (top.get("rows") or [])[:5]
    if top.get("fallback_used"):
        return _abstain(name, style, "成交榜为历史兜底数据，不用于本轮价格趋势投票。")
    if not total or adv is None or dec is None or len(rows) < 3:
        return _abstain(name, style, "市场广度或领涨结构数据不足，无法观察价格与资金反馈。")
    rising = sum((_number(row.get("change_pct")) or 0) > 0 for row in rows)
    breadth = (adv - dec) / total
    if breadth >= 0.25 and rising >= 3:
        stance, reason = "bullish", "上涨广度与榜单前排趋势同向，价格反馈暂时偏正面。"
    elif breadth <= -0.20 and rising <= 1:
        stance, reason = "cautious", "下跌广度占优且前排上涨标的少，负向反馈风险较高。"
    else:
        stance, reason = "neutral", "市场广度与领涨结构未形成稳定的正/负反馈。"
    return _vote(name, style, stance, reason, [
        f"全榜上涨 {int(adv)}、下跌 {int(dec)}（样本 {int(total)} 只）。",
        f"成交榜前 {len(rows)} 只中有 {rising} 只上涨。",
    ])


def _druckenmiller_vote(live: dict[str, Any]) -> dict[str, Any]:
    name, style = "Stanley Druckenmiller（斯坦利·德鲁肯米勒）", "宏观趋势、流动性与价格确认"
    indicators = live.get("indicators") or {}
    index_keys = ("hsi", "hstech")
    index_items = [indicators.get(key) or {} for key in index_keys]
    index_changes = [_number(item.get("change_1d_pct")) for item in index_items]
    macro_score, macro_evidence, available = _macro_components(live)
    if any(item.get("stale") or item.get("missing") for item in index_items) or any(value is None for value in index_changes) or available < 2:
        return _abstain(name, style, "恒指、恒生科技及宏观风险指标未能同时覆盖，趋势缺少交叉确认。")
    average = sum(index_changes) / len(index_changes)
    if average >= 0.5 and macro_score >= 0:
        stance, reason = "bullish", "港股主要指数走强，且宏观风险信号没有明显恶化，趋势暂获确认。"
    elif average <= -0.5 and macro_score <= 0:
        stance, reason = "cautious", "主要指数走弱且宏观支持不足，暂不把反弹当作趋势反转。"
    else:
        stance, reason = "neutral", "指数方向与宏观条件尚未形成一致趋势信号。"
    evidence = [f"恒指日变 {_pct(index_changes[0])}；恒生科技日变 {_pct(index_changes[1])}。", *macro_evidence]
    return _vote(name, style, stance, reason, evidence)


def _library_status(profile: dict[str, str], used: set[str], candidate_results: dict[str, dict[str, Any]]) -> dict[str, str]:
    name = profile["name"]
    candidate = candidate_results.get(name)
    if name in used:
        status = "本轮补位"
        detail = "原席位缺席，且当前市场数据足以支持该风格规则投票。"
    elif candidate and candidate["stance"] == "abstain":
        status = "数据不足"
        detail = candidate["reason"]
    elif candidate:
        status = "候补未启用"
        detail = "本轮补位名额已满。"
    elif "需" in profile["basis"]:
        status = "数据未接入"
        detail = profile["basis"] + "；当前快照不含这些资料，不据此投票。"
    else:
        status = "不参与方向票"
        detail = profile["basis"]
    return {**profile, "status": status, "availability_note": detail}


def build_investment_council(payload: dict[str, Any], *, now: datetime | None = None) -> dict[str, Any]:
    """Build an auditable panel, filling abstentions from a data-compatible reserve library."""
    top = payload.get("top_volume") or {}
    ah = payload.get("ah_top_volume") or {}
    live = payload.get("transmission_live") or {}
    timestamp = payload.get("now_hkt") or payload.get("generated_at")
    if now is not None:
        timestamp = now.isoformat()

    primary = [
        _abstain("林园", "成瘾消费与医药：垄断、高毛利和提价能力", "本周期没有毛利率、市场份额、定价权及多年经营数据；仅凭短期行情不足以判断护城河。"),
        _abstain("但斌", "长期持有全球顶级消费与科技企业", "缺少多年财报、盈利指引与竞争优势数据，短线涨跌不能替代长期企业质量判断。"),
        _abstain("李大霄", "做好人、买好股、得好报：低估值蓝筹", "缺少恒指/蓝筹估值历史分位、股息率及盈利质量数据，无法验证‘低估值’前提。"),
        _abstain("段永平", "买股票就是买公司：好模式、好文化、合理价格", "没有现金流、资本回报、治理质量和估值数据，无法按‘买公司’逻辑形成有效方向票。"),
        _breadth_vote(top),
        _leader_vote(top),
        _macro_vote(live),
    ]
    vacancies = [vote["name"] for vote in primary if vote["stance"] == "abstain"]

    candidates = [
        _marks_vote(payload),
        _dalio_vote(live),
        _soros_vote(top),
        _druckenmiller_vote(live),
    ]
    eligible = [candidate for candidate in candidates if candidate["stance"] != "abstain"]
    reserves: list[dict[str, Any]] = []
    for slot, candidate in enumerate(eligible[:len(vacancies)]):
        candidate = dict(candidate)
        candidate["reserve"] = True
        candidate["replaces"] = vacancies[slot]
        reserves.append(candidate)

    votes = primary + reserves
    counts = {key: sum(vote["stance"] == key for vote in votes) for key in VOTE_LABELS}
    valid = sum(counts[key] for key in ("bullish", "neutral", "cautious"))
    quorum = 4
    directions = {key: counts[key] for key in ("bullish", "neutral", "cautious")}
    if valid < quorum:
        decision, decision_status = "有效票不足，暂不形成合议方向", "no_quorum"
    else:
        leading = max(directions, key=directions.get)
        if directions[leading] / valid >= 2 / 3:
            decision, decision_status = f"{VOTE_LABELS[leading]}（{directions[leading]}/{valid} 票）", leading
        else:
            decision, decision_status = "意见分歧，暂不形成统一方向", "split"

    top_summary, ah_summary = top.get("summary") or {}, ah.get("summary") or {}
    evidence_coverage = [
        f"港股成交榜：{int(_number(top_summary.get('count')) or 0)} 只",
        f"A+H 排行：{int(_number(ah_summary.get('count')) or 0)} 只",
        f"跨市场指标：{sum(not (item or {}).get('missing', True) for item in (live.get('indicators') or {}).values())} 项可用",
    ]
    quality = (
        "部分数据源异常；请结合各席位的证据与弃权理由阅读。"
        if top.get("partial") or ah.get("partial") or live.get("errors")
        else "所有席位使用同一快照；缺少本风格所需依据时弃权，候补也必须通过数据门槛。"
    )

    candidate_results = {vote["name"]: vote for vote in candidates}
    used = {vote["name"] for vote in reserves}
    library = [_library_status(profile, used, candidate_results) for profile in ENGLISH_STYLE_LIBRARY]
    return {
        "as_of": timestamp,
        "title": "七席风格讨论",
        "decision": decision,
        "decision_status": decision_status,
        "counts": counts,
        "valid_votes": valid,
        "quorum": quorum,
        "primary_abstentions": len(vacancies),
        "reserve_used": len(reserves),
        "evidence_coverage": evidence_coverage,
        "data_quality": quality,
        "votes": votes,
        "english_library": library,
        "protocol": [
            "原七席按各自规则独立投票；每席等权，不按名气或资金规模加权。",
            "原席位因数据不足弃权时，按本轮数据可用性，从英文投资风格库依序选择合适候补补位；原席位弃权记录保留，候补需满足自己的数据门槛。",
            "票型为偏积极、中性观察、偏谨慎或弃权；弃权不计方向票。不同席位可能引用相同市场数据，票数不等于独立信息源数量。",
            "至少 4 张有效票才达到讨论门槛；某一方向需获有效票三分之二才形成合议方向，否则标记分歧或票数不足。",
            "投票只讨论整体市场环境，不是买入、卖出或持仓指令；所有姓名均为风格规则模拟，不代表本人观点。",
        ],
        "disclaimer": "英文/中文席位均为依据公开投资风格编写的规则模拟，相关人士没有参与、背书或提供实时观点。讨论结果仅供研究，不构成投资建议。",
    }
