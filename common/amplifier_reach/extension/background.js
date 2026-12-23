import { pageOperation } from "./page.js";
const HOST = "com.amplifier.reach.browser";
const READ = new Set([
  "snapshot",
  "query",
  "read",
  "describe",
  "page_state",
  "activity",
  "tabs",
  "windows",
  "frames",
  "history_list",
  "bookmarks_list",
  "sessions_list",
  "top_sites",
  "reading_list",
  "cookies_list",
  "downloads_list",
  "wait_download",
  "wait_for",
  "wait_text",
  "screenshot",
  "mhtml",
  "nav_history",
  "dom_snapshot",
  "accessibility",
  "resource_tree",
  "resource_content",
  "cache_names",
  "cache_entries",
  "cache_response",
  "network",
  "errors",
  "console",
  "scroll_info",
  "restore_scroll",
]);
const PROFILE = new Set([
  "tabs",
  "windows",
  "tab_open",
  "history_list",
  "bookmarks_list",
  "sessions_list",
  "top_sites",
  "reading_list",
  "cookies_list",
  "downloads_list",
  "download",
  "wait_download",
  "extension_reload",
]);
let buildStamp = null;
async function stamp() {
  if (buildStamp) return buildStamp;
  let text = "";
  for (const name of [
    "manifest.json",
    "background.js",
    "page.js",
    "options.html",
    "options.js",
  ])
    text += await (await fetch(chrome.runtime.getURL(name))).text();
  buildStamp = [
    ...new Uint8Array(
      await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)),
    ),
  ]
    .map((n) => n.toString(16).padStart(2, "0"))
    .join("");
  return buildStamp;
}
let connecting = false;
let port = null,
  profileId = null,
  connectionId = null,
  label = "",
  account = "",
  connectionError = null;
const cancelled = new Set(),
  seen = new Set(),
  attached = new Set(),
  recordings = new Map(),
  queues = new Map(),
  pieces = new Map(),
  barriers = new Map();
export const isDormant = (tab) =>
  !!(tab.discarded || tab.frozen || tab.status === "unloaded");
