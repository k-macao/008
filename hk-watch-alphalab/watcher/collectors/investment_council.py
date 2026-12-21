"""Deterministic, evidence-based style council for broad market context.

The named seats are rule-based interpretations of user-provided public investing
styles. They are not real people, do not represent their views, and do not produce
personalized security recommendations.
"""

from __future__ import annotations

from datetime import datetime
from math import ceil
from typing import Any

VOTE_LABELS = {
    "bullish": "偏积极",
    "neutral": "中性观察",
    "cautious": "偏谨慎",
    "abstain": "弃权",
}


def _number(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _format_pct(value: float | None) -> str:
    return "缺失" if value is None else f"{value:+.2f}%"


def _abstain(name: str, style: str, reason: str) -> dict[str, Any]:
    return {
        "name": name,
        "style": style,
        "stance": "abstain",
        "label": VOTE_LABELS["abstain"],
        "reason": reason,
        "evidence": [],
    }


def _breadth_vote(top: dict[str, Any]) -> dict[str, Any]:
    summary = top.get("summary") or {}
    total = _number(summary.get("count")) or 0
    advancers = _number(summary.get("advancers"))
    decliners = _number(summary.get("decliners"))
    positive_flow = _number(summary.get("main_inflow_positive"))
    high_volume = _number(summary.get("high_volume_ratio"))
    if not total or advancers is None or decliners is None or positive_flow is None:
        return _abstain(
            "陈小群",
            "高辨识度龙头、情绪接力、顺势快进快出",
            "成交榜缺少涨跌家数或主力流向统计，无法按短线情绪规则投票。",
        )

    breadth = advancers / total
    flow = positive_flow / total
    score = 0
    if breadth >= 0.56:
        score += 1
    elif breadth <= 0.42:
        score -= 1
    if flow >= 0.55:
        score += 1
    elif flow <= 0.40:
        score -= 1
    stance = "bullish" if score == 2 else "cautious" if score == -2 else "neutral"
    evidence = [
        f"成交榜样本 {int(total)} 只：上涨 {int(advancers)}、下跌 {int(decliners)}，上涨占比 {breadth:.0%}。",
        f"主力净流入为正 {int(positive_flow)} 只，占样本 {flow:.0%}；量比≥1.5 的有 {int(high_volume or 0)} 只。",
    ]
    rationale = {
        "bullish": "涨多于跌且资金流入面较广，短线情绪与资金方向相互印证。",
        "cautious": "下跌家数或资金流出面占优，追逐情绪龙头的胜率条件不足。",
        "neutral": "涨跌与资金信号未形成同向共振，暂以观察为主。",
    }[stance]
    return {
        "name": "陈小群",
        "style": "短线情绪与高辨识度龙头",
        "stance": stance,
        "label": VOTE_LABELS[stance],
        "reason": rationale,
        "evidence": evidence,
    }


def _leader_vote(top: dict[str, Any]) -> dict[str, Any]:
    rows = (top.get("rows") or [])[:5]
    if len(rows) < 3:
        return _abstain(
            "章建平",
            "主线热点题材、资金聚焦与趋势做多",
            "成交榜前排样本不足 3 只，无法判断是否出现资金聚焦的主线。",
        )
    active: list[dict[str, Any]] = []
    for row in rows:
        change = _number(row.get("change_pct"))
        ratio = _number(row.get("volume_ratio"))
        inflow = _number(row.get("main_inflow"))
        if change is not None and ratio is not None and inflow is not None:
            active.append({**row, "_change": change, "_ratio": ratio, "_inflow": inflow})
    if len(active) < 3:
        return _abstain(
            "章建平",
            "主线热点题材、资金聚焦与趋势做多",
            "榜单前排缺少完整涨幅、量比或资金数据，暂不能判断主线强度。",
        )
    confirmed = [
        row for row in active
        if row["_change"] > 0 and row["_ratio"] >= 1.5 and row["_inflow"] > 0
    ]
    weak = [
        row for row in active
        if row["_change"] <= 0 or row["_inflow"] <= 0
    ]
    top_summary = top.get("summary") or {}
    advancers = _number(top_summary.get("advancers")) or 0
    decliners = _number(top_summary.get("decliners")) or 0
    if len(confirmed) >= 3:
        stance = "bullish"
        rationale = "前排出现多只放量上涨且资金净流入的标的，短线主线有量价配合。"
    elif len(confirmed) <= 1 and len(weak) >= 3 and decliners > advancers:
        stance = "cautious"
        rationale = "榜单前排缺少放量上涨与资金流入共振，且市场下跌家数占优。"
    else:
        stance = "neutral"
        rationale = "前排强势标的数量不足以确认主线，暂不把个别异动外推为普遍趋势。"
    names = "、".join(str(row.get("name") or row.get("code")) for row in confirmed[:3]) or "暂无"
    evidence = [
        f"成交榜前 {len(active)} 只中，放量上涨且主力净流入 {len(confirmed)} 只（量比≥1.5）；代表：{names}。",
        f"全榜上涨 {int(advancers)} 只、下跌 {int(decliners)} 只。",
    ]
    return {
        "name": "章建平（章盟主）",
        "style": "主线热点题材、资金聚焦与趋势做多",
        "stance": stance,
        "label": VOTE_LABELS[stance],
        "reason": rationale,
        "evidence": evidence,
    }


def _macro_vote(live: dict[str, Any]) -> dict[str, Any]:
    indicators = live.get("indicators") or {}
    specs = [
        ("vix", "VIX", "volatility"),
        ("tnx", "美债10年收益率", "yield"),
        ("dxy", "美元指数", "dollar"),
        ("cnh", "美元/离岸人民币", "cnh"),
    ]
    risk_score = 0
    evidence: list[str] = []
    available = 0
    for key, label, kind in specs:
        item = indicators.get(key) or {}
        if item.get("missing"):
            continue
        value = _number(item.get("value"))
        change = _number(item.get("change_1d_pct"))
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
        evidence.append(f"{label} {value_text}，日变 {_format_pct(change)}。")
    if available < 2:
        return _abstain(
            "葛卫东",
            "宏观对冲与产业周期：商品/成长股逆向布局",
            "VIX、美债、美元及离岸人民币中可用数据不足两项，宏观信号不够交叉验证。",
        )
    stance = "bullish" if risk_score >= 2 else "cautious" if risk_score <= -2 else "neutral"
    rationale = {
        "bullish": "波动率、利率或美元压力整体缓和，宏观环境对风险资产相对友好。",
        "cautious": "波动率、利率或美元压力偏强，先控制风险敞口，等待更多确认。",
        "neutral": "宏观指标方向不一或变化有限，暂时看不出一致的风险偏好信号。",
    }[stance]
    return {
        "name": "葛卫东",
        "style": "宏观对冲与产业周期：商品/成长股逆向布局",
        "stance": stance,
        "label": VOTE_LABELS[stance],
        "reason": rationale,
        "evidence": evidence,
    }


def build_investment_council(
    payload: dict[str, Any], *, now: datetime | None = None
) -> dict[str, Any]:
    """Build an auditable seven-seat vote from one already-collected snapshot."""
    top = payload.get("top_volume") or {}
    ah = payload.get("ah_top_volume") or {}
    live = payload.get("transmission_live") or {}
    timestamp = payload.get("now_hkt") or payload.get("generated_at")
    if now is not None:
        timestamp = now.isoformat()
    votes = [
        _abstain(
            "林园",
            "成瘾消费与医药：垄断、高毛利和提价能力",
            "本周期没有毛利率、市场份额、定价权及多年经营数据；仅凭短期行情不足以判断护城河。",
        ),
        _abstain(
            "但斌",
            "长期持有全球顶级消费与科技企业",
            "缺少多年财报、盈利指引与竞争优势数据，短线涨跌不能替代长期企业质量判断。",
        ),
        _abstain(
            "李大霄",
            "做好人、买好股、得好报：低估值蓝筹",
            "缺少恒指/蓝筹估值历史分位、股息率及盈利质量数据，无法验证‘低估值’前提。",
        ),
        _abstain(
            "段永平",
            "买股票就是买公司：好模式、好文化、合理价格",
            "没有现金流、资本回报、治理质量和估值数据，无法按‘买公司’逻辑形成有效方向票。",
        ),
        _breadth_vote(top),
        _leader_vote(top),
        _macro_vote(live),
    ]

    counts = {key: sum(vote["stance"] == key for vote in votes) for key in VOTE_LABELS}
    valid = len(votes) - counts["abstain"]
    quorum = 3
    direction_votes = {key: counts[key] for key in ("bullish", "neutral", "cautious")}
    if valid < quorum:
        decision = "有效票不足，暂不形成合议方向"
        decision_status = "no_quorum"
    else:
        leading = max(direction_votes, key=direction_votes.get)
        if direction_votes[leading] / valid >= 2 / 3:
            decision = f"{VOTE_LABELS[leading]}（{direction_votes[leading]}/{valid} 票）"
            decision_status = leading
        else:
            decision = "意见分歧，暂不形成统一方向"
            decision_status = "split"

    top_summary = top.get("summary") or {}
    ah_summary = ah.get("summary") or {}
    evidence_coverage = [
        f"港股成交榜：{int(_number(top_summary.get('count')) or 0)} 只",
        f"A+H 排行：{int(_number(ah_summary.get('count')) or 0)} 只",
        f"跨市场指标：{sum(not (item or {}).get('missing', True) for item in (live.get('indicators') or {}).values())} 项可用",
    ]
    if top.get("partial") or ah.get("partial") or live.get("errors"):
        quality = "部分数据源异常；请结合各席位的证据与弃权理由阅读。"
    else:
        quality = "投票只使用本次落盘快照中可核对的数据；缺乏必要依据时弃权。"
    return {
        "as_of": timestamp,
        "title": "七席风格讨论",
        "decision": decision,
        "decision_status": decision_status,
        "counts": counts,
        "valid_votes": valid,
        "quorum": quorum,
        "evidence_coverage": evidence_coverage,
        "data_quality": quality,
        "votes": votes,
        "protocol": [
            "七席先按各自规则独立投票；每席等权，不按名气或资金规模加权。",
            "票型为偏积极、中性观察、偏谨慎或弃权；弃权不计入方向票。",
            "至少 3 张有效票才达到讨论门槛；某一方向需获有效票的三分之二，才显示为合议方向，否则标记分歧。",
            "投票只讨论市场环境，不是买入、卖出或持仓指令；不代表相关人士本人观点。",
        ],
        "disclaimer": "这是依据用户提供的投资风格描述编写的规则模拟席位，并非本人参与、背书或实时观点。讨论结果仅供研究，不构成投资建议。",
    }
