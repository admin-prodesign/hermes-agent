"""A batch of session deletes collects retired media once, with the same end state as one delete per id.

``SessionDB.delete_session`` runs ``after_sessions_removed`` after every call. On a large state.db that
collection's messages scan dominates, so a loop of deletes spends the scan once per session.
``delete_sessions`` commits each delete on its own and scans once at the end. A kept transcript mention
still owns its file.
"""
from contextlib import contextmanager
from pathlib import Path

import pytest

import hermes_state
import session_retention
from gateway.session_ingress_media import native_inputs_root
from persistence_assembly import open_persistence, open_persistence_reader, profile_scope
from tests.fixtures.storage_holder import raw_holder
from tests.fixtures.storage_seed import seed_messages, seed_session
from tools.results import _build_persisted_message

_KEEP = "keep"
_DOOMED = ("a", "b", "c")
_REQUEST = (*_DOOMED, "missing")


def _plant(home, monkeypatch):
    """One home: a kept session that mentions one retired image and one spill archive, plus three
    deletable sessions. Two other retired images and the other archive have no surviving mention."""
    monkeypatch.setenv("HERMES_HOME", str(home))
    home.mkdir()
    store = open_persistence(profile_scope(home=home), eager=True)
    try:
        seed_session(store, _KEEP, "cli")
        for sid in _DOOMED:
            seed_session(store, sid, "cli", end_reason="user_exit")
        root = native_inputs_root()
        refs = []
        for index in range(3):
            digest = f"{index:064x}"
            path = root / digest / f"note_{index}.png"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"x")
            refs.append({"path": str(path), "sha256": digest, "size": 1})
        seed_messages(store, _KEEP, {"role": "user", "content": f"[Image attached at: {refs[0]['path']}]"})
        store.admissions.record_retired_media(refs)
        spill = home / "cache" / "spillover"
        spill.mkdir(parents=True)
        for name in ("shared.txt", "only_b.txt"):
            (spill / name).write_text("archived", encoding="utf-8")

        def pointer(name):
            return _build_persisted_message(
                preview="preview", has_more=True, original_size=150_000, file_path=str(spill / name))

        seed_messages(store, _KEEP, {"role": "user", "content": pointer("shared.txt")})
        seed_messages(store, "a", {"role": "user", "content": pointer("shared.txt")})
        seed_messages(store, "b", {"role": "user", "content": pointer("only_b.txt")})
        return refs
    finally:
        store.close()


def _outcome(home, refs):
    with open_persistence_reader(home) as store:
        present = tuple(sid for sid in (_KEEP, *_DOOMED) if store.sessions.get(sid) is not None)
        held = {value["path"] for _key, value in store.admissions.retired_candidates("media")}
    media_here = tuple(Path(ref["path"]).exists() for ref in refs)
    media_held = tuple(ref["path"] in held for ref in refs)
    spill = home / "cache" / "spillover"
    names = tuple(sorted(path.name for path in spill.iterdir())) if spill.is_dir() else ()
    return present, media_here, media_held, names


def _trace_media_scans(store):
    """Statements that search messages for retired-media digests (``json_each``), not the spillover prefilter."""
    holder = raw_holder(store)
    seen = []

    def trace(sql):
        if "messages" in sql and "json_each" in sql:
            seen.append(sql)

    original = holder._read_ctx

    @contextmanager
    def traced():
        with original() as conn:
            conn.set_trace_callback(trace)
            try:
                yield conn
            finally:
                conn.set_trace_callback(None)

    holder._read_ctx = traced
    holder._conn.set_trace_callback(trace)
    return seen


@pytest.fixture
def quiet_standin(monkeypatch):
    monkeypatch.setattr(hermes_state, "_warned", True)


def test_batch_delete_collects_retired_media_once_and_matches_single_deletes(tmp_path, monkeypatch, quiet_standin):
    batch_home, single_home = tmp_path / "batch", tmp_path / "single"
    batch_refs = _plant(batch_home, monkeypatch)
    single_refs = _plant(single_home, monkeypatch)
    calls = []
    real = session_retention.collect_retired_media

    def counting(store, home):
        calls.append(1)
        return real(store, home)

    monkeypatch.setattr(session_retention, "collect_retired_media", counting)

    monkeypatch.setenv("HERMES_HOME", str(batch_home))
    with hermes_state.SessionDB(db_path=batch_home / "state.db") as db:
        scans = _trace_media_scans(db._store)
        with pytest.raises(TypeError):
            db.delete_sessions("a")
        assert db.delete_sessions([]) == 0
        assert calls == []
        assert db.delete_sessions(list(_REQUEST)) == len(_DOOMED)
    full = [sql for sql in scans if "id>" not in sql.replace(" ", "")]
    assert calls == [1]
    assert len(full) == 1, f"one messages scan must cover every media candidate, saw {len(full)}"

    calls.clear()
    monkeypatch.setenv("HERMES_HOME", str(single_home))
    with hermes_state.SessionDB(db_path=single_home / "state.db") as db:
        for sid in _REQUEST:
            db.delete_session(sid)
    assert len(calls) == len(_REQUEST)

    batch_state = _outcome(batch_home, batch_refs)
    assert batch_state == _outcome(single_home, single_refs)
    present, media_here, media_held, spills = batch_state
    assert present == (_KEEP,)
    assert media_here == (True, False, False)
    assert media_held == (True, False, False)
    assert spills == ("shared.txt",)


def test_failed_collection_keeps_committed_deletes_for_the_next_pass(tmp_path, monkeypatch, quiet_standin):
    """A batch killed during collection leaves the deletes committed. The next collection finishes it
    and still keeps a file a surviving session mentions."""
    home = tmp_path / "killed"
    refs = _plant(home, monkeypatch)
    real = session_retention.collect_retired_media

    def boom(store, store_home):
        raise RuntimeError("killed during collect")

    monkeypatch.setattr(session_retention, "collect_retired_media", boom)
    monkeypatch.setenv("HERMES_HOME", str(home))
    with hermes_state.SessionDB(db_path=home / "state.db") as db:
        with pytest.raises(RuntimeError, match="killed during collect"):
            db.delete_sessions(list(_DOOMED))
    present, media_here, _held, spills = _outcome(home, refs)
    assert present == (_KEEP,)
    assert media_here == (True, True, True)
    assert spills == ("only_b.txt", "shared.txt")

    monkeypatch.setattr(session_retention, "collect_retired_media", real)
    with open_persistence(profile_scope(home=home), eager=True) as store:
        real(store, store.scope.profile_dir)
    _present, media_here, media_held, spills = _outcome(home, refs)
    assert _present == (_KEEP,)
    assert media_here == (True, False, False)
    assert media_held == (True, False, False)
    assert spills == ("shared.txt",)
