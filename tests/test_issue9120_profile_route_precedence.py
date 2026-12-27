"""#9747 profile route precedence over managed provider records.

Route precedence between the profile's own provider records and the managed
(administrator) overlay:

* a profile record with its own endpoint wins over a managed record for the
  same identity -- the managed leaf is skipped entirely, key included;
* a managed record with an endpoint ADDS a provider identity the profile does
  not name, and that added identity routes ONLY when it is the active provider
  or is explicitly @hinted -- never for an unrelated bare model;
* a managed key-only record fills a profile identity that has no endpoint;
* a managed key_cmd never overrides a profile literal api_key on the same
  identity;
* same-identity spellings (acme vs Acme vs acme-corp) never duplicate records;
* a named profile with an external HERMES_CONFIG_PATH keeps reading that outer
  file inside the managed scope (M5);
* a named profile never reads server-process env for a managed key_env (M6).
"""

from api import config, profiles
from tests.test_issue9120_managed_providers import (
    KEY,
    URL,
    _manage,
    catalog,
    chat_as,
    installation,
    write_yaml,
)

MINE = "http://localhost:11434/v1"
ACME = "https://acme.invalid/v1"
PROFILE_KEY = "profile-own-key"
ACME_KEY = "acme-managed-key"


# ── E: an added provider routes only when active or explicitly hinted ───────


def test_added_managed_provider_never_hijacks_an_unrelated_bare_model(
    installation, monkeypatch, tmp_path
):
    """M1/M2: another provider's managed models list must not win a bare id."""
    # the hijacked model is NOT the configured default: Guard 1 only protects
    # the default id, so this is where the managed models list would win.
    write_yaml(
        installation.profile,
        {"model": {"provider": "openrouter", "default": "m2"}},
    )
    _manage(
        installation,
        {
            "providers": {
                "acme": {"base_url": ACME, "api_key": ACME_KEY, "models": ["m1"]}
            }
        },
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "openrouter")
    assert status == 200
    assert built and built[0][0] == "m1"
    # the bare id must not have been pulled onto the managed-only route
    assert built[0][1] != ACME and built[0][2] != ACME_KEY


def test_added_managed_provider_serves_its_explicit_hint(installation):
    """An @hinted managed-only provider keeps routing when explicitly picked."""
    write_yaml(
        installation.profile,
        {"model": {"provider": "openrouter", "default": "m2"}},
    )
    _manage(
        installation,
        {
            "providers": {
                "acme": {"base_url": ACME, "api_key": ACME_KEY, "models": ["m1"]}
            }
        },
    )
    with config.managed_provider_read_scope():
        model, provider, base_url = config.resolve_model_provider("@acme:m1")
    assert (model, provider, base_url) == ("m1", "acme", ACME)