export function failure(code, message, outcome = "not_started") {
  const e = new Error(message);
  e.code = code;
  e.outcome = outcome;
  throw e;
}
function check(request) {
  if (cancelled.has(request.id))
    failure("human_requested", "This operation was interrupted.", "unknown");
  if (request.connection_id !== connectionId)
    failure("stale_connection", "Select this profile’s current connection.");
  if (Date.now() > request.expires_at * 1000)
    failure("expired", "This request expired and will not be replayed.");
}
export function wireChunks(value) {
  const text = JSON.stringify(value);
  if (text.length < 256000) return [value];
  const id = crypto.randomUUID(),
    chunks = [];
  for (let i = 0; i < text.length; i += 64000)
    chunks.push(text.slice(i, i + 64000));
  return chunks.map((data, index) => ({
    chunk: id,
    index,
    total: chunks.length,
    data,
  }));
}
function send(value) {
  if (!port) return;
  for (const chunk of wireChunks(value)) port.postMessage(chunk);
}
// The one way a connection ends, whichever side ended it. The browser does not
// fire onDisconnect on the end that calls disconnect(), so a helper-requested
// disconnect must release the port here or connect() would never run again.
function release(current, reason) {
  if (port !== current) return;
  connectionError = reason;
  port = null;
  for (const id of seen) cancelled.add(id);
}
async function flushEvidence() {
  if (!port)
    failure("not_connected", "Connect this profile before retaining evidence.");
  const id = crypto.randomUUID();
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      barriers.delete(id);
      reject(new Error("Evidence flush was not acknowledged."));
    }, 10000);
    barriers.set(id, () => {
      clearTimeout(timer);
      resolve();
    });
    send({ type: "barrier", id });
  });
}
function evidence(target, kind, data) {
  send({
    type: "evidence",
    target,
    kind,
    captured_at: new Date().toISOString(),
    data,
  });
}
async function doc(tabId, frameId = 0) {
  try {
    return await chrome.webNavigation.getFrame({ tabId, frameId });
  } catch {
    return null;
  }
}
async function tabInfo(tab) {
  const frame = isDormant(tab) ? null : await doc(tab.id);
  return {
    tab_id: tab.id,
    window_id: tab.windowId,
    document_id: frame?.documentId || null,
    url: tab.url,
    title: tab.title,
    index: tab.index,
    active: tab.active,
    pinned: tab.pinned,
    incognito: Boolean(tab.incognito),
    group_id: tab.groupId,
    discarded: !!tab.discarded,
    frozen: !!tab.frozen,
    asleep: isDormant(tab),
    status: tab.status,
    auto_discardable: tab.autoDiscardable,
    debugger_attached: attached.has(tab.id),
    investigation_started_at: recordings.get(tab.id)?.started_at || null,
    audible: tab.audible,
    muted: tab.mutedInfo?.muted,
    last_accessed: tab.lastAccessed,
  };
}
async function inventory() {
  const tabs = await chrome.tabs.query({});
  return {
    tabs: await Promise.all(tabs.map(tabInfo)),
    windows: await chrome.windows.getAll({ populate: false }),
    groups: chrome.tabGroups ? await chrome.tabGroups.query({}) : [],
    build: {
      version: chrome.runtime.getManifest().version,
      sha256: await stamp(),
    },
  };
}
async function pushInventory() {
  try {
    send({ type: "inventory", ...(await inventory()) });
  } catch (e) {
    connectionError = String(e.message || e);
  }
}
async function selected(request, { page = false, mutating = false } = {}) {
  check(request);
  const t = request.target,
    tab = await chrome.tabs.get(t.tab_id);
  if (t.window_id != null && t.window_id !== tab.windowId)
    failure(
      "stale_window",
      "This tab moved to another window; select it again.",
    );
  if (page && isDormant(tab)) {
    if (!request.args.wake)
      failure(
        "would_wake",
        "This tab is discarded or frozen. Inventory/retained evidence is available; wake explicitly to create a live page.",
      );
    await chrome.tabs.reload(tab.id);
    const end = Date.now() + 15000;
    while (Date.now() < end) {
      check(request);
      const next = await chrome.tabs.get(tab.id);
      if (!isDormant(next) && next.status === "complete") break;
      await new Promise((r) => setTimeout(r, 100));
    }
    const after = await chrome.tabs.get(tab.id);
    if (isDormant(after) || after.status !== "complete")
      failure(
        "wake_timeout",
        "Tab wake did not settle; inspect current state.",
        "unknown",
      );
    request.woke = true;
  }
  if (page) {
    const frame = await doc(tab.id, request.args.frame_id ?? 0);
    if (!frame?.documentId)
      failure(
        "document_unavailable",
        "No live document identity is available; inspect inventory.",
      );
    const rootFrame = request.args.frame_id ? await doc(tab.id, 0) : frame;
    if (
      t.document_id &&
      ![frame.documentId, rootFrame?.documentId].includes(t.document_id) &&
      !request.woke
    )
      failure(
        "stale_document",
        "The selected document was replaced; observe the current page.",
      );
    if (mutating && !t.document_id && !request.args.selector)
      failure("observation_required", "Observe this document before input.");
    return { tab, frame };
  }
  return { tab };
}
async function page(request, command, args = request.args) {
  const { frame } = await selected(request, {
    page: true,
    mutating: !READ.has(command),
  });
  check(request);
  const results = await chrome.scripting.executeScript({
    target: { tabId: request.target.tab_id, documentIds: [frame.documentId] },
    func: pageOperation,
    args: [command, args],
  });
  const result = results[0]?.result;
  if (result?.__error)
    failure(
      result.__error.code,
      result.__error.message,
      result.__error.outcome,
    );
  if (result == null)
    failure("document_unavailable", "The page did not return a result.");
  return {
    ...result,
    document_id: frame.documentId,
    frame_id: frame.frameId,
    woke: !!request.woke,
  };
}
// The browser refuses debugger access to a tab holding another extension's
// frame, such as a password manager's inline menu. Say so, and what still works.
function debuggerRefused(error) {
  if (/URL of different extension/.test(String(error?.message || error)))
    failure(
      "debugger_blocked",
      "Another extension placed its own frame in this page, so the browser refuses debugger access to this tab. Actions that need no debugger still work here: read, query, snapshot, and click, type, select, check, key, hover or scroll by selector or ref.",
    );
  throw error;
}
async function attach(request) {
  await selected(request, { page: true });
  check(request);
  const tabId = request.target.tab_id;
  if (!attached.has(tabId)) {
    await chrome.debugger.attach({ tabId }, "1.3").catch(debuggerRefused);
    attached.add(tabId);
  }
  return { attached: true, tab_id: tabId, woke: !!request.woke };
}
async function cdp(request, method, params = {}) {
  await attach(request);
  check(request);
  return chrome.debugger
    .sendCommand({ tabId: request.target.tab_id }, method, params)
    .catch(debuggerRefused);
}
async function releaseKeys(tabId, keys) {
  for (const key of [...keys].reverse())
    try {
      await chrome.debugger.sendCommand({ tabId }, "Input.dispatchKeyEvent", {
        type: "keyUp",
        key,
      });
    } catch {
      /* release is best effort even when target vanished */
    }
}
async function trusted(request, command) {
  const p = request.args,
    tabId = request.target.tab_id;
  if (
    (p.modifiers || []).some(
      (k) => !["Alt", "Control", "Meta", "Shift"].includes(k),
    )
  )
    failure("invalid_modifier", "Use Alt, Control, Meta or Shift.");
  await selected(request, { page: true, mutating: true });
  const activity = await page(request, "activity", {});
  // The browser holds pointer input for a hidden page for about five seconds.
  // Its expectation has lapsed by then, so the late event would count as a
  // person's and the caller would be told a human interrupted.
  if (activity.visible === false && !["type", "key"].includes(command))
    failure(
      "page_hidden",
      "This page is hidden (a background tab, or a minimized or covered window), so the browser holds pointer input. Act on an element by ref or selector without trusted input, or show the page first (tab_activate, window_update).",
    );
  if (activity.idle_seconds != null && activity.idle_seconds < 1)
    failure(
      "user_active",
      "This page is in use; retry after idle and fresh observation.",
    );
  if (
    p.observed_activity != null &&
    activity.last_activity > p.observed_activity
  )
    failure(
      "reobserve_required",
      "Human input changed the page; observe again.",
    );
  await attach(request);
  let sent = false;
  // The page having left shows as its document being gone, or as the
  // browser refusing to reach it. Anything else is a failure of its own.
  const left = (e) =>
    ["document_unavailable", "stale_document"].includes(e.code) ||
    (e.code === undefined &&
      !(e instanceof TypeError || e instanceof ReferenceError));
  const activityCheck = async (mayLeave = false) => {
    check(request);
    let current;
    try {
      current = await page(request, "activity", {});
    } catch (e) {
      if (mayLeave && left(e)) return;
      throw e;
    }
    // A target named without its document resolves to whatever is there now.
    if (mayLeave && current.document_id !== activity.document_id) return;
    if (current.activity_sequence !== activity.activity_sequence)
      failure(
        "activity_interrupted",
        "Human input overlapped browser input. Some input may have arrived; wait for idle and observe before choosing new work.",
        sent ? "unknown" : "not_started",
      );
  };
  const expect = async (events) =>
    page(request, "expect_input", {
      events,
      until: request.expires_at * 1000,
    });
  const step = async (method, args, events = [], seenLater = false) => {
    await activityCheck();
    const { pending } = await expect(events);
    check(request);
    sent = true;
    await chrome.debugger.sendCommand({ tabId }, method, args);
    // The browser confirms a wheel before the page has seen it. Wait until the
    // page has matched it (half a second at most, for a wheel that went to
    // another document), or it arrives after this request and counts as a
    // person's input.
    // A wheel can make the page navigate. It was delivered, and then no
    // document is left to ask.
    for (let tries = 0; seenLater && tries < 50; tries++) {
      try {
        if ((await expect([])).pending < pending) break;
      } catch (e) {
        if (!left(e)) throw e;
        return;
      }
      await new Promise((done) => setTimeout(done, 10));
    }
    await activityCheck(seenLater);
  };
  const held = [];
  let button = null,
    lastPoint = null;
  try {
    if (command === "type") {
      await page(request, "focus", { ...p, editable: true });
      try {
        await activityCheck();
        await expect([{ type: "input", data: p.text, inputType: "insertText" }]);
        await page(request, "focus", { ...p, editable: true, verify_only: true });
        check(request);
        sent = true;
        await chrome.debugger.sendCommand({ tabId }, "Input.insertText", {
          text: p.text,
        });
        await activityCheck();
      } catch (e) {
        if (e && e.outcome === "not_started") e.outcome = "unknown";
        throw e;
      }
      return { delivery: "cdp", native_shortcut: false };
    }
    if (command === "key") {
      if (p.ref || p.selector) await page(request, "focus", p);
      const raw = p.keys ?? p.key,
        keys = Array.isArray(raw) ? raw : String(raw).split("+");
      const normalized = keys.map(
        (k) =>
          ({ Ctrl: "Control", Cmd: "Meta", Command: "Meta", Option: "Alt" })[
            k
          ] || k,
      );
      const flag = (k) => ({ Alt: 1, Control: 2, Meta: 4, Shift: 8 })[k] || 0;
      let modifiers = 0;
      for (const key of normalized) {
        modifiers |= flag(key);
        held.push(key); // A lost dispatch reply still requires a best-effort release.
        const expected = [
          { type: "keydown", key },
          { type: "keyup", key },
        ];
        if (key.length === 1 && !modifiers)
          expected.push({ type: "input", data: key, inputType: "insertText" });
        await step(
          "Input.dispatchKeyEvent",
          {
            type: "keyDown",
            key,
            modifiers,
            ...(key.length === 1 && !modifiers ? { text: key } : {}),
          },
          expected,
        );
      }
      await releaseKeys(tabId, held);
      held.length = 0;
      await activityCheck();
      return {
        delivery: "cdp",
        keys: normalized,
        native_shortcut: false,
        activity_attribution:
          "expected-events; identical physical events remain ambiguous without OS sensor",
      };
    }
    let point = { x: p.x, y: p.y };
    if (p.ref || p.selector) {
      const bounds = (await page(request, "rect", p)).bounds;
      if (p.frame_id && p.frame_id !== 0)
        failure(
          "unsupported_route",
          "Trusted child-frame coordinates require a top-level mapping; use DOM element action or native target.",
        );
      point = {
        x: bounds.x + bounds.width / 2,
        y: bounds.y + bounds.height / 2,
      };
    }
    const view = await page(request, "read", { limit: 0 });
    const valid = (q) =>
      Number.isFinite(q.x) &&
      Number.isFinite(q.y) &&
      q.x >= 0 &&
      q.y >= 0 &&
      q.x < view.geometry.viewport_width &&
      q.y < view.geometry.viewport_height;
    if (command === "drag") point = p.path?.[0];
    if (command === "scroll") point = p.origin || point;
    if (!valid(point))
      failure(
        "invalid_coordinates",
        "Input must lie within this document’s viewport.",
      );
    const modifiers = (p.modifiers || []).reduce(
      (n, k) => n | ({ Alt: 1, Control: 2, Meta: 4, Shift: 8 }[k] || 0),
      0,
    );
    lastPoint = point;
    await step(
      "Input.dispatchMouseEvent",
      { type: "mouseMoved", ...point, modifiers },
      [{ type: "pointermove", clientX: point.x, clientY: point.y }],
    );
    if (command === "hover") return { delivery: "cdp" };
    if (command === "scroll") {
      await step(
        "Input.dispatchMouseEvent",
        {
          type: "mouseWheel",
          ...point,
          deltaX: p.delta_x ?? 0,
          deltaY: p.delta_y ?? 500,
          modifiers,
        },
        [
          {
            // A wheel reports its position in whole pixels, unlike a pointer move.
            type: "wheel",
            clientX: Math.floor(point.x),
            clientY: Math.floor(point.y),
            deltaX: p.delta_x ?? 0,
            deltaY: p.delta_y ?? 500,
          },
        ],
        true,
      );
      return { delivery: "cdp" };
    }
    button = p.button || "left";
    const buttonNumber = { left: 0, middle: 1, right: 2 }[button];
    const end = command === "drag" ? p.path.at(-1) : point;
    await step(
      "Input.dispatchMouseEvent",
      {
        type: "mousePressed",
        ...point,
        button,
        clickCount: p.count || 1,
        modifiers,
      },
      [
        {
          type: "pointerdown",
          clientX: point.x,
          clientY: point.y,
          button: buttonNumber,
        },
        {
          type: "pointerup",
          clientX: end.x,
          clientY: end.y,
          button: buttonNumber,
        },
      ],
    );
    if (command === "drag")
      for (const next of p.path.slice(1)) {
        if (!valid(next))
          failure(
            "invalid_coordinates",
            "Drag left the selected viewport.",
            "unknown",
          );
        point = next;
        lastPoint = next;
        await step(
          "Input.dispatchMouseEvent",
          {
            type: "mouseMoved",
            ...point,
            button,
            buttons: button === "left" ? 1 : 2,
            modifiers,
          },
          [{ type: "pointermove", clientX: point.x, clientY: point.y }],
        );
      }
    // Releasing held input must not wait on cancellation/focus queries.
    await chrome.debugger.sendCommand({ tabId }, "Input.dispatchMouseEvent", {
      type: "mouseReleased",
      ...point,
      button,
      clickCount: p.count || 1,
      modifiers,
    });
    button = null;
    await activityCheck();
    return {
      delivery: "cdp",
      activity_attribution:
        "expected-events; identical physical events remain ambiguous without OS sensor",
    };
  } finally {
    await releaseKeys(tabId, held);
    if (button)
      try {
        await chrome.debugger.sendCommand(
          { tabId },
          "Input.dispatchMouseEvent",
          {
            type: "mouseReleased",
            x: lastPoint?.x ?? 0,
            y: lastPoint?.y ?? 0,
            button,
            clickCount: 1,
          },
        );
      } catch {}
    try {
      await chrome.scripting.executeScript({
        target: { tabId, documentIds: [request.target.document_id] },
        func: pageOperation,
        args: ["expect_input", { clear: true }],
      });
    } catch {}
  }
}
function flatten(nodes, parent = null) {
  return nodes.flatMap((n) => [
    {
      id: n.id,
      parent_id: parent,
      title: n.title,
      url: n.url,
      index: n.index,
      date_added: n.dateAdded,
    },
    ...flatten(n.children || [], n.id),
  ]);
}
export async function execute(request) {
  const aliases = {
    keys: "key",
    new_tab: "tab_open",
    close_tab: "tab_close",
    cookies: "cookies_list",
    downloads: "downloads_list",
    reload_extension: "extension_reload",
  };
  const command = aliases[request.command] || request.command,
    p = { ...(request.args || {}) };
  request.args = p;
  check(request);
  if (typeof p.ref === "string" && /^\d+\|/.test(p.ref)) {
    const split = p.ref.indexOf("|");
    p.frame_id = Number(p.ref.slice(0, split));
    p.ref = p.ref.slice(split + 1);
  }
  if (p.all_frames && ["read", "snapshot", "query"].includes(command)) {
    const frames = await chrome.webNavigation.getAllFrames({
      tabId: request.target.tab_id,
    });
    const result = [];
    for (const frame of frames) {
      check(request);
      try {
        const value = await page(
          {
            ...request,
            args: { ...p, all_frames: false, frame_id: frame.frameId },
          },
          command,
          { ...p, all_frames: false, frame_id: frame.frameId },
        );
        if (value.elements)
          for (const el of value.elements)
            el.ref = frame.frameId + "|" + el.ref;
        result.push({ frame_id: frame.frameId, status: "ok", ...value });
      } catch (e) {
        result.push({
          frame_id: frame.frameId,
          status: "unavailable",
          error: String(e.message || e),
        });
      }
    }
    return {
      frames: result,
      status: result.every((f) => f.status === "ok") ? "completed" : "partial",
      text: result
        .filter((f) => f.text)
        .map((f) => f.text)
        .join("\n"),
      elements: result.flatMap((f) => f.elements || []),
      document_id: (await doc(request.target.tab_id))?.documentId,
    };
  }
  if (command === "activity") {
    const { tab } = await selected(request, { page: true });
    const window = await chrome.windows.get(tab.windowId);
    return {
      ...(await page(request, "activity", p)),
      tab_active: !!tab.active,
      window_focused: !!window.focused,
    };
  }
  if (command === "tabs") return (await inventory()).tabs;
  if (command === "windows") {
    const data = await inventory();
    return { windows: data.windows, groups: data.groups };
  }
  if (command === "tab_open")
    return tabInfo(
      await chrome.tabs.create({
        url: p.url || "about:blank",
        active: !!p.active,
        ...(p.window_id != null ? { windowId: p.window_id } : {}),
      }),
    );
  if (command === "history_list")
    return {
      entries: await chrome.history.search({
        text: p.query || "",
        startTime: p.start_time ?? 0,
        maxResults: p.max_results ?? 1000,
      }),
    };
  if (command === "bookmarks_list")
    return { entries: flatten(await chrome.bookmarks.getTree()) };
  if (command === "sessions_list")
    return {
      recently_closed: await chrome.sessions.getRecentlyClosed({
        maxResults: p.max_results ?? 25,
      }),
      devices: await chrome.sessions.getDevices({
        maxResults: p.max_results ?? 25,
      }),
    };
  if (command === "top_sites") return { entries: await chrome.topSites.get() };
  if (command === "reading_list")
    return { entries: await chrome.readingList.query({}) };
  if (command === "cookies_list")
    return {
      entries: await chrome.cookies.getAll({
        ...(p.url ? { url: p.url } : {}),
        ...(p.domain ? { domain: p.domain } : {}),
      }),
    };
  if (command === "downloads_list") {
    const items = await chrome.downloads.search({
      limit: p.limit ?? 100,
      orderBy: ["-startTime"],
    });
    return {
      entries: items,
      max_download_id: Math.max(0, ...items.map((d) => d.id)),
    };
  }
  if (command === "download")
    return {
      download_id: await chrome.downloads.download({
        url: p.url,
        ...(p.filename ? { filename: p.filename } : {}),
        saveAs: !!p.save_as,
      }),
    };
  if (command === "wait_download") {
    const end = Date.now() + (p.timeout_ms ?? 30000);
    while (Date.now() < end) {
      check(request);
      const matches = await chrome.downloads.search(
        p.download_id != null
          ? { id: p.download_id }
          : { limit: 100, orderBy: ["-startTime"] },
      );
      const item = matches.find(
        (d) =>
          (p.download_id != null || d.id > (p.since_id ?? Infinity)) &&
          (!p.pattern || d.filename.includes(p.pattern)),
      );
      if (item?.state === "interrupted")
        failure(
          "download_interrupted",
          item.error || "Download interrupted.",
          "failed",
        );
      if (item?.state === "complete") return item;
      await new Promise((r) => setTimeout(r, 100));
    }
    failure(
      "download_timeout",
      "No matching completed download was observed.",
      "failed",
    );
  }
  if (command === "fetch_bytes") {
    const response = await fetch(p.url, { credentials: "include" });
    const bytes = new Uint8Array(await response.arrayBuffer());
    if (bytes.length > (p.max_bytes ?? 10000000))
      failure(
        "response_too_large",
        "Response exceeds requested output limit.",
        "failed",
      );
    return {
      status: response.status,
      media_type: response.headers.get("content-type"),
      base64: toBase64(bytes),
      bytes: bytes.length,
      provenance: "new_network_request",
    };
  }
  if (command === "extension_reload") {
    evidence({ profile_id: profileId }, "extension_reloading", {
      at: Date.now(),
    });
    await flushEvidence();
    setTimeout(() => chrome.runtime.reload(), 1000);
    return { reloading: true, page_reload: false };
  }
  if (PROFILE.has(command)) failure("unsupported_action", command);
  if (command === "tab_move") {
    await selected(request);
    return chrome.tabs.move(request.target.tab_id, {
      index: p.index,
      ...(p.window_id != null ? { windowId: p.window_id } : {}),
    });
  }
  if (command === "tab_update") {
    await selected(request);
    const props = {};
    for (const key of ["pinned", "muted", "autoDiscardable"])
      if (p[key] != null) props[key] = !!p[key];
    return chrome.tabs.update(request.target.tab_id, props);
  }
  if (command === "tab_duplicate") {
    await selected(request);
    return chrome.tabs.duplicate(request.target.tab_id);
  }
  if (command === "tab_group") {
    const { tab } = await selected(request);
    return {
      group_id: await chrome.tabs.group({
        tabIds: [tab.id],
        // A new group stays in the tab's own window. Left unset, the browser
        // creates it in its current window and moves the tab there.
        ...(p.group_id != null
          ? { groupId: p.group_id }
          : { createProperties: { windowId: tab.windowId } }),
      }),
    };
  }
  if (command === "tab_ungroup") {
    await selected(request);
    await chrome.tabs.ungroup(request.target.tab_id);
    return { ungrouped: true };
  }
  if (command === "group_update") {
    return chrome.tabGroups.update(p.group_id, {
      ...(p.title != null ? { title: p.title } : {}),
      ...(p.color ? { color: p.color } : {}),
      ...(p.collapsed != null ? { collapsed: !!p.collapsed } : {}),
    });
  }
  if (command === "window_create")
    return chrome.windows.create({
      url: p.url || "about:blank",
      focused: !!p.focused,
    });
  if (command === "window_update")
    return chrome.windows.update(p.window_id, {
      ...(p.state ? { state: p.state } : {}),
      ...(p.focused != null ? { focused: !!p.focused } : {}),
    });
  if (command === "window_close") {
    await chrome.windows.remove(p.window_id);
    return { closed: true };
  }
  if (command === "bookmark_create")
    return chrome.bookmarks.create({
      title: p.title,
      url: p.url,
      ...(p.parent_id ? { parentId: p.parent_id } : {}),
    });
  if (command === "bookmark_update")
    return chrome.bookmarks.update(p.id, {
      ...(p.title != null ? { title: p.title } : {}),
      ...(p.url != null ? { url: p.url } : {}),
    });
  if (command === "bookmark_remove") {
    await chrome.bookmarks.remove(p.id);
    return { removed: true };
  }
  if (command === "session_restore")
    return chrome.sessions.restore(p.session_id);
  if (command === "reading_list_add") {
    await chrome.readingList.addEntry({
      url: p.url,
      title: p.title,
      hasBeenRead: !!p.has_been_read,
    });
    return { added: true };
  }
  if (command === "reading_list_remove") {
    await chrome.readingList.removeEntry({ url: p.url });
    return { removed: true };
  }
  if (command === "download_cancel") {
    await chrome.downloads.cancel(p.download_id);
    return { cancelled: true };
  }
  if (command === "download_pause") {
    await chrome.downloads.pause(p.download_id);
    return { paused: true };
  }
  if (command === "download_resume") {
    await chrome.downloads.resume(p.download_id);
    return { resumed: true };
  }
  if (command === "download_erase")
    return { erased: await chrome.downloads.erase({ id: p.download_id }) };
  if (command === "tab_close") {
    await selected(request);
    await chrome.tabs.remove(request.target.tab_id);
    return { closed: true };
  }
  if (command === "tab_activate") {
    await selected(request);
    await chrome.tabs.update(request.target.tab_id, { active: true });
    return { activated: true };
  }
  if (command === "navigate") {
    await selected(request);
    await chrome.tabs.update(request.target.tab_id, { url: p.url });
    return { delivered: true, url: p.url };
  }
  if (command === "reload") {
    await selected(request);
    await chrome.tabs.reload(request.target.tab_id);
    return { delivered: true, page_reload: true };
  }
  if (command === "frames") {
    await selected(request);
    return chrome.webNavigation.getAllFrames({ tabId: request.target.tab_id });
  }
  if (command === "attach") return attach(request);
  if (command === "detach") {
    if (attached.has(request.target.tab_id))
      await chrome.debugger.detach({ tabId: request.target.tab_id });
    attached.delete(request.target.tab_id);
    recordings.delete(request.target.tab_id);
    return { detached: true };
  }
  if (command === "mhtml")
    return {
      format: "mhtml",
      ...(await cdp(request, "Page.captureSnapshot", { format: "mhtml" })),
    };
  if (command === "nav_history")
    return cdp(request, "Page.getNavigationHistory");
  if (command === "dom_snapshot")
    return cdp(request, "DOMSnapshot.captureSnapshot", {
      computedStyles: p.computed_styles || [],
    });
  if (command === "accessibility")
    return cdp(request, "Accessibility.getFullAXTree");
  if (command === "resource_tree") return cdp(request, "Page.getResourceTree");
  if (command === "resource_content")
    return {
      ...(await cdp(request, "Page.getResourceContent", {
        frameId: p.frame_id,
        url: p.url,
      })),
      provenance: "existing_loaded_resource",
    };
  if (command === "cache_names")
    return cdp(request, "CacheStorage.requestCacheNames", {
      securityOrigin: p.origin,
    });
  if (command === "cache_entries")
    return cdp(request, "CacheStorage.requestEntries", {
      cacheId: p.cache_id,
      skipCount: p.offset ?? 0,
      pageSize: p.limit ?? 100,
    });
  if (command === "cache_response")
    return {
      ...(await cdp(request, "CacheStorage.requestCachedResponse", {
        cacheId: p.cache_id,
        requestURL: p.url,
        requestHeaders: p.headers || [],
      })),
      provenance: "existing_cache_storage",
    };
  if (command === "investigation_start") {
    await attach(request);
    const state = {
      started_at: new Date().toISOString(),
      target: { ...request.target },
      include_bodies: !!p.include_bodies,
      max_body_bytes: p.max_body_bytes ?? 1000000,
      events: [],
    };
    recordings.set(request.target.tab_id, state);
    for (const domain of ["Network", "Runtime", "Log"])
      await cdp(request, domain + ".enable");
    evidence(request.target, "recording_started", {
      started_at: state.started_at,
      retrospective: false,
    });
    return {
      started_at: state.started_at,
      retrospective: false,
      include_bodies: state.include_bodies,
    };
  }
  if (command === "investigation_stop") {
    const r = recordings.get(request.target.tab_id);
    recordings.delete(request.target.tab_id);
    for (const domain of ["Network", "Runtime", "Log"])
      try {
        await cdp(request, domain + ".disable");
      } catch {}
    return { stopped: !!r };
  }
  if (["network", "errors", "console"].includes(command)) {
    const r = recordings.get(request.target.tab_id);
    return {
      started_at: r?.started_at || null,
      events: (r?.events || []).filter((e) =>
        command === "network"
          ? e.method.startsWith("Network.")
          : command === "console"
            ? e.method === "Runtime.consoleAPICalled"
            : e.method === "Runtime.exceptionThrown" ||
              e.method === "Log.entryAdded",
      ),
      retrospective: false,
    };
  }
  if (command === "response_body")
    return {
      ...(await cdp(request, "Network.getResponseBody", {
        requestId: p.request_id,
      })),
      provenance: "recorded_debugger_response",
    };
  if (command === "eval") {
    if (
      p.expression !== undefined &&
      p.script !== undefined &&
      p.expression !== p.script
    )
      failure(
        "invalid_arguments",
        "Pass expression or script, not conflicting values.",
      );
    const expression = p.expression ?? p.script;
    if (typeof expression !== "string" || !expression)
      failure(
        "invalid_arguments",
        "eval requires a non-empty string expression (or script) parameter.",
      );
    return cdp(request, "Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
  }
  if (command === "grab_image") {
    await selected(request, { page: true });
    const result = await chrome.scripting.executeScript({
      target: {
        tabId: request.target.tab_id,
        documentIds: [(await doc(request.target.tab_id)).documentId],
      },
      world: "MAIN",
      func: async (url, limit) => {
        const r = await fetch(url, { credentials: "include" }),
          b = new Uint8Array(await r.arrayBuffer());
        if (b.length > limit) throw new Error("Image exceeds requested limit");
        let s = "";
        for (let i = 0; i < b.length; i += 8192)
          s += String.fromCharCode(...b.subarray(i, i + 8192));
        return {
          base64: btoa(s),
          media_type: r.headers.get("content-type"),
          bytes: b.length,
          provenance: "new_network_request",
        };
      },
      args: [p.url, p.max_bytes ?? 10000000],
    });
    return result[0].result;
  }
  if (command === "screenshot" && p.multi_page) {
    const original = await page(request, "scroll_info", {
      selector: p.scroll_selector,
    });
    const pages = [];
    let restoration = { restored: false };
    try {
      for (let i = 0; i < (p.max_pages ?? 10); i++) {
        check(request);
        pages.push(
          await execute({ ...request, args: { ...p, multi_page: false } }),
        );
        const before = await page(request, "scroll_info", {
          selector: p.scroll_selector,
        });
        if (before.y + before.height >= before.total) break;
        await page(request, "scroll", {
          selector: p.scroll_selector,
          delta_y: before.height,
        });
        await new Promise((r) => setTimeout(r, p.page_delay_ms ?? 200));
        const after = await page(request, "scroll_info", {
          selector: p.scroll_selector,
        });
        if (after.y === before.y) break;
      }
    } finally {
      try {
        const frame = await doc(request.target.tab_id, p.frame_id ?? 0);
        if (
          frame?.documentId === request.target.document_id ||
          (!p.frame_id && frame?.documentId === request.target.document_id)
        ) {
          const r = await chrome.scripting.executeScript({
            target: {
              tabId: request.target.tab_id,
              documentIds: [frame.documentId],
            },
            func: pageOperation,
            args: [
              "restore_scroll",
              { selector: p.scroll_selector, x: original.x, y: original.y },
            ],
          });
          restoration = r[0]?.result || restoration;
        } else restoration = { restored: false, reason: "document_changed" };
      } catch (e) {
        restoration = { restored: false, error: String(e.message || e) };
      }
    }
    return {
      pages,
      restoration,
      provenance: "scrolling_capture_may_trigger_lazy_content",
    };
  }
  if (command === "screenshot") {
    await selected(request, { page: true });
    if (p.detail !== undefined && p.detail !== "fast" && p.detail !== "inspect") {
      failure("invalid_request", "detail must be 'fast' or 'inspect'.");
    }
    const fast = p.detail === "fast";
    const rootRequest = { ...request, args: { ...p, frame_id: 0 } };
    const before = await page(rootRequest, "read", { limit: 0 });
    let data,
      imageRect = null;
    if (p.capture_hidden === false) {
      if (p.clip || p.full_page || p.frame_id)
        failure(
          "unsupported_capture",
          "Visible-tab capture is the full viewport; use CDP for a crop or full page.",
        );
      const tab = await chrome.tabs.get(request.target.tab_id);
      if (!tab.active)
        failure(
          "target_not_visible",
          "Visible capture requires the selected tab already active; no tab was activated.",
        );
      const visibleOptions = fast
        ? { format: "jpeg", quality: 80 }
        : { format: "png" };
      data = (
        await chrome.tabs.captureVisibleTab(tab.windowId, visibleOptions)
      ).split(",")[1];
    } else {
      const options = fast
        ? { format: "jpeg", quality: 80, fromSurface: true }
        : { format: "png", fromSurface: true };
      if (p.frame_id) {
        const frame = await doc(request.target.tab_id, p.frame_id);
        const tree = await cdp(request, "Page.getFrameTree");
        const flatten = (node) => [
          node.frame,
          ...(node.childFrames || []).flatMap(flatten),
        ];
        const candidates = flatten(tree.frameTree).filter(
          (f) => f.url === frame.url,
        );
        if (candidates.length !== 1)
          failure(
            "ambiguous_frame",
            "Frame URL is not unique for CDP cropping; select explicit clip instead.",
          );
        const owner = await cdp(request, "DOM.getFrameOwner", {
          frameId: candidates[0].id,
        });
        const box = await cdp(request, "DOM.getBoxModel", {
          backendNodeId: owner.backendNodeId,
        });
        const q = box.model.content;
        const xs = [q[0], q[2], q[4], q[6]],
          ys = [q[1], q[3], q[5], q[7]];
        options.clip = {
          x: Math.min(...xs),
          y: Math.min(...ys),
          width: Math.max(...xs) - Math.min(...xs),
          height: Math.max(...ys) - Math.min(...ys),
          scale: 1,
        };
      }
      if (p.clip) options.clip = { ...p.clip, scale: 1 };
      if (p.full_page) {
        const m = await cdp(request, "Page.getLayoutMetrics");
        options.captureBeyondViewport = true;
        options.clip = {
          x: 0,
          y: 0,
          width: m.cssContentSize.width,
          height: m.cssContentSize.height,
          scale: 1,
        };
      } else if (fast && !options.clip) {
        const g = before.geometry || {};
        const vw = Math.max(1, Number(g.viewport_width) || 1);
        const vh = Math.max(1, Number(g.viewport_height) || 1);
        const dpr = Math.max(1, Number(g.device_scale_factor) || 1);
        const scale = Math.min(1, 1440 / Math.max(vw, vh)) / dpr;
        options.clip = {
          x: Number(g.scroll_x) || 0,
          y: Number(g.scroll_y) || 0,
          width: vw,
          height: vh,
          scale,
        };
      }
      imageRect = options.clip || null;
      data = (await cdp(request, "Page.captureScreenshot", options)).data;
    }
    const view = await page(rootRequest, "read", { limit: 0 });
    const targetRect = imageRect
      ? {
          x: imageRect.x - view.geometry.scroll_x,
          y: imageRect.y - view.geometry.scroll_y,
          width: imageRect.width,
          height: imageRect.height,
        }
      : {
          x: 0,
          y: 0,
          width: view.geometry.viewport_width,
          height: view.geometry.viewport_height,
        };
    return {
      base64: data,
      media_type: fast ? "image/jpeg" : "image/png",
      geometry: { ...view.geometry, target_rect: targetRect },
      coordinate_space: "CSS viewport pixels",
      full_page: !!p.full_page,
      document_id: view.document_id,
      captured_at: new Date().toISOString(),
      route: p.capture_hidden === false ? "visible_tab" : "cdp",
      scroll_unchanged:
        before.geometry.scroll_x === view.geometry.scroll_x &&
        before.geometry.scroll_y === view.geometry.scroll_y,
    };
  }
  if (command === "retain_snapshot") {
    const result = await page(request, "page_state", p);
    evidence(
      { ...request.target, document_id: result.document_id },
      "snapshot",
      result,
    );
    await flushEvidence();
    return {
      retained: true,
      document_id: result.document_id,
      captured_at: new Date().toISOString(),
      retrospective: false,
    };
  }
  if (command === "type" && typeof p.text !== "string")
    failure("invalid_arguments", "type requires a string text parameter.");
  if (
    ["click", "type", "key", "hover", "scroll", "drag"].includes(command) &&
    (p.trusted ||
      p.modifiers?.length ||
      p.count > 1 ||
      (p.button && p.button !== "left") ||
      (p.x != null && ["click", "hover"].includes(command)) ||
      command === "drag" ||
      (command === "scroll" && p.origin))
  )
    return trusted(request, command);
  return page(request, command, p);
}
function toBase64(bytes) {
  let s = "";
  for (let i = 0; i < bytes.length; i += 8192)
    s += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(s);
}
async function receive(message, from) {
  if (message.chunk) {
    const saved = pieces.get(message.chunk) || [];
    saved[message.index] = message.data;
    pieces.set(message.chunk, saved);
    if (saved.filter((x) => x != null).length !== message.total) return;
    pieces.delete(message.chunk);
    message = JSON.parse(saved.join(""));
  }
  if (message.disconnect) {
    from.disconnect();
    release(from, message.reason);
    return;
  }
  for (const id of message.ack || []) {
    barriers.get(id)?.();
    barriers.delete(id);
  }
  for (const id of message.cancel || []) cancelled.add(id);
  for (const request of message.commands || []) {
    if (seen.has(request.id)) continue;
    seen.add(request.id);
    const key = request.target?.tab_id ?? "profile";
    const run = async () => {
      try {
        const result = await execute(request);
        send({ type: "result", id: request.id, ok: true, result });
      } catch (e) {
        send({
          type: "result",
          id: request.id,
          ok: false,
          code: e.code || "browser_error",
          error: String(e.message || e),
          outcome: e.outcome || "unknown",
        });
      } finally {
        await pushInventory();
      }
    };
    const pending = (queues.get(key) || Promise.resolve()).then(run);
    queues.set(key, pending);
    pending.finally(() => {
      if (queues.get(key) === pending) queues.delete(key);
    });
  }
}
// The account the browser itself is signed in to in this profile, where it tells an extension.
// It goes to the helper on this computer only, which shows it beside the profile.
async function profileAccount() {
  try {
    const info = await chrome.identity.getProfileUserInfo({
      accountStatus: "ANY",
    });
    return info?.email || "";
  } catch {
    return "";
  }
}
export async function connect() {
  if (port || connecting) return;
  connecting = true;
  try {
    const config = await chrome.storage.local.get([
      "profile_id",
      "profile_label",
    ]);
    profileId = config.profile_id || crypto.randomUUID();
    if (!config.profile_id)
      await chrome.storage.local.set({ profile_id: profileId });
    label = config.profile_label || "Edge profile";
    account = await profileAccount();
    setConnection(crypto.randomUUID());
    const current = chrome.runtime.connectNative(HOST);
    port = current;
    current.onMessage.addListener((message) => receive(message, current));
    current.onDisconnect.addListener(() =>
      release(
        current,
        chrome.runtime.lastError?.message ||
          "Open Amplifier Reach on this device.",
      ),
    );
    send({
      type: "hello",
      profile_id: profileId,
      connection_id: connectionId,
      label,
      account,
    });
    await pushInventory();
    connectionError = null;
  } catch (e) {
    port = null;
    connectionError = String(e.message || e);
  } finally {
    connecting = false;
  }
}
export async function recordEvent(source, method, params) {
  const r = recordings.get(source.tabId);
  if (!r) return;
  const event = {
    method,
    params,
    at: new Date().toISOString(),
    started_at: r.started_at,
  };
  r.events.push(event);
  if (r.events.length > 1000) r.events.shift();
  evidence(r.target, "debugger_event", event);
  if (method === "Network.loadingFinished" && r.include_bodies) {
    try {
      const body = await chrome.debugger.sendCommand(
        source,
        "Network.getResponseBody",
        { requestId: params.requestId },
      );
      if (body.body.length > r.max_body_bytes)
        evidence(r.target, "response_body", {
          request_id: params.requestId,
          status: "too_large",
          limit: r.max_body_bytes,
        });
      else
        evidence(r.target, "response_body", {
          request_id: params.requestId,
          status: "ok",
          ...body,
        });
    } catch (e) {
      evidence(r.target, "response_body", {
        request_id: params.requestId,
        status: "unavailable",
        error: String(e.message || e),
      });
    }
  }
}
if (globalThis.chrome?.runtime && !globalThis.__REACH_EXTENSION_TEST__) {
  chrome.runtime.onInstalled.addListener(connect);
  chrome.runtime.onStartup.addListener(connect);
  chrome.alarms.create("reach-connect", { periodInMinutes: 0.5 });
  chrome.alarms.onAlarm.addListener(() => connect());
  chrome.runtime.onMessage.addListener((m, _s, respond) => {
    if (m.type === "status")
      respond({
        connected: !!port,
        error: connectionError,
        profile_id: profileId,
      });
  });
  chrome.tabs.onUpdated.addListener(() => pushInventory());
  chrome.tabs.onCreated.addListener(() => pushInventory());
  chrome.tabs.onRemoved.addListener(() => pushInventory());
  chrome.tabs.onActivated.addListener(() => pushInventory());
  chrome.storage.onChanged.addListener((changes) => {
    if (changes.profile_label) {
      label = changes.profile_label.newValue || "Edge profile";
      send({
        type: "hello",
        profile_id: profileId,
        connection_id: connectionId,
        label,
        account,
      });
    }
  });
  chrome.debugger.onDetach.addListener((source) => {
    attached.delete(source.tabId);
    const r = recordings.get(source.tabId);
    if (r)
      evidence(r.target, "recording_detached", {
        at: new Date().toISOString(),
      });
    recordings.delete(source.tabId);
  });
  chrome.debugger.onEvent.addListener(recordEvent);
  connect();
  setInterval(() => {
    if (port) pushInventory();
  }, 5000);
}
export function setConnection(id) {
  connectionId = id;
}
