"""Managed models-only records remain picker allowlists without becoming routes."""

from types import SimpleNamespace
from urllib.parse import urlparse

from tests.test_issue9120_managed_providers import (  # noqa: F401
    catalog,
    chat_as,
    installation,
    write_yaml,
)
from api import config, routes

ALLOWED = "claude-allowed"
UNSELECTED = "claude-unselected"
OWN_URL = "https://profile.invalid/v1"
OWN_KEY = "profile-owned-key"


def _managed_models(installation, monkeypatch, *, discovered=False):  # noqa: F811
    write_yaml(
        installation.profile,
        {"model": {"provider": "anthropic", "default": ALLOWED}},
    )
    record = {"models": [ALLOWED]}
    if discovered:
        record["models_discovered"] = True
    write_yaml(installation.managed, {"providers": {"anthropic": record}})
    config.reload_config()
    config.invalidate_models_cache()
    monkeypatch.setattr(
        config,
        "_read_live_provider_model_ids",
        lambda _provider: [ALLOWED, UNSELECTED],
    )


def test_static_catalog_keeps_managed_models_only_allowlist(installation, monkeypatch):  # noqa: F811
    _managed_models(installation, monkeypatch)
    assert catalog().get("anthropic") == [ALLOWED]


def test_rebuilt_catalog_keeps_managed_models_only_allowlist(installation, monkeypatch):  # noqa: F811
    _managed_models(installation, monkeypatch)
    payload = config.get_available_models(force_refresh=True)
    group = next(g for g in payload["groups"] if g.get("provider_id") == "anthropic")
    assert [m["id"] for m in group["models"]] == [ALLOWED]


def test_live_endpoint_keeps_managed_models_only_allowlist(installation, monkeypatch):  # noqa: F811
    _managed_models(installation, monkeypatch)
    monkeypatch.setattr(
        "hermes_cli.models.provider_model_ids",
        lambda _provider: [ALLOWED, UNSELECTED],
    )
    routes._clear_live_models_cache()
    try:
        status, payload = routes._handle_live_models(
            SimpleNamespace(headers={}), urlparse("/api/models/live?provider=anthropic")
        )
    finally:
        routes._clear_live_models_cache()
    assert status == 200
    assert [m["id"] for m in payload["models"]] == [ALLOWED]


def test_discovered_managed_models_are_not_an_allowlist(installation, monkeypatch):  # noqa: F811
    _managed_models(installation, monkeypatch, discovered=True)
    assert set(catalog().get("anthropic", [])) == {ALLOWED, UNSELECTED}


def test_managed_models_only_record_does_not_replace_the_profile_route(
    installation, monkeypatch, tmp_path  # noqa: F811
):
    write_yaml(
        installation.profile,
        {
            "model": {
                "provider": "openai",
                "default": "m1",
                "base_url": OWN_URL,
                "api_key": OWN_KEY,
            }
        },
    )

    def route(managed):
        write_yaml(installation.managed, managed)
        config.reload_config()
        config.invalidate_models_cache()
        return chat_as(monkeypatch, tmp_path, "m1", "openai")

    without = route({})
    assert without[0] == 200
    assert route({"providers": {"openai": {"models": ["m1"]}}}) == without
