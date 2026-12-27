import pytest

from api import config
from tests import test_issue9120_managed_providers as _managed
from tests.test_issue9120_managed_providers import (
    KEY, URL, _manage, chat_as, write_yaml,
)

installation = _managed.installation  # the shared fixture, re-exported for this module

OFFICE = "http://office-box:11434/v1"
MINE = "http://localhost:11434/v1"


@pytest.mark.parametrize("own_key, managed_key", [
    ("ollama", "ollama"),
    ("lm-studio", "lm-studio"),
    ("sk-proj-test-9f3a77c1", "test"),
    ("sk-proj-my-own-key-123", "sk-proj-${TEAM_TOKEN}"),
])
@pytest.mark.parametrize("shape", ["providers", "custom_providers", "model"])
def test_a_profiles_own_server_and_key_keep_working(
    installation, monkeypatch, tmp_path, shape, own_key, managed_key
):
    own = {"base_url": MINE, "api_key": own_key}
    name = "custom" if shape == "model" else "custom:mine"
    profile = {"model": {"provider": name, "default": "m1", **(own if shape == "model" else {})}}
    if shape == "providers":
        profile["providers"] = {"mine": own}
    elif shape == "custom_providers":
        profile["custom_providers"] = [{"name": "mine", **own}]
    write_yaml(installation.profile, profile)
    _manage(installation, {"providers": {"office": {"base_url": OFFICE, "api_key": managed_key}}})
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", name)
    assert status == 200
    assert built == [("m1", MINE, own_key)]


@pytest.mark.parametrize("managed", [
    {"model": {"provider": "custom", "base_url": URL, "api_key": KEY}},
    {"model": {"provider": "custom", "api_base": URL, "api_key": KEY}},
    {"base_url": URL, "model": {"provider": "custom", "api_key": KEY}},
    {"api_base": URL, "model": {"provider": "custom", "api_key": KEY}},
], ids=["model.base_url", "model.api_base", "root base_url", "root api_base"])
def test_every_spelling_the_agent_reads_declares_the_managed_endpoint(
    installation, monkeypatch, tmp_path, managed
):
    write_yaml(installation.profile, {"model": {"provider": "custom", "default": "m1"}})
    _manage(installation, managed)
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom")
    assert status == 200
    assert built == [("m1", URL, KEY)]


@pytest.mark.parametrize("provider, official", [
    ("deepseek", "https://api.deepseek.com/v1"),
    ("openai-api", "https://api.openai.com/v1"),
    ("openrouter", "https://openrouter.ai/api/v1"),
    ("nvidia", "https://integrate.api.nvidia.com/v1"),
])
def test_a_managed_key_only_record_does_not_override_a_profile_own_endpoint_and_key(
    installation, monkeypatch, tmp_path, provider, official
):
    """G: a managed key-only record never touches a profile record with its own endpoint.

    The WebUI provider view keeps the profile's own endpoint and key; a
    key-only managed record for the same identity is skipped entirely when
    the profile record already owns a route (the Agent-side overlay handles
    wire credentials, so this asserts the WebUI routing layer's verdict).
    """
    own_key = "own-key-" + provider
    write_yaml(installation.profile, {
        "model": {"provider": provider, "default": "m1"},
        "providers": {provider: {"base_url": official, "api_key": own_key}},
    })
    _manage(installation, {"providers": {provider: {"api_key": KEY}}})
    with config.managed_provider_read_scope():
        view = config._provider_read_config()
        record = view.get("providers", {}).get(provider, {})
        assert record.get("api_key") == own_key
        assert record.get("base_url") == official
        model, resolved, _base_url = config.resolve_model_provider("m1")
        assert (model, resolved) == ("m1", provider)


@pytest.mark.parametrize("provider, official", [
    ("deepseek", "https://api.deepseek.com/v1"),
    ("openai-api", "https://api.openai.com/v1"),
    ("openrouter", "https://openrouter.ai/api/v1"),
    ("nvidia", "https://integrate.api.nvidia.com/v1"),
])
def test_a_managed_key_without_an_endpoint_fills_a_profile_provider_without_its_own_endpoint(
    installation, monkeypatch, tmp_path, provider, official
):
    """G: a managed key-only record fills a provider the profile never gave an endpoint.

    With no profile record of its own, the managed key-only row merges onto
    the model block the profile already names (never a new providers row, so
    a builtin stays a builtin), and WebUI routing still resolves the provider
    (the Agent's own resolver then supplies the official URL and the
    credential -- hence the WebUI-layer assertions here).
    """
    write_yaml(installation.profile, {
        "model": {"provider": provider, "default": "m1"},
    })
    _manage(installation, {"providers": {provider: {"api_key": KEY}}})
    with config.managed_provider_read_scope():
        view = config._provider_read_config()
        # the managed key merged onto the model block, not a providers row
        assert view.get("providers", {}).get(provider) is None
        assert view.get("model", {}).get("api_key") == KEY
        model, resolved, _base_url = config.resolve_model_provider("m1")
        assert (model, resolved) == ("m1", provider)
