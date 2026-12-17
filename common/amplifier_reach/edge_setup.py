"""Put the companion into one Edge profile for the person, through Edge's own extensions page.

Edge has no supported way to add an extension from outside its store without clicks on that
page. Amplifier Reach makes those clicks itself with its ordinary desktop operations: the same
observing and acting, the same yielding to the person and the same Interrupt as any other
work, and no model. How the controls are recognised belongs to the platform's backend (its
``edge_setup`` attribute); this module holds the order of the steps.
"""

from __future__ import annotations

import asyncio
import secrets
import subprocess
import time

EXTENSIONS_PAGE = "edge://extensions"
PAGE_TITLE = "Amplifier Reach is setting up Edge"

# The window this flow opens shows this page first: Edge accepts a file here, not its own pages.
PAGE = """<!doctype html>
<html lang="en">
<meta charset="utf-8">
<title>{title}</title>
<body style="font: 18px system-ui, sans-serif; margin: 12vh auto; max-width: 34em; padding: 0 1.5em">
<h1 style="font-size: 1.4em">Amplifier Reach is setting up this Edge profile</h1>
<p>Please leave the mouse and keyboard alone for a few seconds. This window closes by itself.</p>
<p style="color: #666">If it stays open, setup stopped part of the way and you can close it.</p>
</body>
</html>
""".replace("{title}", PAGE_TITLE)

BY_HAND = (
    "To finish by hand: in that Edge profile open edge://extensions, turn on Developer mode, "
    "choose Load unpacked and select the folder given here."
)
MESSAGES = {
    "unsupported": "Amplifier Reach cannot make Edge's clicks for you on this system yet.",
    "edge_missing": "Microsoft Edge was not found on this computer.",
    "screen_locked": "This computer's screen is locked, so Amplifier Reach cannot use Edge right now. Unlock it and try again.",
    "edge_did_not_open": "Edge did not open a window for that profile.",
    "window_closed": "The Edge window that setup opened was closed before setup finished.",
    "computer_in_use": "The computer was in use, so setup stopped part of the way. Leave the mouse and keyboard alone for a few seconds and try again.",
    "timed_out": "Edge took too long, so setup stopped part of the way.",
    "control_not_found": "Amplifier Reach could not find its way on Edge's Extensions page.",
    "picker_did_not_open": "Edge did not show its folder picker.",
    "picker_closed": "The folder picker was closed before a folder was chosen.",
    "not_confirmed": "Edge was given the folder, but that profile has not connected yet.",
}
# A nested call that ends in one of these ends the whole setup; any other failure of a single
# step means "look again and decide again", which the counters below keep bounded.
FINAL = {"human_requested", "access_denied", "invalid_request", "input_cleanup_failed"}
YIELDS = {"yielded", "activity_interrupted", "user_active"}


def not_finished(reason, *, window_open=False):
    return {
        "status": "not_finished",
        "reason": reason,
        "message": MESSAGES[reason],
        "next": BY_HAND,
        "window_open": window_open,
    }


def start_program(argv, *, env=None):
    """Start Edge and leave it running; it outlives this call and this helper."""
    kwargs = {}
    if env is not None:
        kwargs["env"] = env
    subprocess.Popen(  # noqa: S603 - a fixed program with a validated profile name and our own file
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        **kwargs,
    )


now = time.monotonic


async def pause(seconds):
    await asyncio.sleep(seconds)


