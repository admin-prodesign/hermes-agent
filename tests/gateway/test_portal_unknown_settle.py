"""A lost portal API turn settles as interrupted and is not replayed."""

from gateway.session_unattended_unknown import is_portal_api_turn, settle_recovered_unattended
from persistence_assembly import open_persistence, profile_scope
from tests.fixtures.storage_seed import seed_session


def test_lost_portal_turn_settles_and_a_plain_api_turn_still_waits():
    store = open_persistence(profile_scope(), eager=True)
    try:
        epoch = store.runtime.begin_epoch(instance_id="portal-unknown")
        for sid, settings in (
            ("portal-lost", {"portal_user_id": "emp-alice"}),
            ("api-lost", {}),
        ):
            seed_session(store, sid, "api_server")
            store.admissions.admit(
                epoch=epoch, principal_id="api", session_id=sid, request_id="run_" + sid,
                payload={"text": "lost", "api_turn_v1": {"history": None, "settings": settings}})
            store.admissions.claim(epoch=epoch, session_id=sid)
        epoch = store.runtime.begin_epoch(instance_id="portal-unknown-cold")
        store.admissions.recover(epoch=epoch)
        portal = store.admissions.list(session_id="portal-lost", pending_only=False)[0]
        assert is_portal_api_turn({"payload": {"api_turn_v1": {"settings": {"portal_user_id": "emp-alice"}}}})
        assert settle_recovered_unattended(store, epoch) == 1
        settled = next(
            row for row in store.admissions.list(session_id="portal-lost", pending_only=False)
            if row.admission_id == portal.admission_id)
        assert (settled.status, settled.outcome) == ("terminal", "interrupted")
        plain = store.admissions.list(session_id="api-lost", pending_only=False)[0]
        assert plain.status == "unknown"
        later, _created = store.admissions.admit(
            epoch=epoch, principal_id="api", session_id="portal-lost", request_id="run_later",
            payload={"text": "again", "api_turn_v1": {
                "history": None, "settings": {"portal_user_id": "emp-alice"}}})
        assert later.status in {"queued", "started"}
        blocked = store.admissions.admit(
            epoch=epoch, principal_id="api", session_id="api-lost", request_id="run_blocked",
            payload={"text": "again", "api_turn_v1": {"history": None, "settings": {}}})
        assert blocked[0].status == "queued"
    finally:
        store.close()
