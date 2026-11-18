"""
F4 regression tests: login sessions are tracked server-side.

  * logout revokes THAT session - a copied cookie stops working immediately;
  * other logins of the same account (other devices) stay valid after one logs out;
  * a password / ownership change ends every session of the account (auth_version);
  * an admin resetting another admin's password signs that admin out;
  * deactivation still takes effect immediately; forged / unknown / expired session ids are refused.
"""

from datetime import datetime, timedelta

import pytest

from app.extensions import db
from app.models.auth_session import AUTH_SESSION_MAX_AGE, AuthSession
from app.models.user import User

from .conftest import login, login_admin, logged_in


def cookie_value(client):
    c = client.get_cookie("session")
    assert c is not None
    return c.value


def clone(app, client):
    """A second browser holding an exact copy of this client's session cookie (a stolen cookie)."""
    other = app.test_client()
    other.set_cookie("session", cookie_value(client))
    return other


def sessions_for(app, username):
    with app.app_context():
        uid = User.query.filter_by(username=username).one().id
        return AuthSession.query.filter_by(user_id=uid).all()


# ---------------------------------------------------------------- login registers a session
def test_login_creates_one_tracked_session(app, data):
    login(app.test_client(), "alice")
    rows = sessions_for(app, "alice")
    assert len(rows) == 1 and rows[0].revoked_at is None and len(rows[0].id) == 32


def test_each_login_gets_its_own_session_id(app, data):
    login(app.test_client(), "alice"); login(app.test_client(), "alice")
    ids = {r.id for r in sessions_for(app, "alice")}
    assert len(ids) == 2


# ---------------------------------------------------------------- logout
def test_logout_invalidates_the_current_session(app, data):
    c = login(app.test_client(), "alice")
    assert logged_in(c)
    c.post("/account/logout")
    assert not logged_in(c)
    assert all(r.revoked_at is not None for r in sessions_for(app, "alice"))


def test_a_copied_pre_logout_cookie_stops_working_after_logout(app, data):
    c = login(app.test_client(), "alice")
    stolen = clone(app, c)
    assert logged_in(stolen), "the copy works while the real session is alive"
    c.post("/account/logout")
    assert not logged_in(stolen), "the copied cookie must be dead once the owner logs out"
    assert not logged_in(c)


def test_logging_out_one_device_does_not_log_out_the_others(app, data):
    phone = login(app.test_client(), "alice")
    laptop = login(app.test_client(), "alice")
    phone.post("/account/logout")
    assert not logged_in(phone)
    assert logged_in(laptop), "no global logout: the other device stays signed in"


def test_admin_logout_invalidates_the_admin_session_and_its_copies(app, data):
    a = login_admin(app.test_client())
    stolen = clone(app, a)
    assert stolen.get("/admin/").status_code == 200
    a.post("/admin/logout")
    assert stolen.get("/admin/", follow_redirects=False).status_code in (302, 401, 403)
    assert a.get("/admin/", follow_redirects=False).status_code in (302, 401, 403)


def test_logout_twice_is_harmless(app, data):
    c = login(app.test_client(), "alice")
    c.post("/account/logout")
    assert c.post("/account/logout", follow_redirects=False).status_code == 302   # not logged in -> login redirect, no error


def test_logging_back_in_after_logout_works_and_uses_a_new_session(app, data):
    c = login(app.test_client(), "alice")
    first = cookie_value(c)
    c.post("/account/logout")
    login(c, "alice")
    assert logged_in(c) and cookie_value(c) != first
    assert len(sessions_for(app, "alice")) == 2


# ---------------------------------------------------------------- forged / unknown / expired sessions
def test_a_session_without_a_registered_id_is_refused(app, data):
    c = login(app.test_client(), "alice")
    with c.session_transaction() as s:
        s.pop("sid")
    assert not logged_in(c)


@pytest.mark.parametrize("sid", ["", "x" * 32, "0" * 31, "0" * 33, 123, None])
def test_a_forged_session_id_is_refused(app, data, sid):
    c = login(app.test_client(), "alice")
    with c.session_transaction() as s:
        s["sid"] = sid
    assert not logged_in(c)


def test_another_users_session_id_cannot_be_borrowed(app, data):
    alice = login(app.test_client(), "alice")
    bob = login(app.test_client(), "bob")
    with bob.session_transaction() as s, alice.session_transaction() as a:
        s["sid"] = a["sid"]
    assert not logged_in(bob), "sid belongs to alice; bob's cookie must not become alice's session or stay bob's"


