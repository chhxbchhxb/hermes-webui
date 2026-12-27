"""Managed credential containment fails closed on unreadable command credentials.

Covers the Greptile P2 round on #9747: a managed ``key_cmd`` credential from
another token-source class (or one whose command cannot be read without running
it) must not pass the containment check. AGENTS.md: for containment checks,
fail closed when safety cannot be confirmed; unknown is not allowed.

Three sibling fail-open paths are pinned here:

A. :func:`api.config._managed_pair_verdict` allowed a callable credential when
   its command could not be read (``_command_credential_command`` returned
   ``None`` on an ImportError or on a callable that is not
   ``agent.command_token_source.CommandTokenSource``).
B. :func:`api.config._credential_pool_rows` returned ``[]`` when a pool's
   ``entries`` was missing or raised, so no pool row was ever judged.
C. :func:`api.config._router_named_record` returned ``None`` when its imports
   or the named-record lookup raised, so a keyless route was judged against
   nothing.

The known-empty / known-absent control groups (no ``key_cmd`` ledger, an
Agent-tagged non-command source, a pool whose ``entries`` returns ``[]``, a
provider the router has no record for, no managed ledger at all) keep their
original allow behaviour.
"""
import sys
import types

import pytest
import yaml

from api import config, profiles

PID = "custom:example-relay"
URL = "https://relay.invalid/v1"
OTHER = "https://other.invalid/v1"
KEY = "managed-fixture-only"
KEY_CMD = "printf " + KEY
PROFILE_OWN = "profile-own-key"


def _write_yaml(path, data):
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.fixture
def managed_env(monkeypatch, tmp_path):
    """Isolated HERMES_HOME plus a writable managed config file."""
    home = tmp_path / "home"
    managed = tmp_path / "managed"
    home.mkdir()
    managed.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setenv("HERMES_BASE_HOME", str(home))
    monkeypatch.setenv("HERMES_CONFIG_PATH", str(home / "config.yaml"))
    monkeypatch.setenv("HERMES_MANAGED_DIR", str(managed))
    pytest.importorskip(
        "hermes_cli.managed_scope", reason="requires Agent managed-config support"
    )
    monkeypatch.setattr(profiles, "_DEFAULT_HERMES_HOME", home)
    monkeypatch.setattr(profiles, "_INITIAL_HERMES_HOME", str(home))
    monkeypatch.setattr(config, "_models_cache_path", tmp_path / "models_cache.json")
    monkeypatch.setattr(config, "_LIVE_REBUILD_BUDGET_SECONDS", 0)
    _write_yaml(home / "config.yaml", {"model": {"provider": PID, "default": "m1"}})
    config.reload_config()
    config.invalidate_models_cache()
    yield managed / "config.yaml"
    config.invalidate_models_cache()


def _manage(managed_env, managed):
    _write_yaml(managed_env, managed)
    config.reload_config()
    config.invalidate_models_cache()


def _route(base_url, api_key, provider="custom", **extra):
    return {"provider": provider, "base_url": base_url, "api_key": api_key, **extra}


def _stub_module_without(monkeypatch, name):
    """Replace ``sys.modules[name]`` with a stub missing every attribute, so a
    ``from name import attr`` inside the code under test raises ImportError."""
    stub = types.ModuleType(name)
    monkeypatch.setitem(sys.modules, name, stub)


# ── A. unreadable / unknown callable command credentials ──────────────────────


class _ForeignTokenSource:
    """Another token-source class: carries ``_command`` like a key_cmd source,
    but is not ``agent.command_token_source.CommandTokenSource`` and has no
    ``cache_identity``, so its command cannot be read without running it."""

    def __init__(self, command):
        self._command = command

    def __call__(self):
        return "minted-secret"


def test_unknown_callable_credential_fails_closed_when_ledger_declares_key_cmd(
    managed_env,
):
    """A managed key_cmd credential from another token-source class must not
    pass containment (#9747 P2)."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"key_cmd": KEY_CMD, "base_url": URL}}},
    )
    credential = _ForeignTokenSource(KEY_CMD)
    with pytest.raises(config.CustomProviderRouteError) as excinfo:
        config.raise_for_custom_provider_route(_route(OTHER, credential))
    assert excinfo.value.reason == config.CUSTOM_ROUTE_NO_CREDENTIAL
    assert KEY not in str(excinfo.value) + excinfo.value.hint


def test_unreadable_callable_credential_fails_closed_when_import_fails(
    managed_env, monkeypatch
):
    """When ``agent.command_token_source`` cannot be imported, a callable whose
    command is unreadable fails closed against a ``key_cmd`` ledger."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"key_cmd": KEY_CMD, "base_url": URL}}},
    )
    _stub_module_without(monkeypatch, "agent.command_token_source")
    credential = _ForeignTokenSource(KEY_CMD)
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(_route(OTHER, credential))


