"""In-place link management, web UI access controls, and agent self-service."""

import json
import os

import pytest
from amplifier_reach.cli import main
from amplifier_reach.client import AmplifierReach
from amplifier_reach.engine import Engine
from amplifier_reach.errors import AmplifierReachError
from amplifier_reach.mcp_server import dispatch as mcp_dispatch
from amplifier_reach.state import Store
from playwright.async_api import expect
from test_caller_setup import endpoint
from test_dashboard import HighDpiNative
from test_dashboard_settings import dashboard


def test_store_update_link_and_self_service_setting(tmp_path):
    store = Store(tmp_path)
    link = store.create_link("Soren", mode="browser-only")
    assert store.get_link(link["link_id"])["access_mode"] == "browser-only"
    assert store.self_service_access() is False

    updated = store.update_link(link["link_id"], mode="full-computer", name="  Soren   Prime ")
    assert updated["id"] == link["link_id"]
    assert updated["access_mode"] == "full-computer"
    assert updated["name"] == "Soren Prime"
    # Existing token continues authenticating the same link without re-pairing.
    assert store.authenticate(link["token"]) == link["link_id"]
    assert store.link_mode(link["link_id"]) == "full-computer"

    assert store.set_self_service_access(True) is True
    assert store.self_service_access() is True

    with pytest.raises(AmplifierReachError) as missing:
        store.update_link("does-not-exist", mode="full-computer")
    assert missing.value.code == "not_found"

    with pytest.raises(AmplifierReachError) as empty:
        store.update_link(link["link_id"])
    assert empty.value.code == "invalid_request"

    with pytest.raises(AmplifierReachError) as bad_mode:
        store.update_link(link["link_id"], mode="root")
    assert bad_mode.value.code == "invalid_access_mode"

    with pytest.raises(AmplifierReachError) as bad_bool:
        store.set_self_service_access("yes")
    assert bad_bool.value.code == "invalid_request"


def test_links_self_update_create_and_self_service_policy(tmp_path):
    engine = Engine(tmp_path, HighDpiNative())
    try:
        admin_link = engine.store.create_link("Admin", mode="full-computer")
        soren_link = engine.store.create_link("Soren", mode="browser-only")
        observer_link = engine.store.create_link("Observer", mode="observe-only")

        admin = engine.for_link(admin_link["link_id"])
        soren = engine.for_link(soren_link["link_id"])
        observer = engine.for_link(observer_link["link_id"])

        # Every authenticated link can inspect itself, including observe-only.
        assert observer.call("links.self")["id"] == observer_link["link_id"]
        assert observer.call("links.self")["access_mode"] == "observe-only"
        assert observer.call("links.self")["self_service"] is False
        assert soren.call("links.self")["name"] == "Soren"

        # Default (self_service=False): restricted links cannot raise their own access or touch other links.
        with pytest.raises(AmplifierReachError) as denied:
            soren.call("links.update", {"access_mode": "full-computer"})
        assert denied.value.code == "access_denied"
        assert "self-service" in str(denied.value).lower()

        with pytest.raises(AmplifierReachError) as denied_other:
            soren.call("links.update", {"link_id": observer_link["link_id"], "name": "Hijacked"})
        assert denied_other.value.code == "access_denied"

        with pytest.raises(AmplifierReachError) as denied_obs:
            observer.call("links.update", {"access_mode": "browser-only"})
        assert denied_obs.value.code == "access_denied"

        with pytest.raises(AmplifierReachError) as denied_settings:
            soren.call("links.settings", {"self_service": True})
        assert denied_settings.value.code == "access_denied"

        with pytest.raises(AmplifierReachError) as denied_create:
            soren.call("links.create", {"name": "Sneaky", "access_mode": "full-computer"})
        assert denied_create.value.code == "access_denied"

        # Browser-only can still rename itself or narrow to observe-only even when self_service is off.
        renamed = soren.call("links.update", {"name": "Soren Browser"})
        assert renamed["name"] == "Soren Browser"
        assert renamed["access_mode"] == "browser-only"

        # Full-computer admin can update any link in place, taking immediate effect.
        upgraded = admin.call("links.update", {"link_id": soren_link["link_id"], "access_mode": "full-computer"})
        assert upgraded["access_mode"] == "full-computer"
        assert soren.call("system.info")["access_mode"] == "full-computer"
        assert soren.call("desktop.targets")  # Immediately works without re-pairing!

        # Full-computer caller can create a new link via links.create (also over MCP).
        created = soren.call("links.create", {"name": "CLU", "access_mode": "browser-only"})
        assert created["name"] == "CLU" and created["access_mode"] == "browser-only" and created["token"]
        clu = engine.for_link(created["link_id"])
        assert clu.call("system.info")["access_mode"] == "browser-only"

        # Enable self-service: now even restricted links (browser-only & observe-only) can change their own access.
        assert admin.call("links.settings") == {"self_service": False}
        assert admin.call("links.settings", {"self_service": True}) == {"self_service": True}
        assert clu.call("links.self")["self_service"] is True

        # Still cannot update ANOTHER link until full-computer.
        with pytest.raises(AmplifierReachError) as still_isolated:
            clu.call("links.update", {"link_id": observer_link["link_id"], "access_mode": "full-computer"})
        assert still_isolated.value.code == "access_denied"

        # CLU self-upgrades to full-computer and renames itself in place!
        clu_upgraded = clu.call("links.update", {"access_mode": "full-computer", "name": "CLU Full"})
        assert clu_upgraded["access_mode"] == "full-computer"
        assert clu_upgraded["name"] == "CLU Full"
        assert clu.call("system.info")["access_mode"] == "full-computer"
        assert clu.call("desktop.targets")

        # Observe-only link can also self-serve when self_service is enabled.
        obs_upgraded = observer.call("links.update", {"access_mode": "full-computer"})
        assert obs_upgraded["access_mode"] == "full-computer"
        assert observer.call("system.info")["access_mode"] == "full-computer"
    finally:
        engine.close()


