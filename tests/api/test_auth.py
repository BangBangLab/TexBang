"""Signing in, password hashing, session lifecycle and throttling."""

import pytest
from starlette.testclient import TestClient

from nexttex import auth
from server import main as server_main
from server.context import reset_context


@pytest.fixture(autouse=True)
def _lab_user(tmp_path):
    """Give every test an isolated TexBang DB with one active user and clean rate limiter."""
    ctx = reset_context(tmp_path / "auth-state")
    ctx.auth.bootstrap_admin("writer@lab.edu", "Lab Writer", "the right one")
    auth._FAILURES.clear()
    yield ctx
    ctx.close()
    reset_context(tmp_path / "auth-state-after")
    auth._FAILURES.clear()


@pytest.fixture
def anon():
    """A client carrying no credentials at all."""
    with TestClient(server_main.app) as client:
        yield client


# --- the password itself ---------------------------------------------------


def test_scrypt_round_trip():
    stored, salt = auth.hash_password("correct horse battery")
    assert auth.verify_password("correct horse battery", stored, salt)
    assert not auth.verify_password("Correct horse battery", stored, salt)
    assert not auth.verify_password("", stored, salt)


def test_no_password_set_verifies_nothing():
    """An empty hash must not verify any guess."""
    assert not auth.verify_password("", "", "")
    assert not auth.verify_password("anything", "", "")


def test_a_salt_is_per_password():
    first, salt_a = auth.hash_password("same")
    second, salt_b = auth.hash_password("same")
    assert salt_a != salt_b and first != second


# --- what an unauthenticated browser gets ----------------------------------


def test_api_without_credentials_is_401(anon):
    assert anon.get("/api/projects").status_code == 401


def test_a_page_without_credentials_gets_the_sign_in_screen(anon):
    response = anon.get("/", headers={"accept": "text/html"})
    assert response.status_code == 401
    assert "TexBang" in response.text
    assert "type=email" in response.text
    assert "type=password" in response.text


def test_login_is_reachable_without_credentials(anon):
    """It has to be: it is how a browser stops being unauthenticated."""
    response = anon.post("/api/login", json={"email": "writer@lab.edu", "password": "x"})
    assert response.status_code == 401
    assert "email" in response.text.lower() or "password" in response.text.lower()


# --- signing in ------------------------------------------------------------


def test_a_wrong_password_is_refused_and_sets_no_cookie(anon):
    response = anon.post(
        "/api/login",
        json={"email": "writer@lab.edu", "password": "the wrong one"},
    )
    assert response.status_code == 401
    assert server_main.COOKIE not in response.cookies


def test_the_right_password_issues_a_per_browser_session(anon, _lab_user):
    response = anon.post(
        "/api/login",
        json={"email": "writer@lab.edu", "password": "the right one"},
    )
    assert response.status_code == 200

    cookie = response.cookies[server_main.COOKIE]
    assert cookie
    sessions = _lab_user.auth.list_user_sessions(
        _lab_user.auth.get_user_by_email("writer@lab.edu").id
    )
    assert len(sessions) == 1
    assert sessions[0]["id"].startswith("ses_")
    assert sessions[0]["id"] != cookie
    assert anon.get("/api/projects").status_code == 200


def test_a_session_is_httponly_so_script_cannot_read_it(anon):
    response = anon.post(
        "/api/login",
        json={"email": "writer@lab.edu", "password": "the right one"},
    )
    header = response.headers["set-cookie"]
    assert "HttpOnly" in header and "SameSite=lax" in header


def test_a_forged_session_is_refused(anon):
    anon.post("/api/login", json={"email": "writer@lab.edu", "password": "the right one"})
    anon.cookies.clear()
    anon.cookies.set(server_main.COOKIE, "not-a-real-session-token")
    assert anon.get("/api/projects").status_code == 401


# --- changing the password -------------------------------------------------


def test_a_short_password_is_refused(anon):
    assert anon.post(
        "/api/login", json={"email": "writer@lab.edu", "password": "the right one"}
    ).status_code == 200
    response = anon.post(
        "/api/auth/password",
        json={"current": "the right one", "password": "short"},
    )
    assert response.status_code == 400


def test_changing_a_password_needs_the_current_one(anon):
    assert anon.post(
        "/api/login", json={"email": "writer@lab.edu", "password": "the right one"}
    ).status_code == 200
    response = anon.post(
        "/api/auth/password",
        json={"password": "the second one", "current": "wrong"},
    )
    assert response.status_code == 403


def test_changing_a_password_signs_other_browsers_out(anon):
    other = TestClient(server_main.app)
    assert other.post(
        "/api/login", json={"email": "writer@lab.edu", "password": "the right one"}
    ).status_code == 200
    assert anon.post(
        "/api/login", json={"email": "writer@lab.edu", "password": "the right one"}
    ).status_code == 200

    changed = anon.post(
        "/api/auth/password",
        json={"password": "the second one", "current": "the right one"},
    )
    assert changed.status_code == 200
    assert anon.get("/api/projects").status_code == 200
    assert other.get("/api/projects").status_code == 401


# --- managing sessions -----------------------------------------------------


def test_sign_out_other_browsers_keeps_this_one(anon):
    other = TestClient(server_main.app)
    other.post("/api/login", json={"email": "writer@lab.edu", "password": "the right one"})
    anon.post("/api/login", json={"email": "writer@lab.edu", "password": "the right one"})

    response = anon.delete("/api/auth/sessions")
    assert response.status_code == 200
    assert anon.get("/api/projects").status_code == 200
    assert other.get("/api/projects").status_code == 401