class _Setup:
    def __init__(self, call, look, *, profile_directory, folder, program, page, connected, budget):
        self.call, self.look, self.connected = call, look, connected
        self.profile_directory, self.folder, self.program, self.page = profile_directory, folder, program, page
        self.marker = "amplifier-reach-setup-" + secrets.token_hex(6)
        self.deadline = now() + budget
        self.work = {}
        self.yielded = False
        self.zoomed = 0

    def late(self):
        return now() >= self.deadline

    @staticmethod
    def _final(error):
        if getattr(error, "code", None) in FINAL:
            raise error

    async def targets(self):
        return await self.call("desktop.targets", {})

    async def exists(self, target):
        return any(t.get("id") == target.get("id") for t in await self.targets())

    async def new_edge_windows(self, known):
        return [t for t in await self.targets() if t.get("id") not in known and self.look.is_edge(t)]

    async def nodes(self, target):
        """A window's controls, or None when it is gone or cannot be read right now."""
        try:
            seen = await self.call("desktop.observe", {"target": target, "screenshot": False})
        except Exception as error:
            self._final(error)
            return None
        self.work[target.get("id")] = seen.get("work")
        return (seen.get("accessibility") or {}).get("nodes") or []

    async def act(self, target, action, params):
        """One ordinary action. False when it was not delivered, so the caller looks again."""
        request = {"target": target, "action": action, "params": params, "wait_seconds": 5}
        if self.work.get(target.get("id")):
            request["work"] = self.work[target.get("id")]
        try:
            receipt = await self.call("desktop.action", request)
        except Exception as error:
            self._final(error)
            self.yielded = self.yielded or getattr(error, "code", None) in YIELDS
            return False
        result = receipt.get("result", receipt)
        if result.get("status") == "not_started":  # the person was active; nothing was sent
            self.yielded = True
            return False
        return True

    async def own_window(self, known):
        """The window this flow opened, known by the address only this flow gave it."""
        limit = min(self.deadline, now() + 25)
        while now() < limit:
            for target in await self.new_edge_windows(known):
                nodes = await self.nodes(target)
                if nodes and self.look.address_field(nodes, self.marker):
                    return target
            await pause(0.5)
        return None

    async def picker(self, known, window):
        is_picker = getattr(self.look, "is_picker_window", self.look.is_edge)
        for target in await self.targets():
            if target.get("id") in known or target.get("id") == window.get("id"):
                continue
            if not is_picker(target):
                continue
            nodes = await self.nodes(target)
            if nodes and self.look.folder_picker(nodes):
                return target
        return None

    async def open_picker(self, window, known):
        """Go to the extensions page, turn developer mode on when needed and press Load unpacked.

        Each round reads the window again and takes the one step its state calls for, so an
        interruption by the person costs a round, never a repeated or misplaced input.
        Returns the picker's window, or the reason it was not reached.
        """
        navigations = toggles = presses = 0
        address = learned = None
        navigate_after = 0.0
        self.zoomed = 0
        while not self.late():
            found = await self.picker(known, window)
            if found:
                return found
            nodes = await self.nodes(window)
            if nodes is None:
                if not await self.exists(window):
                    return "window_closed"
                await pause(0.5)
                continue
            switch = self.look.developer_switch(nodes)
            if switch is None:
                field = self.look.address_field(nodes, self.marker) or next(
                    (n for n in nodes if address and n.get("id") == address), None
                )
                shown = self.look.page_name(nodes)
                if (
                    field is not None
                    and str(field.get("value") or "").startswith(EXTENSIONS_PAGE)
                    and shown not in ("", PAGE_TITLE)
                ):
                    # The Extensions page is there without its switch: in a narrow window Edge folds
                    # the switch away. Shown smaller, the page has room for it again.
                    if self.zoomed == 5:
                        return "control_not_found"
                    self.zoomed += bool(await self.act(window, "key", {"keys": self.look.ZOOM_OUT}))
                    await pause(0.7)
                    continue
                # Not on the Extensions page yet.
                if field is None or now() < navigate_after:
                    await pause(0.5)
                    continue
                if navigations == 3:
                    return "control_not_found"
                address, choose = field.get("id"), {"selector": self.look.selector(field)}
                delivered = (
                    await self.act(window, "ui.set_value", {**choose, "value": EXTENSIONS_PAGE})
                    and await self.act(window, "ui.focus", choose)
                    and await self.act(window, "key", {"keys": "enter"})
                )
                navigations += delivered
                navigate_after = now() + (6 if delivered else 1)  # a delivered Enter gets time to load
                continue
            button = self.look.load_button(nodes) or next(
                (n for n in nodes if learned and n.get("id") == learned), None
            )
            if button is None:
                # Developer mode is off, or its buttons carry translated names. Switching it
                # shows which buttons it adds; a second switch covers the case that it was on.
                if toggles == 2:
                    return "control_not_found"
                if await self.act(window, "ui.toggle", {"selector": self.look.selector(switch)}):
                    toggles += 1
                    await pause(0.7)
                    added = self.look.added_buttons(nodes, await self.nodes(window) or [])
                    learned = added[0].get("id") if added else None
                else:
                    await pause(0.7)
                continue
            if presses == 3:
                return "picker_did_not_open"
            if await self.act(window, "ui.invoke", {"selector": self.look.selector(button)}):
                presses += 1
                limit = now() + 6
                while now() < limit and not self.late():
                    found = await self.picker(known, window)
                    if found:
                        return found
                    await pause(0.5)
            else:
                await pause(0.7)
        return "computer_in_use" if self.yielded else "timed_out"

    async def choose_folder(self, picker):
        """Give the picker the companion's folder and confirm. Returns None, or the reason it failed."""
        attempts = 0
        while not self.late():
            nodes = await self.nodes(picker)
            controls = self.look.folder_picker(nodes) if nodes else None
            if controls is None:
                if not await self.exists(picker):
                    return None if attempts else "picker_closed"
                await pause(0.5)
                continue
            if attempts == 3:
                return "not_confirmed"
            if "folder" in controls and "confirm" in controls:
                delivered = (
                    await self.act(
                        picker,
                        "ui.set_value",
                        {"selector": self.look.selector(controls["folder"]), "value": str(self.folder)},
                    )
                    and await self.act(picker, "ui.invoke", {"selector": self.look.selector(controls["confirm"])})
                )
            elif "open_location" in controls:
                delivered = (
                    await self.act(picker, "key", {"keys": controls["open_location"]})
                    and await self.act(picker, "type", {"text": str(self.folder) + "\n"})
                )
                if delivered:
                    await pause(0.8)
                    if await self.exists(picker):
                        await self.act(picker, "key", {"keys": controls.get("confirm_key", "Return")})
            else:
                delivered = False
            attempts += bool(delivered)
            await pause(1.0)
        return "computer_in_use" if self.yielded else "timed_out"

    async def connection(self, before):
        """The companion identities that connected, or connected anew, since the start."""
        limit = now() + 25  # its own allowance: the folder is chosen, only Edge is awaited
        while True:
            changed = [
                profile for profile, connection in self.connected().items() if before.get(profile) != connection
            ]
            if changed or now() >= limit:
                return changed
            await pause(0.5)

    async def normal_size(self, window):
        """Show the Extensions page at its normal size again; Edge would remember the smaller one."""
        for _ in range(3):
            if not self.zoomed or await self.nodes(window) is None:
                return
            if await self.act(window, "key", {"keys": self.look.ZOOM_RESET}):
                self.zoomed = 0
            else:
                await pause(0.8)

    async def close(self, window):
        for _ in range(3):
            if not await self.exists(window):
                return True
            if await self.nodes(window) is not None:
                await self.act(window, "key", {"keys": self.look.CLOSE_WINDOW})
            await pause(0.8)
        return not await self.exists(window)

    async def run(self):
        known = {t.get("id") for t in await self.targets()}
        before = dict(self.connected())
        self.page.write_text(PAGE, encoding="utf-8")
        argv = self.look.launch(self.program, self.profile_directory, self.page.as_uri() + "#" + self.marker)
        launch_env = getattr(self.look, "launch_env", None)
        if callable(launch_env):
            try:
                start_program(argv, env=launch_env())
            except TypeError:
                start_program(argv)
        else:
            start_program(argv)
        window = await self.own_window(known)
        if window is None:
            return not_finished("edge_did_not_open")
        picker = await self.open_picker(window, known)
        if isinstance(picker, str):
            await self.normal_size(window)
            return not_finished(picker, window_open=picker != "window_closed")
        problem = await self.choose_folder(picker)
        await self.normal_size(window)  # the picker is gone, or still holds the window; then this does nothing
        if problem:
            return not_finished(problem, window_open=True)
        changed = await self.connection(before)
        if not changed:
            return not_finished("not_confirmed", window_open=True)
        return {"status": "connected", "profile_ids": changed, "window_closed": await self.close(window)}


async def load(call, look, *, profile_directory, folder, program, page, connected, budget=75.0):
    """Load the companion from ``folder`` into one Edge profile and wait for it to connect.

    ``call(method, params)`` runs one ordinary operation of this helper; ``look`` is the
    backend's knowledge of Edge's controls; ``connected()`` maps each connected companion
    identity to its current connection. Returns ``{"status": "connected", ...}`` or
    ``{"status": "not_finished", "reason": ..., "message": ..., "next": ...}``. An Interrupt
    ends it with the error of the interrupted step.
    """
    return await _Setup(
        call,
        look,
        profile_directory=profile_directory,
        folder=folder,
        program=program,
        page=page,
        connected=connected,
        budget=budget,
    ).run()