def test_active_managed_only_provider_still_routes_its_bare_model(
    installation, monkeypatch, tmp_path
):
    """The active provider stays routable when the managed record fills it."""
    write_yaml(
        installation.profile,
        {"model": {"provider": "custom:acme", "default": "m1"}},
    )
    _manage(
        installation,
        {
            "providers": {
                "acme": {"base_url": ACME, "api_key": ACME_KEY, "model": "m1"}
            }
        },
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:acme")
    assert status == 200
    assert built == [("m1", ACME, ACME_KEY)]


# ── C: a profile record with its own endpoint wins over the managed leaf ─────


def test_profile_provider_own_endpoint_wins_over_managed_leaf(
    installation, monkeypatch, tmp_path
):
    """G: test_managed_wins_per_leaf now expects the profile's own URL."""
    write_yaml(
        installation.profile,
        {
            **{
                "model": {"provider": "custom:example-relay", "default": "fixture-model"},
            },
            "providers": {
                "example-relay": {
                    "api": "https://profile.invalid/v1",
                    "key_env": "FIXTURE_RELAY_KEY",
                    "models": ["fixture-model", "profile-extra"],
                }
            },
        },
    )
    write_yaml(installation.managed, {"providers": {"example-relay": {"api": URL}}})
    assert "profile-extra" in catalog().get("custom:example-relay", [])
    status, _type, built = chat_as(
        monkeypatch, tmp_path, "fixture-model", "custom:example-relay"
    )
    assert status == 200
    assert built == [("fixture-model", "https://profile.invalid/v1", "fixture-only")]


def test_same_endpoint_managed_key_does_not_replace_the_profile_key(
    installation, monkeypatch, tmp_path
):
    """Even a shared URL does not merge the managed record into an owned route."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:mine", "default": "m1"},
            "providers": {
                "mine": {"base_url": MINE, "api_key": PROFILE_KEY, "model": "m1"}
            },
        },
    )
    _manage(
        installation,
        {"providers": {"mine": {"base_url": MINE, "api_key": KEY}}},
    )
    with config.managed_provider_read_scope():
        view = config._provider_read_config()
        assert view["providers"]["mine"]["api_key"] == PROFILE_KEY
        selected, _source, _exact, _status = config._select_custom_provider_record(
            "custom:mine", "mine", view
        )
        assert selected is not None and selected["api_key"] == PROFILE_KEY
        bundle = config.resolve_custom_provider_bundle("custom:mine")
        assert bundle is not None and bundle["record"] == selected
        assert bundle["api_key"] == PROFILE_KEY
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, PROFILE_KEY)]


def test_model_api_credential_is_not_mistaken_for_an_endpoint(
    installation, monkeypatch, tmp_path
):
    """``model.api`` is a key field; it must not block a managed endpoint fill."""
    write_yaml(
        installation.profile,
        {
            "model": {
                "provider": "custom:mine",
                "default": "m1",
                "api": PROFILE_KEY,
            }
        },
    )
    _manage(installation, {"providers": {"mine": {"base_url": MINE}}})
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built and built[0][1] == MINE
    assert built[0][2] != KEY


def test_model_endpoint_wins_over_a_same_identity_provider_row_without_one(
    installation, monkeypatch, tmp_path
):
    """A providers row without a URL cannot back-door a managed URL over model.base_url."""
    write_yaml(
        installation.profile,
        {
            "model": {
                "provider": "custom:mine",
                "default": "m1",
                "base_url": MINE,
                "api_key": PROFILE_KEY,
            },
            "providers": {"mine": {"model": "m1"}},
        },
    )
    _manage(
        installation,
        {"providers": {"mine": {"base_url": URL, "api_key": KEY}}},
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, PROFILE_KEY)]


def test_profile_custom_row_own_endpoint_wins_over_managed_leaf(
    installation, monkeypatch, tmp_path
):
    """A custom_providers[] row with its own endpoint keeps its own key too."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:mine", "default": "m1"},
            "custom_providers": [
                {"name": "mine", "base_url": MINE, "api_key": PROFILE_KEY, "model": "m1"}
            ],
        },
    )
    _manage(installation, {"providers": {"mine": {"base_url": URL, "api_key": KEY}}})
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, PROFILE_KEY)]


