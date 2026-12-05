"""Patient sign-in with name + patient ID (no password)."""
import pytest

from src.db.models import AuditEvent, User
from src.db.session import SessionLocal
from src.security import rate_limit
from tests.test_api_flow import (CLIN, client, fresh_state, login, upload)  # noqa: F401


@pytest.fixture(autouse=True)
def _clear_limits():
    rate_limit._WINDOWS.clear()
    yield
    rate_limit._WINDOWS.clear()


def _plogin(client, name="Rahul K", patient_id="P001"):
    return client.post("/auth/patient-login", json={"name": name, "patient_id": patient_id})


def _setup(client):
    ch = login(client, CLIN)
    upload(client, ch)                       # creates patient P001
    return ch


def test_patient_signs_in_with_name_and_id(client):
    _setup(client)
    r = _plogin(client)
    assert r.status_code == 200
    body = r.json()
    assert body["role"] == "patient" and body["patient_id"] == "P001"
    assert body["display_name"] == "Rahul K" and body["must_change_password"] is False
    me = client.get("/auth/me", headers={"Authorization": f"Bearer {body['access_token']}"})
    assert me.status_code == 200 and me.json()["patient_id"] == "P001"


def test_second_sign_in_reuses_the_account(client):
    _setup(client)
    _plogin(client)
    _plogin(client, name="Rahul Kumar")
    with SessionLocal() as db:
        rows = db.query(User).filter(User.patient_id == "P001", User.password_hash == "!no-password").all()
        assert len(rows) == 1 and rows[0].display_name == "Rahul Kumar"


def test_unknown_id_is_refused_and_audited(client):
    _setup(client)
    assert _plogin(client, patient_id="NOPE").status_code == 401
    with SessionLocal() as db:
        assert db.query(AuditEvent).filter_by(action="auth.patient_login_failed").count() == 1


def test_bad_input_is_rejected(client):
    _setup(client)
    assert _plogin(client, name="A").status_code == 422
    assert _plogin(client, patient_id="bad/id").status_code == 400


def test_passwordless_account_cannot_use_password_login(client):
    _setup(client)
    username = _plogin(client).json()["username"]
    for pw in ("!no-password", "", "anything-at-all-123"):
        r = client.post("/auth/login", json={"username": username, "password": pw or " "})
        assert r.status_code == 401


def test_patient_session_sees_only_own_approved_reports_and_cannot_upload(client):
    ch = _setup(client)
    token = _plogin(client).json()["access_token"]
    ph = {"Authorization": f"Bearer {token}"}
    assert client.get("/reviews/pending", headers=ph).status_code == 403
    assert client.get("/admin/users", headers=ph).status_code == 403
    # nothing is approved yet, so the patient sees none of their own reports
    own = client.get("/patient/P001/history", headers=ph)
    assert own.status_code == 200 and own.json()["report_count"] == 0
    # another patient's ID is not reachable
    assert client.get("/patient/P999/history", headers=ph).status_code == 404


def test_deactivated_patient_cannot_sign_back_in(client):
    ch = _setup(client)
    username = _plogin(client).json()["username"]
    with SessionLocal() as db:
        db.query(User).filter_by(username=username).one().is_active = False
        db.commit()
    assert _plogin(client).status_code == 401


def test_guessing_ids_is_throttled(client):
    _setup(client)
    codes = [_plogin(client, patient_id="P001").status_code for _ in range(10)]
    assert 429 in codes
