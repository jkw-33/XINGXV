"""Run explicitly against an isolated local Compose instance. Creates synthetic users."""

import secrets
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack

import httpx


def check(port: int) -> None:
    origin = f"http://127.0.0.1:{port}"
    headers = {"Origin": origin, "X-XINGXV-Request": "1"}
    with ExitStack() as stack:
        def browser():
            return stack.enter_context(httpx.Client(
                base_url=origin + "/api/v1/", headers=headers, trust_env=False, timeout=10,
            ))

        alice, bob, other = browser(), browser(), browser()
        assert alice.get("health").json() == {"status": "ok"}
        assert alice.get("model/config").status_code == 401
        assert alice.get("spaces").status_code == 401
        data = {"login_name": "test-" + secrets.token_hex(6), "password": secrets.token_urlsafe(16)}
        cross = alice.post("auth/register", headers={"Origin": "https://invalid.example"}, json=data)
        assert cross.status_code == 403
        assert alice.post("auth/register", json=data).status_code == 201
        assert other.post("auth/login", json=data).status_code == 200
        first = alice.get("me").json()["user"]
        assert first == other.get("me").json()["user"]
        assert "password_hash" not in first
        second = dict(data, login_name="test-" + secrets.token_hex(6))
        assert bob.post("auth/register", json=second).status_code == 201
        assert bob.get("me", params={"user_id": first["user_id"]}).json()["user"]["login_name"] == second["login_name"]
        assert bob.patch("me", json={"user_id": first["user_id"], "login_name": "changed"}).status_code == 422
        assert bob.patch("me", json={"login_name": data["login_name"]}).status_code == 409
        assert alice.get("me").json()["user"] == first
        assert alice.get("spaces").json() == bob.get("spaces").json()
        campus = alice.get("spaces/campus").json()
        assert campus == bob.get("spaces/campus").json()
        ref = {"space_id": "campus", "snapshot_id": campus["snapshot_id"]}
        path = "spaces/campus/snapshots/" + ref["snapshot_id"]
        package = alice.get(path).json()
        assert package == bob.get(path).json()
        assert package["package_sha256"] == campus["package_sha256"]
        assert alice.get(path.replace("campus", "unknown")).status_code == 404
        matches = bob.get("places", params={**ref, "q": "食堂"}).json()
        assert len(matches["items"]) == 3
        assert matches["snapshot_id"] == ref["snapshot_id"]
        assert matches["access"]["source"] == "machine_fixture"
        assert alice.get("places", params={**ref, "q": "主教"}).json()["items"][0]["name"] == "主教学楼"
        assert alice.get("model/config").json()["configured"] is False
        # Two active sessions submit different replacements for the same old password.
        passwords = [secrets.token_urlsafe(16), secrets.token_urlsafe(16)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            changes = [
                pool.submit(client.post, "me/password", json={
                    "old_password": data["password"], "new_password": replacement,
                })
                for client, replacement in zip((alice, other), passwords)
            ]
        statuses = [job.result().status_code for job in changes]
        assert sorted(statuses) == [204, 401], statuses
        new_password = passwords[statuses.index(204)]
        assert alice.get("me").status_code == 401
        assert other.get("me").status_code == 401
        assert alice.post("auth/login", json=data).status_code == 401
        assert alice.post("auth/login", json=dict(data, password=new_password)).status_code == 200
        assert bob.get("me").status_code == 200
        for client in (alice, bob):
            assert client.post("auth/logout").status_code == 204
            assert client.get("me").status_code == 401
        assert alice.get(path).status_code == 401
        assert alice.get("places", params=ref).status_code == 401
        print("PASS: same-origin, account isolation, shared campus, password rotation, logout")


if __name__ == "__main__":
    check(int(sys.argv[1]))
