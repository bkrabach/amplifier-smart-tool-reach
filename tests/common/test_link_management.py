"""In-place link management, web UI access controls, and agent self-service."""

import json
import os
import sqlite3

import httpx
import pytest
from amplifier_reach.cli import main
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.server import local_connection
from amplifier_reach.state import Store
from playwright.async_api import expect
from test_caller_setup import endpoint
from test_dashboard import HighDpiNative
from test_dashboard_settings import dashboard


def test_store_update_link_validation_and_local_protection(tmp_path):
    store = Store(tmp_path)
    link = store.create_link("Soren", mode="browser-only")
    assert store.get_link(link["link_id"])["access_mode"] == "browser-only"
    assert store.self_service_access() is False

    updated = store.update_link(link["link_id"], mode="full-computer", name="  Soren   Prime ")
    assert updated["id"] == link["link_id"]
    assert updated["access_mode"] == "full-computer"
    assert updated["name"] == "Soren Prime"
    assert updated["local"] is False
    # Existing token continues authenticating the same link without re-pairing.
    assert store.authenticate(link["token"]) == link["link_id"]
    assert store.link_mode(link["link_id"]) == "full-computer"

    assert store.set_self_service_access(True) is True
    assert store.self_service_access() is True

    # Strict type and reserved-name validation.
    for bad_name in ({"a": 1}, 123, "", "   ", "This device", "  this   DEVICE "):
        with pytest.raises(AmplifierReachError) as bad:
            store.update_link(link["link_id"], name=bad_name)
        assert bad.value.code == "invalid_request"

    for bad_mode in ("root", ["full-computer"], {"mode": "full-computer"}, 1):
        with pytest.raises(AmplifierReachError) as bad:
            store.update_link(link["link_id"], mode=bad_mode)
        assert bad.value.code == "invalid_access_mode"

    with pytest.raises(AmplifierReachError) as missing:
        store.update_link("does-not-exist", mode="full-computer")
    assert missing.value.code == "not_found"

    with pytest.raises(AmplifierReachError) as empty:
        store.update_link(link["link_id"])
    assert empty.value.code == "invalid_request"

    with pytest.raises(AmplifierReachError) as bad_bool:
        store.set_self_service_access("yes")
    assert bad_bool.value.code == "invalid_request"

    # Atomic self-policy enforcement inside the SQLite transaction catches a concurrent narrow.
    store.set_self_service_access(False)
    store.update_link(link["link_id"], mode="observe-only")
    with pytest.raises(AmplifierReachError) as atomic_denied:
        store.update_link(link["link_id"], mode="browser-only", enforce_self_policy=True)
    assert atomic_denied.value.code == "access_denied"
    assert store.link_mode(link["link_id"]) == "observe-only"


def test_local_management_link_identity_protection_and_recovery(tmp_path):
    engine = Engine(tmp_path, HighDpiNative())
    try:
        local = local_connection(engine, "http://127.0.0.1:7331", None)
        local_id = local["link_id"]
        assert engine.store.local_link_id() == local_id

        admin_link = engine.store.create_link("Admin", mode="full-computer")
        admin = engine.for_link(admin_link["link_id"])
        local_caller = engine.for_link(local_id)

        listed = {row["id"]: row for row in admin.call("links.list")}
        assert listed[local_id]["local"] is True
        assert listed[admin_link["link_id"]]["local"] is False

        # Neither another full-computer link nor the local link itself can modify or revoke the local link.
        for caller in (admin, local_caller):
            with pytest.raises(AmplifierReachError) as denied_update:
                caller.call("links.update", {"link_id": local_id, "access_mode": "browser-only"})
            assert denied_update.value.code == "access_denied"

            with pytest.raises(AmplifierReachError) as denied_revoke:
                caller.call("links.revoke", {"link_id": local_id})
            assert denied_revoke.value.code == "access_denied"

        # Reserved name cannot be used across pairing, enrollment, or rename paths.
        with pytest.raises(AmplifierReachError) as reserved_create:
            engine.store.create_link("This device")
        assert reserved_create.value.code == "invalid_request"

        code = engine.store.new_pairing_code(mode="browser-only")
        with pytest.raises(AmplifierReachError) as reserved_pair:
            engine.store.pair(code, "This device")
        assert reserved_pair.value.code == "invalid_request"

        with pytest.raises(AmplifierReachError) as reserved_rename:
            admin.call("links.update", {"link_id": admin_link["link_id"], "name": "This device"})
        assert reserved_rename.value.code == "invalid_request"

        # If the local link were ever narrowed out-of-band in SQLite, local_connection restores full-computer.
        with engine.store.connect() as db:
            db.execute("UPDATE links SET access_mode='browser-only' WHERE id=?", (local_id,))
        assert engine.store.link_mode(local_id) == "browser-only"
        restored = local_connection(engine, "http://127.0.0.1:7331", None)
        assert restored["link_id"] == local_id
        assert engine.store.link_mode(local_id) == "full-computer"
    finally:
        engine.close()


