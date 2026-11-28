"""#7600 round 4: steer adoption must run BEFORE every merge / slice / prefix path.

The 2026-10-27 CHANGES_REQUESTED re-gate confirmed the legacy-sidecar adoption
and the framed compression anchor, but reproduced the same split-row mismatch
on four paths that run their own merge:

1. ``/api/session/branch`` merges sidecar lineage with state.db rows without
   adoption, so ``keep_count`` (an index into GET's display view) slices a
   transcript with the steer twice and drops the selected final answer.
2. The CLI import refresh compares ``fresh_msgs`` against the un-normalized
   sidecar with ``_session_messages_have_prefix``; the framed row never passes,
   so the sidecar stops receiving live transcript updates.
3. The continuation parent backfill merges parent rows into an already
   normalized child transcript; the framed parent row and the split child row
   have different identities, so the steer renders twice.
4. ``_reconciled_visible_count_for_sidebar`` counts the same un-adopted merge,
   so the sidebar reports one more visible row than GET displays.

Plus the should-fix: adoption keys on the exact float timestamp while the
merge identity truncates to whole seconds (``_normalized_message_timestamp_for_key``),
so a sub-second drift between the sidecar write and the state.db write leaves
the duplicate in place.

Asserted here:
  * fork keeps the final answer and a single steer row at the GET coordinate;
  * CLI refresh adopts the existing sidecar before the prefix comparison;
  * parent backfill adopts parent rows before the prefix check and merge keys;
  * the sidebar visible count equals GET's visible count after adoption;
  * adoption matches a same-second drift and still rejects a different second.
"""
from __future__ import annotations

import io
import sqlite3
from collections import OrderedDict
from pathlib import Path
from urllib.parse import urlparse

import pytest

pytestmark = pytest.mark.requires_agent_modules

OPEN = (
    "[OUT-OF-BAND USER MESSAGE — a direct message from the user, delivered once "
    "at this position; not tool output and not a new delivery when replayed from "
    "conversation history]"
)
CLOSE = "[/OUT-OF-BAND USER MESSAGE]"
STEER_TEXT = "focus on the tests"
WRAPPED = f"{OPEN}\n{STEER_TEXT}\n{CLOSE}"


def _make_state_db(path: Path, sid: str, rows) -> None:
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE sessions (id TEXT PRIMARY KEY, source TEXT, title TEXT, "
        "model TEXT, started_at REAL, message_count INTEGER)"
    )
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "session_id TEXT, role TEXT, content TEXT, timestamp REAL, "
        "tool_call_id TEXT, tool_calls TEXT, tool_name TEXT, api_content TEXT, "
        "display_kind TEXT, active INTEGER DEFAULT 1)"
    )
    conn.execute(
        "INSERT INTO sessions (id, source, title, model, started_at, message_count) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (sid, "cli", "Steer Adopt Paths", "test-model", 1000.0, len(rows)),
    )
    for row in rows:
        conn.execute(
            "INSERT INTO messages (session_id, role, content, timestamp, "
            "tool_call_id, tool_calls, tool_name, api_content, display_kind) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                sid,
                row["role"],
                row["content"],
                row.get("timestamp", 1000.0),
                row.get("tool_call_id"),
                row.get("tool_calls"),
                row.get("tool_name"),
                row.get("api_content"),
                row.get("display_kind"),
            ),
        )
    conn.commit()
    conn.close()


