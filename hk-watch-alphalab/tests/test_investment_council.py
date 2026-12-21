from watcher.collectors.investment_council import build_investment_council


def _payload():
    rows = [
        {"name": f"龙头{i}", "change_pct": 2.0, "volume_ratio": 2.0, "main_inflow": 100.0}
        for i in range(5)
    ]
    return {
        "now_hkt": "2026-12-21T14:30:00+08:00",
        "top_volume": {
            "summary": {
                "count": 30,
                "advancers": 22,
                "decliners": 6,
                "main_inflow_positive": 20,
                "high_volume_ratio": 14,
            },
            "rows": rows,
        },
        "ah_top_volume": {"summary": {"count": 10}},
        "transmission_live": {
            "errors": [],
            "indicators": {
                "vix": {"value": 18.0, "change_1d_pct": -1.0, "missing": False},
                "tnx": {"value": 4.0, "change_1d_pct": -0.5, "missing": False},
                "dxy": {"value": 102.0, "change_1d_pct": -0.4, "missing": False},
                "cnh": {"value": 7.1, "change_1d_pct": 0.0, "missing": False},
                "hsi": {"value": 22000, "change_1d_pct": 1.0, "missing": False},
                "hstech": {"value": 5000, "change_1d_pct": 1.2, "missing": False},
            },
        },
    }


def test_council_uses_same_snapshot_and_reaches_quorum_with_evidence():
    result = build_investment_council(_payload())
    assert result["valid_votes"] == 7
    assert result["quorum"] == 4
    assert result["reserve_used"] == 4
    assert result["primary_abstentions"] == 4
    assert result["decision"] == "偏积极（6/7 票）"
    assert result["counts"]["abstain"] == 4
    assert len(result["votes"]) == 11
    assert all(vote["reason"] for vote in result["votes"])
    assert all(vote["evidence"] for vote in result["votes"] if vote["stance"] != "abstain")
    assert result["votes"][0]["stance"] == "abstain"
    assert "定价权" in result["votes"][0]["reason"]
    assert result["votes"][7]["reserve"] is True
    assert result["votes"][7]["replaces"] == "林园"
    assert len(result["english_library"]) == 10
    assert "不代表本人观点" in result["protocol"][-1]


def test_council_does_not_force_a_conclusion_when_coverage_is_missing():
    result = build_investment_council({"top_volume": {}, "transmission_live": {"indicators": {}}})
    assert result["valid_votes"] == 0
    assert result["decision_status"] == "no_quorum"
    assert result["decision"] == "有效票不足，暂不形成合议方向"
    assert all(vote["stance"] == "abstain" for vote in result["votes"])


def test_conflicting_votes_are_reported_as_a_split_not_averaged():
    payload = _payload()
    payload["top_volume"]["summary"].update(
        {"advancers": 10, "decliners": 19, "main_inflow_positive": 5}
    )
    for index, row in enumerate(payload["top_volume"]["rows"]):
        row.update({"change_pct": 2.0 if index < 2 else -1.0, "main_inflow": 100.0 if index < 2 else -100.0})
    for key, value in (("vix", -1.0), ("tnx", -0.5), ("dxy", -0.4), ("cnh", -0.4)):
        payload["transmission_live"]["indicators"][key]["change_1d_pct"] = value
    result = build_investment_council(payload)
    assert result["valid_votes"] == 7
    assert result["decision_status"] == "split"