def test_batch_refuses_link_mutations_and_call_never_exposes_durable_tokens(tmp_path):
    engine = Engine(tmp_path, HighDpiNative())
    try:
        target = engine.store.create_link("Soren", mode="browser-only")
        for method, params in (
            ("links.update", {"link_id": target["link_id"], "access_mode": "full-computer"}),
            ("links.settings", {"self_service": True}),
            ("links.revoke", {"link_id": target["link_id"]}),
        ):
            with pytest.raises(AmplifierReachError) as refused:
                engine.call("operations.batch", {"steps": [{"method": method, "params": params}]})
            assert refused.value.code == "invalid_request"

        # Ordinary /call does not expose a token-emitting links.create method; private enrollment goes via POST /links or CLI --output-file.
        with pytest.raises(AmplifierReachError) as unknown:
            engine.call("links.create", {"name": "Direct", "access_mode": "browser-only"})
        assert unknown.value.code == "unknown_method"

        conn = sqlite3.connect(tmp_path / "reach.sqlite3")
        rows = conn.execute("SELECT result FROM operations").fetchall()
        conn.close()
        assert rows == []
    finally:
        engine.close()


def test_http_call_and_http_mcp_authorization_matrix_and_self_service(tmp_path):
    with endpoint(tmp_path) as (engine, local, client):
        engine.backend = HighDpiNative()
        url = client.url
        soren_link = engine.store.create_link("Soren", mode="browser-only")
        observer_link = engine.store.create_link("Observer", mode="observe-only")

        def mcp_call(token, method, params=None):
            with httpx.Client(base_url=url, trust_env=False) as http:
                r = http.post(
                    "/mcp",
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "application/json, text/event-stream",
                    },
                    json={
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "tools/call",
                        "params": {
                            "name": "amplifier_reach_call",
                            "arguments": {"method": method, "params": params or {}},
                        },
                    },
                )
                assert r.status_code == 200
                body = r.json()["result"]
                return body.get("isError", False), json.loads(body["content"][0]["text"])

        def http_call(token, method, params=None):
            with httpx.Client(base_url=url, trust_env=False) as http:
                r = http.post(
                    "/call",
                    headers={"Authorization": "Bearer " + token},
                    json={"method": method, "params": params or {}},
                )
                return r.status_code, r.json()

        # Every mode can inspect itself over HTTP /call and HTTP /mcp.
        for tok, expected_id, expected_mode in (
            (observer_link["token"], observer_link["link_id"], "observe-only"),
            (soren_link["token"], soren_link["link_id"], "browser-only"),
            (local["token"], local["link_id"], "full-computer"),
        ):
            err, data = mcp_call(tok, "links.self")
            assert not err and data["id"] == expected_id and data["access_mode"] == expected_mode
            assert data["self_service"] is False

        # Self-service OFF: restricted links cannot raise themselves, touch other links, change settings, or revoke.
        for method, params in (
            ("links.update", {"access_mode": "full-computer"}),
            ("links.update", {"link_id": observer_link["link_id"], "name": "Hijacked"}),
            ("links.settings", {"self_service": True}),
            ("links.revoke", {"link_id": observer_link["link_id"]}),
        ):
            err, data = mcp_call(soren_link["token"], method, params)
            assert err and data["error"]["code"] == "access_denied"
            code, body = http_call(soren_link["token"], method, params)
            assert code == 403 and body["error"]["code"] == "access_denied"

        # Verify HTTP /links and /pair also reject the reserved name "This device".
        with httpx.Client(base_url=url, trust_env=False) as http:
            res = http.post(
                "/links",
                headers={"Authorization": "Bearer " + local["token"]},
                json={"name": "This device", "access_mode": "browser-only"},
            )
            assert res.status_code == 409 and res.json()["error"]["code"] == "invalid_request"
            pair_code = engine.store.new_pairing_code(mode="browser-only")
            res_pair = http.post("/pair", json={"code": pair_code, "name": "This device"})
            assert res_pair.status_code == 409 and res_pair.json()["error"]["code"] == "invalid_request"

        err, data = mcp_call(observer_link["token"], "links.update", {"access_mode": "browser-only"})
        assert err and data["error"]["code"] == "access_denied"

        # Self-service OFF: browser-only can still rename itself and narrow to observe-only.
        err, renamed = mcp_call(soren_link["token"], "links.update", {"name": "Soren Browser"})
        assert not err and renamed["name"] == "Soren Browser"
        err, narrowed = mcp_call(soren_link["token"], "links.update", {"access_mode": "observe-only"})
        assert not err and narrowed["access_mode"] == "observe-only"
        # Downgrade takes immediate effect on the next call (browser.open now refused).
        code, body = http_call(soren_link["token"], "browser.open", {"url": "https://example.com"})
        assert code == 403 and body["error"]["code"] == "access_denied"

        # Admin upgrades Soren in place; desktop.targets works immediately on the same token.
        code, upgraded = http_call(
            local["token"], "links.update", {"link_id": soren_link["link_id"], "access_mode": "full-computer"}
        )
        assert code == 200 and upgraded["access_mode"] == "full-computer"
        err, targets = mcp_call(soren_link["token"], "desktop.targets")
        assert not err and isinstance(targets, list)

        # Admin downgrades Soren back to browser-only; desktop.targets is immediately denied again.
        code, downgraded = http_call(
            local["token"], "links.update", {"link_id": soren_link["link_id"], "access_mode": "browser-only"}
        )
        assert code == 200 and downgraded["access_mode"] == "browser-only"
        err, denied = mcp_call(soren_link["token"], "desktop.targets")
        assert err and denied["error"]["code"] == "access_denied"

        # Enable self-service over HTTP /call; both browser-only and observe-only can now self-upgrade over HTTP /mcp.
        code, settings = http_call(local["token"], "links.settings", {"self_service": True})
        assert code == 200 and settings == {"self_service": True}

        # Still cannot touch OTHER links while restricted.
        err, other_denied = mcp_call(
            soren_link["token"], "links.update", {"link_id": observer_link["link_id"], "access_mode": "full-computer"}
        )
        assert err and other_denied["error"]["code"] == "access_denied"

        err, obs_up = mcp_call(observer_link["token"], "links.update", {"access_mode": "full-computer"})
        assert not err and obs_up["access_mode"] == "full-computer"
        err, obs_targets = mcp_call(observer_link["token"], "desktop.targets")
        assert not err and isinstance(obs_targets, list)

        # Disable self-service again: browser-only Soren can no longer self-upgrade.
        code, settings_off = http_call(local["token"], "links.settings", {"self_service": False})
        assert code == 200 and settings_off == {"self_service": False}
        err, denied_again = mcp_call(soren_link["token"], "links.update", {"access_mode": "full-computer"})
        assert err and denied_again["error"]["code"] == "access_denied"