def test_managed_endpoint_fills_a_custom_row_without_its_own_endpoint(
    installation, monkeypatch, tmp_path
):
    """A managed endpoint fills a profile custom row that declares none."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:mine", "default": "m1"},
            "custom_providers": [
                {"name": "mine", "api_key": PROFILE_KEY, "model": "m1"}
            ],
        },
    )
    _manage(installation, {"providers": {"mine": {"base_url": MINE}}})
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, PROFILE_KEY)]


def test_same_identity_spelling_never_duplicates_provider_records(
    installation, monkeypatch, tmp_path
):
    """M3: acme vs Acme under providers: must not mint two same-slug rows."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:acme", "default": "m1"},
            "providers": {
                "acme": {"base_url": ACME, "api_key": PROFILE_KEY, "model": "m1"}
            },
        },
    )
    _manage(
        installation,
        {"providers": {"Acme": {"base_url": "https://elsewhere.invalid/v1", "api_key": ACME_KEY}}},
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:acme")
    assert status == 200
    assert built == [("m1", ACME, PROFILE_KEY)]


# ── F: a profile literal api_key beats a managed key_cmd on the same record ──


def test_profile_literal_api_key_beats_managed_key_cmd(
    installation, monkeypatch, tmp_path
):
    """M4: a managed key_cmd must not displace the profile's own literal key."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:mine", "default": "m1"},
            "custom_providers": [
                {"name": "mine", "api_key": PROFILE_KEY, "model": "m1"}
            ],
        },
    )
    _manage(
        installation,
        {
            "providers": {
                "mine": {"base_url": MINE, "key_cmd": "printf managed-key"}
            }
        },
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, PROFILE_KEY)]


# ── A: named profile + external HERMES_CONFIG_PATH stays on the outer file ───


def test_named_profile_managed_scope_reads_the_external_config_path(
    installation, monkeypatch, tmp_path
):
    """M5: the managed read source matches the catalog's outer-file source."""
    outer = tmp_path / "outside-profile.yaml"
    write_yaml(
        outer,
        {
            "model": {"provider": "custom:example-relay", "default": "fixture-model"},
            "providers": {
                "example-relay": {
                    "api": URL,
                    "key_env": "FIXTURE_RELAY_KEY",
                    "models": ["outer-one"],
                }
            },
        },
    )
    monkeypatch.setenv("HERMES_CONFIG_PATH", str(outer))
    named = installation.home / "profiles" / "named"
    named.mkdir(parents=True)
    write_yaml(
        named / "config.yaml",
        {
            "model": {"provider": "custom:example-relay", "default": "fixture-model"},
            "providers": {
                "example-relay": {
                    "api": URL,
                    "key_env": "FIXTURE_RELAY_KEY",
                    "models": ["named-one"],
                }
            },
        },
    )
    write_yaml(installation.managed, {"providers": {"example-relay": {"api": URL}}})
    config.reload_config()
    config.invalidate_models_cache()
    profiles.set_request_profile("named")
    try:
        assert "outer-one" in catalog().get("custom:example-relay", [])
        assert "named-one" not in catalog().get("custom:example-relay", [])
    finally:
        profiles.clear_request_profile()


# ── M6: server-env-only key_env stays rejected for a named profile ───────────


def test_named_profile_server_env_only_key_env_stays_rejected(
    installation, monkeypatch, tmp_path
):
    """A managed key_env never falls back to server-process env (profile env only)."""
    named = installation.home / "profiles" / "named"
    named.mkdir(parents=True)
    write_yaml(
        named / "config.yaml",
        {"model": {"provider": "custom:example-relay", "default": "fixture-model"}},
    )
    write_yaml(
        installation.managed,
        {"providers": {"example-relay": {"api": URL, "key_env": "SERVER_ONLY_RELAY_KEY"}}},
    )
    monkeypatch.setenv("SERVER_ONLY_RELAY_KEY", "server-secret")
    config.reload_config()
    config.invalidate_models_cache()
    profiles.set_request_profile("named")
    try:
        status, _type, built = chat_as(
            monkeypatch, tmp_path, "fixture-model", "custom:example-relay"
        )
    finally:
        profiles.clear_request_profile()
    assert status == 400
    assert built == []


def test_profile_owned_keyless_route_keeps_its_placeholder_when_managed_names_it(
    installation, monkeypatch, tmp_path
):
    """A skipped managed record must not change a profile keyless placeholder."""
    write_yaml(
        installation.profile,
        {
            "model": {"provider": "custom:mine", "default": "m1"},
            "providers": {"mine": {"base_url": MINE, "model": "m1"}},
        },
    )
    _manage(
        installation,
        {"providers": {"mine": {"base_url": URL, "api_key": KEY}}},
    )
    status, _type, built = chat_as(monkeypatch, tmp_path, "m1", "custom:mine")
    assert status == 200
    assert built == [("m1", MINE, config.KEYLESS_CUSTOM_API_KEY)]


def test_profile_own_values_uses_the_external_config_path(installation, monkeypatch, tmp_path):
    """The literal-owner exemption reads the same named-profile source as the view."""
    outer = tmp_path / "outside-profile.yaml"
    write_yaml(outer, {"providers": {"mine": {"api_key": PROFILE_KEY}}})
    named = installation.home / "profiles" / "named"
    named.mkdir(parents=True)
    write_yaml(named / "config.yaml", {})
    monkeypatch.setenv("HERMES_CONFIG_PATH", str(outer))
    profiles.set_request_profile("named")
    try:
        own = config._profile_own_values(named)
    finally:
        profiles.clear_request_profile()
    assert config._managed_fingerprint("own", PROFILE_KEY) in own