def test_a_known_command_token_source_is_still_checked(managed_env):
    """Control: a real CommandTokenSource is read without running it and is
    still held to its declared endpoint."""
    command_token_source = pytest.importorskip("agent.command_token_source")
    _manage(
        managed_env,
        {"providers": {"example-relay": {"key_cmd": KEY_CMD, "base_url": URL}}},
    )
    source = command_token_source.CommandTokenSource(KEY_CMD, "example-relay")
    route = _route(URL, source)
    assert config.raise_for_custom_provider_route(route) is route
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(_route(OTHER, source))


def test_a_callable_with_a_known_non_command_source_stays_allowed(managed_env):
    """Control: an Agent-tagged non-command credential needs no key_cmd check."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"key_cmd": KEY_CMD, "base_url": URL}}},
    )

    class EntraCredential:
        cache_identity = "entra:fixture-account"
        hermes_credential_source = "entra-id"

        def __call__(self):
            return PROFILE_OWN

    route = _route(OTHER, EntraCredential())
    assert config.raise_for_custom_provider_route(route) is route


@pytest.mark.parametrize(
    "source",
    [None, "key-cmd"],
    ids=["identity-only", "foreign-key-cmd"],
)
def test_a_foreign_callable_identity_is_not_proof_of_a_non_command_source(
    managed_env, source
):
    """Another token-source class stays unknown even when it exposes an identity."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"key_cmd": KEY_CMD, "base_url": URL}}},
    )

    class ForeignIdentityCredential:
        cache_identity = "foreign:fixture-account"
        hermes_credential_source = source

        def __call__(self):
            return PROFILE_OWN

    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(_route(OTHER, ForeignIdentityCredential()))


def test_an_unknown_callable_without_a_cmd_ledger_stays_allowed(managed_env):
    """Control: with no ``key_cmd`` declared in the managed file, an unreadable
    callable cannot be a managed command credential, so it stays allowed."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    route = _route(OTHER, _ForeignTokenSource(KEY_CMD))
    assert config.raise_for_custom_provider_route(route) is route


def test_literal_credentials_stay_checked_and_foreign_literals_stay_allowed(
    managed_env,
):
    """Control: literal (non-callable) credentials keep the existing rule; a
    value the managed file does not hold stays allowed."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(_route(OTHER, KEY))
    route = _route(OTHER, PROFILE_OWN)
    assert config.raise_for_custom_provider_route(route) is route


# ── B. credential pools whose rows cannot be read ─────────────────────────────


class _BrokenPool:
    def entries(self):
        raise RuntimeError("pool unreadable")


class _MissingEntriesPool:
    pass


class _EmptyPool:
    def entries(self):
        return []


def test_a_pool_whose_entries_raise_fails_closed(managed_env):
    """A credential pool the route carries but cannot be read must fail closed:
    its rows cannot be ruled out as managed credentials (#9747 P2)."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    route = _route(OTHER, PROFILE_OWN, credential_pool=_BrokenPool())
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(route)


def test_a_pool_without_entries_fails_closed(managed_env):
    """A pool object with no ``entries`` callable is unreadable, not empty."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    route = _route(OTHER, PROFILE_OWN, credential_pool=_MissingEntriesPool())
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(route)


def test_a_known_empty_pool_stays_allowed(managed_env):
    """Control: a pool whose ``entries`` returns ``[]`` is known empty."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    route = _route(OTHER, PROFILE_OWN, credential_pool=_EmptyPool())
    assert config.raise_for_custom_provider_route(route) is route


def test_an_unreadable_pool_without_a_managed_ledger_stays_allowed(
    managed_env, monkeypatch
):
    """Control: with no managed config at all the check is a no-op, so even an
    unreadable pool cannot refuse the route."""
    _manage(managed_env, {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}})
    monkeypatch.delenv("HERMES_MANAGED_DIR")
    config.reload_config()
    config.invalidate_models_cache()
    route = _route(OTHER, PROFILE_OWN, credential_pool=_BrokenPool())
    assert config.raise_for_custom_provider_route(route) is route


# ── C. router named records that cannot be read ───────────────────────────────


def test_an_unreadable_router_record_fails_closed(managed_env, monkeypatch):
    """A keyless route is judged by the key the Agent's router would attach;
    when that named record cannot be read the route fails closed (#9747 P2)."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    _stub_module_without(monkeypatch, "hermes_cli.runtime_provider_custom")
    route = _route(OTHER, None)
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(route)


def test_a_router_record_lookup_error_fails_closed(managed_env, monkeypatch):
    """The named-record lookup raising must fail closed, not read as absent."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )

    def raising_lookup(*args, **kwargs):
        raise RuntimeError("lookup exploded")

    monkeypatch.setattr(
        "hermes_cli.runtime_provider_custom._get_named_custom_provider",
        raising_lookup,
    )
    route = _route(OTHER, None, provider="example-relay")
    with pytest.raises(config.CustomProviderRouteError):
        config.raise_for_custom_provider_route(route)


def test_a_keyless_route_without_a_record_stays_allowed(managed_env):
    """Control: a provider the router has no record for (known absent) keeps
    its original allow behaviour."""
    _manage(
        managed_env,
        {"providers": {"example-relay": {"api_key": KEY, "base_url": URL}}},
    )
    route = _route(OTHER, None)
    assert config.raise_for_custom_provider_route(route) is route
