import httpx

from app.clients.deepseek import check_deepseek
from app.clients.pushplus import check_pushplus
from app.clients.ths import check_ths


def test_pushplus_dry_run_does_not_call_network(monkeypatch):
    def unexpected(*args, **kwargs):
        raise AssertionError("dry-run must not send")
    monkeypatch.setattr(httpx, "post", unexpected)
    result = check_pushplus("secret", send=False)
    assert result.ok and result.skipped


def test_pushplus_send_success(monkeypatch):
    def fake_post(*args, **kwargs):
        return httpx.Response(
            200,
            json={"code": 200, "msg": "ok", "data": "receipt"},
            request=httpx.Request("POST", "https://www.pushplus.plus/send"),
        )
    monkeypatch.setattr(httpx, "post", fake_post)
    result = check_pushplus("secret", send=True)
    assert result.ok and "受理" in result.message


def test_deepseek_api_success(monkeypatch):
    def fake_post(url, headers, json, timeout):
        assert url.endswith("/chat/completions")
        assert headers["Authorization"] == "Bearer secret"
        return httpx.Response(200, json={"model": "deepseek-flash", "choices": [{"message": {"content": "pong"}}], "usage": {"total_tokens": 2}})
    monkeypatch.setattr(httpx, "post", fake_post)
    result = check_deepseek("secret")
    assert result.ok and "pong" in result.message


def test_deepseek_insufficient_balance_is_reachable_not_connectivity_failure(monkeypatch):
    monkeypatch.setattr(
        httpx,
        "post",
        lambda *a, **kw: httpx.Response(
            402,
            json={"error": {"code": "insufficient_balance_error", "message": "Insufficient Balance"}},
        ),
    )
    result = check_deepseek("secret")
    assert result.ok and result.skipped
    assert "余额不足" in result.message
    assert "连通性测试不因此判失败" in result.message
    assert "Insufficient Balance" not in result.message


def test_ths_refresh_token_exchange(monkeypatch):
    def fake_post(url, headers, timeout):
        assert url.endswith("/get_access_token")
        assert headers["refresh_token"] == "refresh-secret"
        return httpx.Response(200, json={"errorcode": 0, "data": {"access_token": "access-token-secret"}})
    monkeypatch.setattr(httpx, "post", fake_post)
    result = check_ths("refresh-secret")
    assert result.ok and "access-token-secret" not in result.message
    assert result.detail["access_token_masked"] == "acce****cret"


def test_ths_rejects_api_error(monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: httpx.Response(200, json={"errorcode": -1302, "errmsg": "expired"}))
    result = check_ths("bad-refresh")
    assert not result.ok and "-1302" in result.message
