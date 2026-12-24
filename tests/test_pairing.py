"""The iPhone app pairs itself (server.pair_start / pair_claim): a one-time code for a device token."""
import pytest
from starlette.testclient import TestClient

import accounts
import server  # at import: it mounts ./assets, and each test runs in its own empty folder


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(accounts, "_shared", None)
    monkeypatch.setattr(server, "_pair_codes", {})
    return TestClient(server.app), server, accounts


def test_a_code_becomes_one_device_token_once(client):
    c, server, accounts = client
    server._pair_codes["k" * 32] = ("owner", __import__("time").monotonic() + 60)
    got = c.post("/api/pair/claim", json={"code": "k" * 32})
    assert got.status_code == 200 and got.json()["user"]["id"] == "owner"
    token = got.json()["token"]
    assert accounts.shared().device_user(token)["id"] == "owner"
    assert c.post("/api/pair/claim", json={"code": "k" * 32}).status_code == 404  # single use
    assert c.get("/api/music/now", headers={"Authorization": f"Bearer {token}"}).status_code != 401


def test_expired_or_unknown_codes_are_refused_alike(client):
    c, server, _ = client
    server._pair_codes["e" * 32] = ("owner", __import__("time").monotonic() - 1)
    for code in ("e" * 32, "nope" * 8):
        r = c.post("/api/pair/claim", json={"code": code})
        assert r.status_code == 404 and "Pair again" in r.json()["detail"]


def test_starting_needs_the_owner_signed_in(client):
    c, _, _ = client
    assert c.post("/api/pair/start").status_code == 401