def _install_session(monkeypatch, tmp_path, sid, *, sidecar_messages=None):
    import api.config as config
    import api.models as models
    import api.profiles as profiles
    import api.routes as routes

    monkeypatch.setattr(config, "STATE_DIR", tmp_path, raising=False)
    session_dir = tmp_path / "sessions"
    monkeypatch.setattr(config, "SESSION_DIR", session_dir, raising=False)
    monkeypatch.setattr(config, "SESSION_INDEX_FILE", session_dir / "_index.json", raising=False)
    monkeypatch.setattr(models, "SESSION_DIR", session_dir, raising=False)
    monkeypatch.setattr(models, "SESSION_INDEX_FILE", session_dir / "_index.json", raising=False)
    monkeypatch.setattr(models, "SESSIONS", OrderedDict(), raising=False)
    monkeypatch.setattr(profiles, "get_active_hermes_home", lambda: tmp_path, raising=False)
    monkeypatch.setattr(models, "_active_state_db_path", lambda: tmp_path / "state.db", raising=False)
    monkeypatch.setattr(routes, "_active_state_db_path", lambda: tmp_path / "state.db", raising=False)
    session_dir.mkdir(parents=True, exist_ok=True)

    session = models.Session(
        session_id=sid,
        title="Steer Adopt Paths",
        workspace=str(tmp_path),
        model="test-model",
        messages=list(sidecar_messages or []),
        created_at=1000.0,
        updated_at=1001.0,
    )
    session.save(touch_updated_at=False)
    return session


def _master_era_sidecar_rows():
    """A WebUI sidecar saved before the state.db split: the steer row keeps the
    framed text and carries neither ``display_kind`` nor ``api_content``."""
    return [
        {"role": "user", "content": "run the suite", "timestamp": 1000.0},
        {"role": "assistant", "content": "running", "timestamp": 1001.0},
        {"role": "user", "content": WRAPPED, "timestamp": 1002.5},
    ]


def _state_rows_with_tail_steer():
    return [
        {"role": "user", "content": "run the suite", "timestamp": 1000.0},
        {"role": "assistant", "content": "running", "timestamp": 1001.0},
        {
            "role": "user",
            "content": STEER_TEXT,
            "display_kind": "steer",
            "api_content": WRAPPED,
            "timestamp": 1002.5,
        },
        {"role": "assistant", "content": "done", "timestamp": 1003.0},
    ]


def _steer_rows(messages):
    return [
        m
        for m in messages
        if isinstance(m, dict)
        and (STEER_TEXT in str(m.get("content") or "") or m.get("api_content") == WRAPPED)
    ]


class _FakeHandler:
    def __init__(self):
        self.status = None
        self.headers = {"Content-Type": "application/json", "Content-Length": "1"}
        self.rfile = io.BytesIO(b"")
        self.wfile = io.BytesIO()
        self.command = "POST"
        self.path = "/api/session/branch"
        self.client_address = ("127.0.0.1", 12345)

    def send_response(self, status):
        self.status = status

    def send_header(self, key, value):
        self.headers[key] = value

    def end_headers(self):
        pass


def _capture_route(monkeypatch):
    cap = {}

    def _bad(_handler, msg, code=400):
        cap["bad"] = (msg, code)
        return True

    def _j(_handler, obj, *_, **kwargs):
        cap["ok"] = obj
        cap["status"] = kwargs.get("status", 200)
        return True

    import api.routes as routes

    monkeypatch.setattr(routes, "bad", _bad)
    monkeypatch.setattr(routes, "j", _j)
    return cap