def test_mcp_and_cli_links_self_service_and_private_creation(tmp_path, capsys):
    with endpoint(tmp_path) as (engine, local, client):
        (tmp_path / "local-connection.json").write_text(json.dumps({**local, "url": client.url}))
        state = ["--state-dir", str(tmp_path)]

        # Create a browser-only link via CLI `links create --output-file` (no token on stdout).
        clu_file = tmp_path / "clu-link.json"
        assert main([
            *state, "--local", "links", "create",
            "--name", "CLU", "--access-mode", "browser-only", "--output-file", str(clu_file),
        ]) == 0
        created_out = json.loads(capsys.readouterr().out)
        assert created_out["status"] == "linked"
        assert created_out["access_mode"] == "browser-only"
        assert "token" not in created_out
        if os.name != "nt":
            assert clu_file.stat().st_mode & 0o777 == 0o600

        # Enable self-service via CLI `links settings --self-service`.
        assert main([*state, "--local", "links", "settings", "--self-service"]) == 0
        assert json.loads(capsys.readouterr().out) == {"self_service": True}

        # CLU inspects itself and upgrades itself via CLI `--connection-file ... links update`.
        assert main(["--connection-file", str(clu_file), "links", "self"]) == 0
        self_info = json.loads(capsys.readouterr().out)
        assert self_info["id"] == created_out["link_id"]
        assert self_info["access_mode"] == "browser-only"
        assert self_info["self_service"] is True

        assert main(["--connection-file", str(clu_file), "links", "update", "--access-mode", "full-computer"]) == 0
        updated_out = json.loads(capsys.readouterr().out)
        assert updated_out["access_mode"] == "full-computer"
        # Connection file cached access_mode is kept in sync automatically.
        assert json.loads(clu_file.read_text())["access_mode"] == "full-computer"
        assert engine.store.link_mode(created_out["link_id"]) == "full-computer"

        # MCP exposes the new methods and lets an agent call links.self and links.update.
        clu_client = AmplifierReach.from_connection_file(clu_file, state_dir=tmp_path)
        methods_reply = mcp_dispatch(clu_client, {
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "amplifier_reach_methods", "arguments": {}},
        })
        method_names = {m["method"] for m in json.loads(methods_reply["result"]["content"][0]["text"])["methods"]}
        assert {"links.self", "links.update", "links.create", "links.settings"} <= method_names

        update_reply = mcp_dispatch(clu_client, {
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {
                "name": "amplifier_reach_call",
                "arguments": {"method": "links.update", "params": {"name": "CLU MCP"}},
            },
        })
        assert not update_reply["result"].get("isError")
        assert json.loads(update_reply["result"]["content"][0]["text"])["name"] == "CLU MCP"

        # Revoke via CLI `links revoke`.
        assert main([*state, "--local", "links", "revoke", "--link-id", created_out["link_id"]]) == 0
        assert json.loads(capsys.readouterr().out)["revoked"] is True


@pytest.mark.asyncio
async def test_dashboard_changes_assistant_access_in_place_and_toggles_self_service(tmp_path):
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
        await soren_select.select_option("full-computer")
        await expect(page.locator("#assistantsNote")).to_have_text("Soren updated to full access.")
        await expect(soren_row.locator("small")).to_contain_text("Full access")
        assert engine.store.link_mode(soren["link_id"]) == "full-computer"
        assert soren_engine.call("desktop.targets")  # Immediate live effect on existing token!

        # Change CLU to browser-only in the web UI.
        clu_row = page.locator("#links .link-row").filter(has_text="CLU")
        clu_select = clu_row.get_by_label("Access for CLU")
        await expect(clu_select).to_have_value("observe-only")
        await clu_select.select_option("browser-only")
        await expect(page.locator("#assistantsNote")).to_have_text("CLU updated to browser only.")
        await expect(clu_row.locator("small")).to_contain_text("Browser only")
        assert engine.store.link_mode(clu["link_id"]) == "browser-only"

        # Toggle self-service ON in the web UI; verify persistence across reload and live self-upgrade by CLU.
        checkbox = page.locator("#selfServiceAccess")
        await expect(checkbox).to_be_visible()
        await expect(checkbox).not_to_be_checked()
        await checkbox.check()
        await expect(page.locator("#assistantsNote")).to_contain_text("change their own access mode")
        assert engine.store.self_service_access() is True

        await page.reload()
        await expect(page.locator("#selfServiceAccess")).to_be_checked()
        await expect(page.locator("#links .link-row").filter(has_text="Soren").get_by_label("Access for Soren")).to_have_value("full-computer")

        # Now CLU (currently browser-only) can self-serve upgrading itself to full-computer!
        clu_engine.call("links.update", {"access_mode": "full-computer"})
        assert clu_engine.call("system.info")["access_mode"] == "full-computer"
        assert clu_engine.call("desktop.targets")