def test_cli_links_subcommands_validation_and_private_file_creation(tmp_path, capsys, monkeypatch):
    with endpoint(tmp_path) as (engine, local, client):
        engine.backend = HighDpiNative()
        (tmp_path / "local-connection.json").write_text(json.dumps({**local, "url": client.url}))
        state = ["--state-dir", str(tmp_path)]

        # Disallowed flags on subcommands are rejected instead of silently ignored.
        assert main([*state, "--local", "links", "self", "--access-mode", "observe-only"]) != 0
        capsys.readouterr()

        # Default access mode of `links create` is browser-only; token is saved only to 0600 file.
        clu_file = tmp_path / "clu-link.json"
        assert main([*state, "--local", "links", "create", "--name", "CLU", "--output-file", str(clu_file)]) == 0
        created_out = json.loads(capsys.readouterr().out)
        assert created_out["status"] == "linked"
        assert created_out["access_mode"] == "browser-only"
        assert "token" not in created_out
        if os.name != "nt":
            assert clu_file.stat().st_mode & 0o777 == 0o600

        # Existing output file returns clean structured `file_exists` error; missing dir returns `invalid_path`.
        assert main([*state, "--local", "links", "create", "--name", "CLU2", "--output-file", str(clu_file)]) == 1
        exists_err = json.loads(capsys.readouterr().err)["error"]
        assert exists_err["code"] == "file_exists"

        assert main([*state, "--local", "links", "create", "--name", "CLU3", "--output-file", str(tmp_path / "no-such-dir" / "clu.json")]) == 1
        missing_dir_err = json.loads(capsys.readouterr().err)["error"]
        assert missing_dir_err["code"] == "invalid_path"

        # Failed write after enrollment surfaces the created link_id for recovery.
        broken_file = tmp_path / "broken-link.json"
        monkeypatch.setattr("amplifier_reach.client.json.dump", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("disk full")))
        with pytest.raises(AmplifierReachError) as partial:
            client.create_link_file("PartialLink", broken_file)
        assert partial.value.code == "credential_write_failed"
        assert partial.value.details["effect"] == "partial"
        assert partial.value.details["link_id"]
        assert not broken_file.exists()
        monkeypatch.undo()

        # Enable self-service, upgrade CLU via its own connection file, and verify file metadata syncs.
        assert main([*state, "--local", "links", "settings", "--self-service"]) == 0
        assert json.loads(capsys.readouterr().out) == {"self_service": True}
        assert main(["--connection-file", str(clu_file), "links", "update", "--access-mode", "full-computer"]) == 0
        assert json.loads(capsys.readouterr().out)["access_mode"] == "full-computer"
        assert json.loads(clu_file.read_text())["access_mode"] == "full-computer"
        assert engine.store.link_mode(created_out["link_id"]) == "full-computer"

        # Verify protocol feature advertisement.
        info = AmplifierReach.from_connection_file(clu_file, state_dir=tmp_path).call("system.info")
        assert "link-management" in info["protocol"]["features"]

        # Revoke via CLI.
        assert main([*state, "--local", "links", "revoke", "--link-id", created_out["link_id"]]) == 0
        assert json.loads(capsys.readouterr().out)["revoked"] is True


