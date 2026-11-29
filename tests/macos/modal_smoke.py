"""Live modal-window/sheet acceptance with an owned native fixture.

Run on a Mac from a process with Accessibility access. This sends real native
input to the synthetic fixture; it does not inspect or alter another app.
"""

import argparse
import json
import select
import subprocess
import time
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--helper", type=Path, required=True)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    checks = []
    helper = subprocess.Popen(
        [str(args.helper)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    fixture = subprocess.Popen([str(args.fixture)])
    serial = 0

    def call(method, **params):
        nonlocal serial
        serial += 1
        helper.stdin.write(json.dumps({"id": str(serial), "method": method, **params}) + "\n")
        helper.stdin.flush()
        if not select.select([helper.stdout], [], [], 15)[0]:
            raise RuntimeError("Native modal fixture request timed out")
        reply = json.loads(helper.stdout.readline())
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return reply["result"]

    def nodes(node):
        yield node
        for child in node.get("children", []):
            yield from nodes(child)

    def observe(target):
        return call("observe", target=target, params={"screenshot": False})["accessibility"]

    def field(target, identifier):
        return next(n for n in nodes(observe(target)) if n.get("identifier") == identifier)

    def targets():
        return [t for t in call("targets") if t["pid"] == fixture.pid and t.get("onscreen")]

    def wait_for(predicate):
        end = time.monotonic() + 15
        while time.monotonic() < end:
            result = predicate()
            if result:
                return result
            time.sleep(0.2)
        raise AssertionError("The owned modal fixture did not reach the expected state")

    def idle(target):
        # A person using the Mac takes precedence. A fresh fixture observation
        # follows the wait; no stored coordinates are blindly replayed.
        wait_for(lambda: call("activity", target=target)["desktop_idle_seconds"] >= 3)
        observe(target)

    def action(target, name, params):
        idle(target)
        return call("action", target=target, action=name, params=params)

    try:
        panel = wait_for(
            lambda: next((t for t in targets() if observe(t).get("title") == "Amplifier Reach Modal Fixture"), None)
        )
        checks.append("modal_panel_discovered")
        action(panel, "type", {"text": "modal"})
        assert field(panel, "reach-modal-input")["value"] == "modal"
        checks.append("modal_panel_native_keyboard_readback")
        button = next(n for n in nodes(observe(panel)) if n.get("identifier") == "reach-open-sheet")
        call(
            "action", target=panel, action="accessibility", params={"ref": button["ref"], "action": "AXPress"}
        )
        sheet = wait_for(
            lambda: next(
                (t for t in targets() if t["id"] != panel["id"] and observe(t).get("role") == "AXSheet"), None
            )
        )
        checks.append("attached_sheet_has_distinct_target")
        try:
            action(panel, "type", {"text": "wrong"})
        except RuntimeError as error:
            assert "focus" in str(error).lower(), str(error)
        else:
            raise AssertionError("Parent input must not be redirected to its active sheet")
        assert field(panel, "reach-modal-input")["value"] == "modal"
        assert field(sheet, "reach-sheet-input").get("value", "") == ""
        checks.append("parent_input_rejected_while_sheet_owns_focus")
        action(sheet, "type", {"text": "sheet"})
        assert field(sheet, "reach-sheet-input")["value"] == "sheet"
        checks.append("selected_sheet_native_keyboard_readback")
        try:
            call("action", target={**sheet, "pid": fixture.pid + 1}, action="type", params={"text": "wrong"})
        except RuntimeError as error:
            assert "process identity" in str(error), str(error)
        else:
            raise AssertionError("Changed process identity must be rejected")
        assert field(sheet, "reach-sheet-input")["value"] == "sheet"
        checks.append("wrong_process_rejected_without_input")
    finally:
        try:
            call("release_inputs")
        finally:
            helper.stdin.close()
            helper.wait(timeout=5)
            fixture.terminate()
            fixture.wait(timeout=5)
            args.output.write_text(
                json.dumps({"checks": checks, "passed": len(checks) == 6}, indent=2) + "\n"
            )
    print(json.dumps({"passed": True, "checks": checks}))


if __name__ == "__main__":
    main()
