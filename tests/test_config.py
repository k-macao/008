from app.config import Settings, mask_token


def clear_tokens(monkeypatch):
    for key in (
        "sina_token", "SINA_TOKEN", "SINA_MCP_TOKEN",
        "pushplus_token", "PUSHPLUS_TOKEN",
        "j10_token", "J10_TOKEN", "JIN10_TOKEN", "JIN10_MCP_TOKEN", "JIN10_BEARER_TOKEN",
        "deepseek_token", "DEEPSEEK_TOKEN", "DEEPSEEK_API_KEY", "deepserk_token",
        "ths_token", "THS_TOKEN", "THS_REFRESH_TOKEN", "IFIND_REFRESH_TOKEN",
    ):
        monkeypatch.delenv(key, raising=False)


def test_exact_requested_env_names_and_case_insensitive_compat(monkeypatch):
    clear_tokens(monkeypatch)
    monkeypatch.setenv("sina_token", "sina-secret")
    monkeypatch.setenv("pushplus_token", "push-secret")
    monkeypatch.setenv("j10_token", "jin-secret")
    monkeypatch.setenv("deepseek_token", "deep-secret")
    monkeypatch.setenv("ths_token", "ths-secret")
    settings = Settings.from_env()
    assert [settings.token_for(k) for k in ("sina", "pushplus", "jin10", "deepseek", "ths")] == [
        "sina-secret", "push-secret", "jin-secret", "deep-secret", "ths-secret"
    ]
    assert settings.missing() == []


def test_deepseek_api_key_compat_and_previous_typo_alias(monkeypatch):
    clear_tokens(monkeypatch)
    monkeypatch.setenv("DEEPSEEK_API_KEY", "api-key-compat")
    assert Settings.from_env().deepseek_token == "api-key-compat"
    clear_tokens(monkeypatch)
    monkeypatch.setenv("deepserk_token", "previous-typo-compat")
    assert Settings.from_env().deepseek_token == "previous-typo-compat"


def test_missing_and_masking(monkeypatch):
    clear_tokens(monkeypatch)
    settings = Settings.from_env()
    assert len(settings.missing()) == 5
    assert mask_token("") == "(未设置)"
    assert mask_token("12345678") == "****"
    assert mask_token("1234567890abcdef") == "1234****cdef"