@pytest.mark.asyncio
async def test_dashboard_access_controls_poll_refresh_and_error_separation(tmp_path):
    async with dashboard(tmp_path) as (page, engine, _, _):
        soren = engine.store.create_link("Soren", mode="browser-only")
        clu = engine.store.create_link("CLU", mode="observe-only")
        soren_engine = engine.for_link(soren["link_id"])
        clu_engine = engine.for_link(clu["link_id"])
        await page.reload()

        # Verify Soren starts browser-only and cannot call desktop.targets.
        with pytest.raises(AmplifierReachError) as blocked:
            soren_engine.call("desktop.targets")
        assert blocked.value.code == "access_denied"

        soren_row = page.locator("#links .link-row").filter(has_text="Soren")
        soren_select = soren_row.get_by_label("Access for Soren")
        await expect(soren_select).to_have_value("browser-only")

        # Change Soren to full-computer in the web UI — no disconnect or re-pair!
        await soren_select.focus()
        await soren_select.select_option("full-computer")
        await expect(page.locator("#assistantsNote")).to_have_text("Soren updated to full access.")
        await expect(soren_row.locator("small")).to_contain_text("Full access")
        assert engine.store.link_mode(soren["link_id"]) == "full-computer"
        assert soren_engine.call("desktop.targets")
        # Focus stays on Soren's access control after re-render.
        assert await page.evaluate("document.activeElement?.getAttribute('aria-label')") == "Access for Soren"

        # Toggle self-service ON in the web UI (keeps focus), persist across reload, and let CLU self-upgrade remotely.
        checkbox = page.locator("#selfServiceAccess")
        await expect(checkbox).to_be_visible()
        await expect(checkbox).not_to_be_checked()
        await checkbox.focus()
        await checkbox.check()
        await expect(page.locator("#assistantsNote")).to_contain_text("full computer use")
        assert await page.evaluate("document.activeElement?.id") == "selfServiceAccess"
        assert engine.store.self_service_access() is True

        await page.reload()
        await expect(page.locator("#selfServiceAccess")).to_be_checked()

        # Keep focus on Soren's select while CLU self-upgrades remotely; dashboard reconciles CLU in place without stealing focus!
        soren_select_reloaded = page.locator("#links .link-row").filter(has_text="Soren").get_by_label("Access for Soren")
        await soren_select_reloaded.focus()
        clu_engine.call("links.update", {"access_mode": "full-computer"})
        assert clu_engine.call("desktop.targets")
        clu_row = page.locator("#links .link-row").filter(has_text="CLU")
        await expect(clu_row.get_by_label("Access for CLU")).to_have_value("full-computer", timeout=10000)
        await expect(clu_row.locator("small")).to_contain_text("Full access")
        assert await page.evaluate("document.activeElement?.getAttribute('aria-label')") == "Access for Soren"

        # A legacy non-local link that happens to be named "This device" in SQLite is still visible & manageable when local=false.
        with engine.store.connect() as db:
            db.execute("INSERT INTO links VALUES ('legacy-td', 'This device', 'unusedhash', 0, 'browser-only')")
        legacy_row = page.locator("#links .link-row").filter(has_text="This device")
        await expect(legacy_row).to_have_count(1, timeout=10000)
        await expect(legacy_row.get_by_label("Access for This device")).to_have_value("browser-only")

        # If list refresh fails AFTER links.update succeeds, the new selection is preserved (not reverted).
        fail_next_list = [True]

        async def fail_refresh(route):
            payload = route.request.post_data_json or {}
            if payload.get("method") == "links.list" and fail_next_list[0]:
                fail_next_list[0] = False
                await route.fulfill(
                    status=500,
                    content_type="application/json",
                    body='{"error": {"code": "operation_failed", "message": "temporary refresh failure"}}',
                )
                return
            await route.continue_()

        await page.route("**/call", fail_refresh)
        await clu_row.get_by_label("Access for CLU").select_option("browser-only")
        await expect(clu_row.get_by_label("Access for CLU")).to_have_value("browser-only")
        await expect(page.locator("#assistantsNote")).to_contain_text("could not be refreshed")
        assert engine.store.link_mode(clu["link_id"]) == "browser-only"