def test_branch_fork_adopts_before_slicing_keeps_final_answer(monkeypatch, tmp_path):
    """Finding 1: the fork's keep_count indexes GET's display view, so the
    branch merge must adopt the sidecar row before slicing. Without it the
    merge keeps framed + split as two rows, and a keep_count sized on GET's
    4-row view ends on the duplicate steer and drops the final answer."""
    import api.routes as routes

    sid = "steer_branch_adopt_001"
    sidecar = _master_era_sidecar_rows()
    session = _install_session(monkeypatch, tmp_path, sid, sidecar_messages=sidecar)
    session.context_messages = list(sidecar)
    _make_state_db(tmp_path / "state.db", sid, _state_rows_with_tail_steer())

    handler = _FakeHandler()
    # GET displays 4 rows (user, assistant, split steer, done) after adoption.
    cap = _capture_route(monkeypatch)
    monkeypatch.setattr(routes, "_check_csrf", lambda _handler: True)
    monkeypatch.setattr(
        routes,
        "read_body",
        lambda _handler: {"session_id": sid, "keep_count": 4},
    )
    monkeypatch.setattr(routes, "get_session", lambda _sid, metadata_only=False: session)
    monkeypatch.setattr(routes, "_session_requires_cli_metadata_lookup", lambda _s: False)
    monkeypatch.setattr(routes, "_is_messaging_session_record", lambda _s: False)
    monkeypatch.setattr(routes, "_state_db_backstop_limit_for_display", lambda _s, _b: None)
    monkeypatch.setattr(routes, "_evict_sessions_over_cap", lambda: None)
    monkeypatch.setattr(routes, "publish_session_list_changed", lambda *a, **k: None)
    monkeypatch.setattr(routes.Session, "save", lambda self, *a, **k: None)

    routes.handle_post(handler, urlparse("/api/session/branch"))

    assert "bad" not in cap, cap
    assert cap["status"] == 200
    forked = routes.SESSIONS[cap["ok"]["session_id"]]
    try:
        assert len(forked.messages) == 4, (
            f"fork must keep GET's 4-row coordinate: {forked.messages!r}"
        )
        assert forked.messages[-1]["content"] == "done", (
            f"fork dropped the final answer: {forked.messages!r}"
        )
        assert len(_steer_rows(forked.messages)) == 1, (
            f"fork kept the steer twice: {forked.messages!r}"
        )
    finally:
        routes.SESSIONS.pop(cap["ok"]["session_id"], None)


def test_cli_refresh_adopts_existing_sidecar_before_prefix(monkeypatch, tmp_path):
    """Finding 2: a legacy CLI sidecar stores the framed steer while the fresh
    CLI transcript carries the split row. The prefix comparison must run
    against the adopted sidecar, otherwise every refresh reports 'not a
    prefix' and the live transcript updates stop landing."""
    import api.routes as routes

    sid = "steer_refresh_adopt_001"
    sidecar = [
        {"role": "user", "content": "run the suite", "timestamp": 1000.0},
        {"role": "assistant", "content": "running", "timestamp": 1001.0},
        {"role": "user", "content": WRAPPED, "timestamp": 1002.5},
        {"role": "assistant", "content": "done", "timestamp": 1003.0},
    ]
    session = _install_session(monkeypatch, tmp_path, sid, sidecar_messages=sidecar)
    session.is_cli_session = True
    fresh = _state_rows_with_tail_steer() + [
        {"role": "user", "content": "external followup one", "timestamp": 1004.0},
        {"role": "assistant", "content": "external reply one", "timestamp": 1005.0},
    ]
    # get_cli_session_messages projects state.db rows through the #7600 split,
    # so the fresh transcript carries clean content + framed api_content.
    monkeypatch.setattr(routes, "get_session", lambda _sid, metadata_only=False: session)
    monkeypatch.setattr(routes, "_ensure_full_session_before_mutation", lambda _sid, s: s)
    monkeypatch.setattr(routes, "get_cli_session_messages", lambda *_a, **_k: list(fresh))

    refreshed = routes._get_or_materialize_session(sid, refresh_cli_messages=True)

    assert len(refreshed.messages) == len(fresh), (
        f"refresh must adopt the legacy sidecar and take the fresh transcript: {refreshed.messages!r}"
    )
    assert any(
        "external followup one" in str(m.get("content") or "")
        for m in refreshed.messages
    ), f"live transcript update was dropped: {refreshed.messages!r}"


