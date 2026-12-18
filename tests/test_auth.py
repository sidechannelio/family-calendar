import time
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import create_app
from tests.conftest import make_settings

TEAM = "family.cloudflareaccess.com"
AUD = "a" * 64
VIA_CF = {"Cf-Ray": "8f1c2d3e4f5a6b7c-EWR", "Cf-Connecting-IP": "203.0.113.9"}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeKeys:
    """Stands in for the team's published keys (PyJWKClient)."""

    def __init__(self, fail=False):
        self.fail = fail

    def get_signing_key_from_jwt(self, token):
        if self.fail:
            raise jwt.PyJWKClientConnectionError("network down")
        return SimpleNamespace(key=KEY.public_key())


def token(key=KEY, alg="RS256", **claims):
    now = int(time.time())
    body = {"aud": [AUD], "iss": f"https://{TEAM}", "iat": now, "exp": now + 3600,
            "email": "parent@example.com", **claims}
    return jwt.encode(body, key, algorithm=alg, headers={"kid": "k1"})


@pytest.fixture
def client(tmp_path):
    settings = make_settings(tmp_path, auth_mode="cloudflare-access",
                             cf_access_team_domain=TEAM, cf_access_aud=AUD)
    with TestClient(create_app(settings)) as c:
        c.app.state.access_verifier.keys = FakeKeys()
        yield c


def via_cf(client, path="/week", tok=None, method="GET"):
    headers = dict(VIA_CF)
    if tok:
        headers["Cf-Access-Jwt-Assertion"] = tok
    return client.request(method, path, headers=headers, follow_redirects=False)


def test_lan_requests_stay_open(client):
    # The kiosk talks to the port directly: no Cloudflare headers, no token needed.
    assert client.get("/week").status_code == 200


def test_tunnel_requests_need_a_token(client, caplog):
    r = via_cf(client)
    assert r.status_code == 403 and "Cloudflare Access" in r.text
    assert via_cf(client, "/household/shopping", method="POST").status_code == 403
    with caplog.at_level("INFO", logger="app.auth"):
        assert via_cf(client, "/week", token()).status_code == 200
        assert via_cf(client, "/week", token()).status_code == 200
    signed_in = [r for r in caplog.records if "signed in" in r.getMessage()]
    assert [r.getMessage() for r in signed_in] == [
        "Cloudflare Access: parent@example.com signed in"]
    assert not any(r.levelname == "WARNING" and "eyJ" in r.getMessage()
                   for r in caplog.records)  # tokens never reach the log


def test_health_and_static_need_no_token(client):
    assert via_cf(client, "/healthz").status_code == 200
    assert via_cf(client, "/static/app.css").status_code == 200


def test_cookie_works_when_the_header_is_missing(client):
    client.cookies.set("CF_Authorization", token())
    assert via_cf(client).status_code == 200


@pytest.mark.parametrize("bad", [
    token(aud=["someone-elses-app"]),
    token(iss="https://other.cloudflareaccess.com"),
    token(exp=int(time.time()) - 3600),
    token(key=OTHER_KEY),  # not signed by the team's key
    jwt.encode({"aud": [AUD], "iss": f"https://{TEAM}"}, None, algorithm="none"),
    "not-a-token",
])
def test_bad_tokens_are_refused(client, bad):
    assert via_cf(client, "/week", bad).status_code == 403


def test_unreachable_keys_fail_closed(client):
    client.app.state.access_verifier.keys = FakeKeys(fail=True)
    assert via_cf(client, "/week", token()).status_code == 503


def test_mode_none_ignores_cloudflare_headers(tmp_path):
    with TestClient(create_app(make_settings(tmp_path))) as c:
        assert via_cf(c).status_code == 200


def test_cloudflare_access_needs_its_settings(tmp_path):
    with pytest.raises(ValidationError, match="CF_ACCESS_AUD"):
        make_settings(tmp_path, auth_mode="cloudflare-access", cf_access_team_domain=TEAM)
    s = make_settings(tmp_path, auth_mode="cloudflare-access", cf_access_aud=AUD,
                      cf_access_team_domain=f"https://{TEAM}/")
    assert s.cf_access_team_domain == TEAM
