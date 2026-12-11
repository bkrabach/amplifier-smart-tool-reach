# Linux control

The first backend uses X11. It controls a selected existing X11 display or creates
a named private desktop with Xvfb and Openbox. Browser protocol control also works
without a desktop. Native Wayland control and AT-SPI accessibility trees are not
implemented; the capability response says so.

Run `amplifier-reach setup linux-desktop` for the optional Ubuntu packages: Xvfb, Xauth,
Openbox, xdotool, xprintidle, scrot, xclip, xterm, xinput, x11-utils and
x11-xserver-utils. This runs
the system package manager. A downloaded Amplifier Reach executable already contains its
Python dependencies. Microsoft Edge is the preferred browser. Install it from
[Microsoft](https://www.microsoft.com/edge/download) on Linux x86_64, then run
`amplifier-reach setup browser` to detect it. Amplifier Reach uses a separate profile. When Edge is
unavailable, setup installs Playwright Chromium into the runtime's user cache
and reports that fallback. Microsoft currently provides no Linux ARM64 Edge
download, so ARM64 devices use this fallback or an explicitly supplied browser.

Each private desktop has its own display, Xauthority cookie and session identity.
Desktop and application lifetime is independent of the connected caller. Closing
the helper leaves retained desktops running; `environment.close` closes the named
desktop. An old target cannot silently control a replacement session. This is UI
separation, not filesystem, account or network isolation.

A program the helper starts for an X display, the browser included, gets an
X11-only environment. The helper may itself run inside a Wayland session, for
example as a systemd user unit while its user is signed in to GNOME. The names
that lead to that session are withheld from the program and the common toolkits
are told to use X11, so its window opens on the display it was started for and
not in the person's own session. The session's message bus is still shared.

Native coordinates are relative to the returned screenshot geometry. Window
capture accounts for the window manager's reparenting. `desktop.action` sends real
X11 keyboard and pointer input; browser-protocol keys remain a different route.

`type` delivers text exactly, including characters the keymap does not contain.
It binds those characters to spare keys with `xmodmap`, waits a quarter of a second
for applications to take the keymap, types, and releases the keys the same way. Text
inside the keymap is typed directly. A private desktop has about nineteen spare
keys, so text with many distinct outside characters is typed in several steps.

The activity monitor reads XI2 raw events for the selected display. It excludes
the X server's XTEST source devices, tracks held physical keys/buttons and cancels
input at the next action boundary. Amplifier Reach viewer input is reported through the
common control API. Input on another private display does not cancel this one.
Other programs that inject through XTEST are not classified as physical activity.
If XI2 monitoring is unavailable, the response reports a weaker idle-timer
fallback without during-action detection. Stop releases only Amplifier Reach-held buttons
on the active display; it does not release another user's modifiers or sweep all
desktops. Individual already-delivered OS events cannot be withdrawn.

Qualification on Ubuntu 24.04 aarch64 includes real private X11 windows, image
pixels, typed application effects, retained desktop reconnect, scoped Stop/Resume
and native keyboard zoom to 200% in Chromium. XI2 cancellation tests inject events
through Xvfb's non-XTEST device source; they exercise real XI2 delivery but are not
a claim of testing physical keyboard hardware. A physical X11 session and native
Wayland have separate acceptance requirements.

From an editable checkout:

```sh
uv run pytest -q tests/linux
```

For a downloaded executable, after graphical and browser setup:

```sh
python3 tests/linux/package_smoke.py /absolute/path/to/reach /owned/test-output
```

The package test uses only Python's standard library as its test driver. It starts
the installed helper with synthetic state, creates an owned desktop and browser
profile, verifies input/capture/200% zoom and restart/Stop behavior, then closes
the desktop and helper. It saves its report and synthetic screenshots for review.