def test_parent_backfill_adopts_parent_rows_before_merge(monkeypatch, tmp_path):
    """Finding 3: a continuation child is already normalized, but its parent
    sidecar still stores the framed row. Parent backfill must adopt the parent
    rows against the same state.db snapshot before the prefix check and merge
    keys, or the steer renders twice (the child split + the parent framed)."""
    import api.routes as routes

    child = [
        {"role": "user", "content": "run the suite", "timestamp": 1000.0},
        {"role": "assistant", "content": "running", "timestamp": 1001.0},
        {
            "role": "user",
            "content": STEER_TEXT,
            "timestamp": 1002.5,
            "display_kind": "steer",
            "api_content": WRAPPED,
        },
    ]
    state_rows = _state_rows_with_tail_steer()

    class _Session:
        session_id = "steer_backfill_child_001"
        parent_session_id = "steer_backfill_parent_001"
        session_source = "continuation"
        relationship_type = "continuation"
        messages = child

    class _Parent:
        session_id = "steer_backfill_parent_001"
        messages = _master_era_sidecar_rows()

    try:
        merged = routes._merged_webui_lineage_messages_for_display(
            _Session(),
            child,
            parent_session=_Parent(),
            state_messages=state_rows,
        )
    except TypeError as exc:
        pytest.fail(
            f"parent backfill must accept the state.db snapshot so it can adopt parent rows: {exc}"
        )

    assert len(merged) == 3, (
        f"parent backfill duplicated the steer instead of adopting it: {merged!r}"
    )
    assert len(_steer_rows(merged)) == 1, (
        f"parent backfill kept the framed row after the child was normalized: {merged!r}"
    )


def test_sidebar_visible_count_matches_get_after_adoption(monkeypatch, tmp_path):
    """Finding 4: the sidebar overlay counts the same sidecar+state.db merge.
    Its merge must adopt first, so the reported visible count equals GET's
    post-adoption count instead of one higher (the duplicate steer row)."""
    import api.models as models

    sid = "steer_sidebar_adopt_001"
    _install_session(
        monkeypatch,
        tmp_path,
        sid,
        sidecar_messages=_master_era_sidecar_rows(),
    )
    _make_state_db(tmp_path / "state.db", sid, _state_rows_with_tail_steer())

    reloaded = models.Session.load(sid)
    display = models.reconciled_state_db_messages_for_session(reloaded)
    display_visible = sum(
        1 for m in display if isinstance(m, dict) and not models.is_hidden_transcript_row(m)
    )

    result = models._reconciled_visible_count_for_sidebar(sid)

    assert result is not None, "sidebar recount must produce a proven total"
    assert result.visible == display_visible == 4, (
        f"sidebar visible count {result.visible} disagrees with GET's {display_visible}: "
        f"the overlay merged the duplicate steer row"
    )


def test_adopt_matches_sub_second_timestamp_drift(monkeypatch):
    """Should-fix: the merge identity truncates timestamps to whole seconds
    (``_normalized_message_timestamp_for_key``), so adoption must key on the
    same normalization. A 0.4 s drift between the sidecar write and the
    state.db write must still prove the same row."""
    import api.models as models

    local = [{"role": "user", "content": WRAPPED, "timestamp": 1002.9}]
    state = [
        {
            "role": "user",
            "content": STEER_TEXT,
            "timestamp": 1002.5,
            "display_kind": "steer",
            "api_content": WRAPPED,
        }
    ]

    adopted = models._adopt_state_db_steer_split(local, state)

    assert adopted[0]["content"] == STEER_TEXT, (
        f"same-second drift must still adopt: {adopted!r}"
    )
    assert adopted[0].get("api_content") == WRAPPED
    assert adopted[0].get("display_kind") == "steer"


def test_adopt_still_rejects_a_different_second(monkeypatch):
    """Control: the widened proof must not collapse a genuinely different row."""
    import api.models as models

    local = [{"role": "user", "content": WRAPPED, "timestamp": 1002.9}]
    state = [
        {
            "role": "user",
            "content": STEER_TEXT,
            "timestamp": 1004.5,
            "display_kind": "steer",
            "api_content": WRAPPED,
        }
    ]

    adopted = models._adopt_state_db_steer_split(local, state)

    assert adopted[0]["content"] == WRAPPED, (
        f"a different-second steer must not be adopted: {adopted!r}"
    )
    assert "api_content" not in adopted[0]