def test_logout_forgets_this_session(anon):
    anon.post("/api/login", json={"email": "writer@lab.edu", "password": "the right one"})
    assert anon.get("/api/auth").status_code == 200
    assert anon.post("/api/logout").status_code == 200
    assert anon.get("/api/auth").status_code == 401


def test_the_session_list_never_carries_a_usable_credential(anon):
    anon.post("/api/login", json={"email": "writer@lab.edu", "password": "the right one"})

    listed = anon.get("/api/auth").json()
    assert listed["hasPassword"] is True
    row = listed["sessions"][0]
    assert row["current"] is True
    assert row["id"].startswith("ses_")
    assert "hash" not in row
    assert "token" not in row


def test_sessions_are_capped():
    records = [auth.new_session(f"browser {n}")[1] for n in range(auth.MAX_SESSIONS + 5)]
    assert len(auth.prune(records)) == auth.MAX_SESSIONS


def test_an_expired_session_is_not_accepted():
    token, record = auth.new_session()
    record["created"] = record["created"] - auth.SESSION_TTL_SECONDS - 1
    assert auth.find_session([record], token) is None


# --- throttling ------------------------------------------------------------


def test_repeated_failures_start_costing_time():
    assert auth.failure_delay("10.0.0.1") == 0.0
    for _ in range(3):
        auth.note_failure("10.0.0.1")
    assert auth.failure_delay("10.0.0.1") > 0
    auth.note_success("10.0.0.1")
    assert auth.failure_delay("10.0.0.1") == 0.0


def test_the_failure_table_cannot_grow_without_bound():
    for n in range(700):
        auth.note_failure(f"10.1.{n // 256}.{n % 256}")
    assert len(auth._FAILURES) <= 512


# --- browser labels --------------------------------------------------------


@pytest.mark.parametrize("ua, expected", [
    ("Mozilla/5.0 (X11; Linux x86_64) Gecko/20100101 Firefox/128.0", "Firefox on Linux"),
    ("Mozilla/5.0 (Macintosh) AppleWebKit Chrome/120 Safari/537", "Chrome on macOS"),
    ("Mozilla/5.0 (Windows NT 10.0) Edg/120", "Edge on Windows"),
    ("", "A browser"),
])
def test_a_session_row_names_the_browser(ua, expected):
    assert auth.label_for(ua) == expected


# --- what a credential is allowed to contain -------------------------------


@pytest.mark.parametrize("credential", ["é", "café", "éèê", "🔑", "tok\u200ben"])
def test_a_non_ascii_credential_is_refused_rather_than_a_traceback(anon, credential):
    assert anon.get("/", params={"token": credential}).status_code == 401
    assert anon.get("/api/auth", params={"token": credential}).status_code == 401


@pytest.mark.parametrize("supplied", ["é", "🔑", "tok\u200ben", ""])
def test_same_secret_is_false_rather_than_raising(supplied):
    assert auth.same_secret(supplied, "an-ascii-token") is False


def test_same_secret_still_matches_what_it_should():
    assert auth.same_secret("an-ascii-token", "an-ascii-token") is True
    assert auth.same_secret("an-ascii-token", "an-ascii-tokeN") is False


def test_a_non_ascii_password_still_signs_in(anon, _lab_user):
    _lab_user.auth.create_user(
        "french@lab.edu", "Camille", "mot de passe très sûr", role="member"
    )
    assert anon.post(
        "/api/login",
        json={"email": "french@lab.edu", "password": "mot de passe très sûr"},
    ).status_code == 200


# --- the guessing delay counts attempts, not conclusions -------------------


def test_the_delay_counts_an_attempt_before_it_is_spent(anon, _lab_user):
    for _ in range(3):
        anon.post("/api/login", json={"email": "writer@lab.edu", "password": "wrong"})

    bucket = "login:testclient:writer@lab.edu"
    assert _lab_user.auth.limiter.failure_count(bucket) == 3


def test_signing_in_correctly_clears_the_delay(anon, _lab_user):
    anon.post("/api/login", json={"email": "writer@lab.edu", "password": "wrong"})
    assert anon.post(
        "/api/login", json={"email": "writer@lab.edu", "password": "the right one"}
    ).status_code == 200
    bucket = "login:testclient:writer@lab.edu"
    assert _lab_user.auth.limiter.failure_count(bucket) == 0


def test_a_wrong_token_is_counted_like_a_wrong_password(monkeypatch):
    counted: list[str] = []
    monkeypatch.setattr(auth, "note_failure", lambda address: counted.append(address))
    monkeypatch.setattr(auth, "failure_delay", lambda address: 0)

    bare = TestClient(server_main.app)
    answer = bare.get("/api/auth", headers={"authorization": "Bearer tb_agt_not-a-real-token"})

    assert answer.status_code == 401
    assert counted, "a wrong token was not counted against the limiter"


def test_a_stale_cookie_is_not_counted_against_the_writer(monkeypatch):
    counted: list[str] = []
    monkeypatch.setattr(auth, "note_failure", lambda address: counted.append(address))

    bare = TestClient(server_main.app)
    bare.cookies.set(server_main.COOKIE, "a-session-that-is-gone")
    answer = bare.get("/api/auth")

    assert answer.status_code == 401
    assert not counted, "a stale session cookie was counted as a guess"
