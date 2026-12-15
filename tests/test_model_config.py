"""调查模型固定为 DeepSeek Flash，且不在缺少密钥时发请求。"""

from backend.enterprise.agents.investigate import ModelApiRequired, investigate
from backend.enterprise.agents.model import BASE_URL, MODEL_NAME, model_name


def test_default_model_is_deepseek_flash(monkeypatch):
    monkeypatch.delenv("EXPENSE_MODEL_NAME", raising=False)
    assert MODEL_NAME == "deepseek-flash"
    assert model_name() == "deepseek-flash"
    assert BASE_URL == "https://api.deepseek.com"


def test_investigate_asks_for_deepseek_key(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("EXPENSE_MODEL_API_KEY", raising=False)
    try:
        investigate({"claim_id": "x"})
    except ModelApiRequired as exc:
        message = str(exc)
    else:
        raise AssertionError("没有密钥时应该停住")
    assert "deepseek-flash" in message
    assert "DEEPSEEK_API_KEY" in message
    assert "千问" not in message