def test_a_session_older_than_the_maximum_age_is_refused(app, data):
    c = login(app.test_client(), "alice")
    with app.app_context():
        for r in AuthSession.query.all():
            r.created_at = datetime.utcnow() - AUTH_SESSION_MAX_AGE - timedelta(minutes=1)
        db.session.commit()
    assert not logged_in(c)


def test_old_sessions_are_pruned_at_login(app, data):
    login(app.test_client(), "alice")
    with app.app_context():
        for r in AuthSession.query.all():
            r.created_at = datetime.utcnow() - AUTH_SESSION_MAX_AGE - timedelta(days=1)
        db.session.commit()
    login(app.test_client(), "bob")
    with app.app_context():
        assert AuthSession.query.filter_by(user_id=User.query.filter_by(username="alice").one().id).count() == 0


# ---------------------------------------------------------------- credential changes end every session
def test_customer_password_reset_ends_all_sessions(app, data, outbox):
    from .conftest import token_from

    one = login(app.test_client(), "alice"); two = login(app.test_client(), "alice")
    anon = app.test_client()
    anon.post("/account/forgot-password", data={"email": "alice@example.com"})
    tok = token_from(outbox[-1], "reset-password")
    r = anon.post(f"/account/reset-password/{tok}", data={"password": "BrandNew#123", "confirm_password": "BrandNew#123"})
    assert r.status_code == 302
    assert not logged_in(one) and not logged_in(two)
    assert login(app.test_client(), "alice", "BrandNew#123") is not None


def test_admin_password_reset_signs_the_target_admin_out(app, data):
    with app.app_context():
        u = User(username="second", email="second@example.com", is_admin=True, is_active=True)
        u.set_password("OldAdminPw#1"); db.session.add(u); db.session.commit(); uid = u.id
    second = login_admin(app.test_client(), "second", "OldAdminPw#1")
    stolen = clone(app, second)
    assert second.get("/admin/").status_code == 200 and stolen.get("/admin/").status_code == 200
    boss = login_admin(app.test_client())
    r = boss.post(f"/admin/users/{uid}/reset-password", data={"password": "NewAdminPw#2", "confirm_password": "NewAdminPw#2"})
    assert r.status_code == 302
    for c in (second, stolen):
        assert c.get("/admin/", follow_redirects=False).status_code in (302, 401, 403), "old sessions of the reset admin are dead"
    assert boss.get("/admin/").status_code == 200, "the admin who did the reset keeps their own session"
    again = login_admin(app.test_client(), "second", "NewAdminPw#2")
    assert again.get("/admin/").status_code == 200


def test_resetting_one_admins_password_does_not_affect_other_admins(app, data):
    with app.app_context():
        for name in ("second", "third"):
            u = User(username=name, email=f"{name}@example.com", is_admin=True, is_active=True)
            u.set_password("AdminPw#12345"); db.session.add(u)
        db.session.commit(); uid = User.query.filter_by(username="second").one().id
    third = login_admin(app.test_client(), "third", "AdminPw#12345")
    boss = login_admin(app.test_client())
    boss.post(f"/admin/users/{uid}/reset-password", data={"password": "NewAdminPw#2", "confirm_password": "NewAdminPw#2"})
    assert third.get("/admin/").status_code == 200


def test_deactivating_an_admin_still_cuts_a_live_session_immediately(app, data):
    with app.app_context():
        u = User(username="second", email="second@example.com", is_admin=True, is_active=True)
        u.set_password("AdminPw#12345"); db.session.add(u); db.session.commit(); uid = u.id
    second = login_admin(app.test_client(), "second", "AdminPw#12345")
    boss = login_admin(app.test_client())
    boss.post(f"/admin/users/{uid}/toggle-active")
    assert second.get("/admin/", follow_redirects=False).status_code in (302, 401, 403)


def test_deleting_a_user_removes_their_sessions(app, data):
    from sqlalchemy import text
    login(app.test_client(), "bob")
    with app.app_context():
        uid = User.query.filter_by(username="bob").one().id
        db.session.execute(text("DELETE FROM users WHERE id = :i"), {"i": uid}); db.session.commit()
        if db.engine.dialect.name == "postgresql":                       # SQLite does not enforce FKs by default
            assert AuthSession.query.filter_by(user_id=uid).count() == 0
