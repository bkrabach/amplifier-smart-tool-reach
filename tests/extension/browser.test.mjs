import test from "node:test";
import assert from "node:assert/strict";
globalThis.__REACH_EXTENSION_TEST__ = true;
const { connect, execute, setConnection, isDormant, wireChunks } =
  await import("../../common/amplifier_reach/extension/background.js");
function request(
  command,
  args = {},
  target = { tab_id: 1, window_id: 2, document_id: "original" },
) {
  return {
    id: crypto.randomUUID(),
    connection_id: "test",
    command,
    args,
    target,
    expires_at: Date.now() / 1000 + 10,
  };
}
function browser(tab = { id: 1, windowId: 2, status: "complete" }) {
  let calls = [];
  globalThis.chrome = {
    tabs: {
      get: async () => tab,
      reload: async () => calls.push("reload"),
      query: async () => [tab],
    },
    webNavigation: {
      getFrame: async () => ({ documentId: "original", frameId: 0 }),
    },
    debugger: {
      attach: async () => calls.push("attach"),
      sendCommand: async (_t, method) => {
        calls.push(method);
        return { data: "mhtml" };
      },
    },
    scripting: {
      executeScript: async () => [
        { result: { text: "unsaved", document_id: "original" } },
      ],
    },
  };
  setConnection("test");
  return calls;
}
test("dormant metadata does not attach, reload or inject", async () => {
  const calls = browser({ id: 1, windowId: 2, discarded: true });
  await assert.rejects(
    execute(request("mhtml")),
    (e) => e.code === "would_wake",
  );
  await assert.rejects(
    execute(request("read")),
    (e) => e.code === "would_wake",
  );
  assert.deepEqual(calls, []);
  assert.equal(isDormant({ frozen: true }), true);
});
test("stale window and document fail before effects", async () => {
  const calls = browser();
  await assert.rejects(
    execute(request("mhtml", {}, { tab_id: 1, window_id: 9 })),
    (e) => e.code === "stale_window",
  );
  await assert.rejects(
    execute(
      request("read", {}, { tab_id: 1, window_id: 2, document_id: "replaced" }),
    ),
    (e) => e.code === "stale_document",
  );
  assert.deepEqual(calls, []);
});
test("ordinary live read is injection only and preserves auto-discard", async () => {
  const calls = browser();
  assert.equal((await execute(request("read"))).text, "unsaved");
  assert.deepEqual(calls, []);
});
test("tab metadata forwards incognito as a boolean", async () => {
  for (const incognito of [true, false, undefined]) {
    browser();
    chrome.tabs.create = async () => ({ id: 3, windowId: 2, incognito });
    const metadata = await execute(request("tab_open"));
    assert.equal(metadata.incognito, Boolean(incognito));
  }
});
test("expired request is not replayed", async () => {
  browser();
  const r = request("read");
  r.expires_at = 0;
  await assert.rejects(execute(r), (e) => e.code === "expired");
});
test("artifact transport chunks preserve unicode", () => {
  const v = { data: "💻".repeat(400000) },
    pieces = wireChunks(v);
  assert.ok(pieces.length > 1);
  assert.deepEqual(JSON.parse(pieces.map((p) => p.data).join("")), v);
  assert.ok(pieces.every((p) => JSON.stringify(p).length < 1024 * 1024));
});
function nativePort() {
  // As in Chromium, disconnect() never fires onDisconnect on the calling end.
  const port = {
    sent: [],
    disconnected: false,
    onMessage: { addListener: (listener) => (port.deliver = listener) },
    onDisconnect: { addListener: () => {} },
    postMessage(message) {
      if (port.disconnected)
        throw new Error("Attempting to use a disconnected port object.");
      port.sent.push(message);
    },
    disconnect: () => (port.disconnected = true),
  };
  return port;
}
test("helper-requested disconnect leaves the profile able to reconnect", async () => {
  browser();
  const ports = [];
  chrome.storage = {
    local: {
      get: async () => ({ profile_id: "profile" }),
      set: async () => {},
    },
  };
  chrome.windows = { getAll: async () => [] };
  chrome.runtime = {
    connectNative: () => ports[ports.push(nativePort()) - 1],
    getManifest: () => ({ version: "test" }),
  };
  await connect();
  assert.equal(ports[0].sent[0].type, "hello");
  // The native host sends this when the local helper stops, e.g. for a restart.
  await ports[0].deliver({
    disconnect: true,
    reason: "local_helper_unavailable",
  });
  assert.equal(ports[0].disconnected, true);
  await connect(); // the next reconnect alarm
  assert.equal(ports.length, 2);
  assert.equal(ports[1].sent[0].type, "hello");
  assert.notEqual(
    ports[1].sent[0].connection_id,
    ports[0].sent[0].connection_id,
  );
});
test("a new tab group is created in the selected tab's own window", async () => {
  const calls = browser({ id: 1, windowId: 2, status: "complete" });
  chrome.tabs.group = async (options) => calls.push(options) && 7;
  assert.deepEqual(await execute(request("tab_group")), { group_id: 7 });
  await execute(request("tab_group", { group_id: 7 }));
  assert.deepEqual(calls, [
    { tabIds: [1], createProperties: { windowId: 2 } },
    { tabIds: [1], groupId: 7 },
  ]);
});

test("pointer input to a hidden page is refused before the debugger attaches", async () => {
  const calls = browser();
  let visible = false;
  chrome.scripting.executeScript = async ({ args: [command] }) => [
    {
      result:
        command === "activity"
          ? {
              idle_seconds: null,
              last_activity: 0,
              activity_sequence: 0,
              visible,
            }
          : {
              geometry: { viewport_width: 800, viewport_height: 600 },
              pending: 0,
            },
    },
  ];
  for (const [command, args] of [
    ["click", { x: 80, y: 70 }],
    ["hover", { x: 80, y: 70 }],
    [
      "drag",
      {
        path: [
          { x: 10, y: 10 },
          { x: 60, y: 10 },
        ],
      },
    ],
    ["scroll", { origin: { x: 80, y: 70 }, delta_y: 200 }],
  ])
    await assert.rejects(
      execute(request(command, args)),
      (e) => e.code === "page_hidden" && e.outcome === "not_started",
      command,
    );
  assert.deepEqual(calls, []);
  // Text input is not held for a hidden page.
  await execute(
    request("type", { selector: "#field", text: "a", trusted: true }),
  );
  assert.deepEqual(calls, ["attach", "Input.insertText"]);
  // A visible page takes the same click as before.
  visible = true;
  calls.length = 0;
  await execute(request("click", { x: 80, y: 70 }));
  assert.ok(calls.includes("Input.dispatchMouseEvent"));
});
// A browser whose page can be changed while a scroll waits for its wheel.
function scrolling(afterWheel, script) {
  const world = {
    tab: { id: 1, windowId: 2, status: "complete" },
    document: "original",
    sequence: 3,
    pending: 0,
  };
  globalThis.chrome = {
    tabs: {
      get: async () => {
        if (world.closed) throw new Error("No tab with id: 1.");
        return world.tab;
      },
      query: async () => [world.tab],
    },
    webNavigation: {
      getFrame: async () => ({ documentId: world.document, frameId: 0 }),
    },
    debugger: {
      attach: async () => {},
      sendCommand: async (_tab, _method, args) => {
        if (args?.type === "mouseWheel")
          setTimeout(() => afterWheel(world), 30);
        return {};
      },
    },
    scripting: {
      executeScript: async ({ target, args: [command, a] }) => {
        if (target.documentIds[0] !== world.document)
          throw new Error("No document with id " + target.documentIds[0]);
        const own = script?.(world, command);
        if (own !== undefined) return own;
        if (command === "activity")
          return [
            {
              result: {
                idle_seconds: 100,
                last_activity: 1,
                activity_sequence: world.sequence,
                visible: true,
              },
            },
          ];
        if (command === "expect_input") {
          world.pending = a.clear ? 0 : world.pending + (a.events || []).length;
          return [{ result: { pending: world.pending } }];
        }
        return [
          {
            result: {
              geometry: { viewport_width: 1000, viewport_height: 800 },
              bounds: { x: 0, y: 0, width: 10, height: 10 },
            },
          },
        ];
      },
    },
  };
  setConnection("test");
  return world;
}
const wheel = { origin: { x: 150, y: 200 }, delta_y: 120 };
test("a scroll whose page leaves while it waits for its wheel is delivered", async () => {
  for (const leave of [
    (world) => (world.document = "next"),
    (world) => (world.closed = true),
  ]) {
    scrolling(leave);
    assert.deepEqual(await execute(request("scroll", wheel)), {
      delivery: "cdp",
    });
  }
  // A target named without its document resolves to the page that is there now.
  scrolling((world) => {
    world.document = "next";
    world.sequence = 0;
    world.pending = 0;
  });
  assert.deepEqual(
    await execute(
      request(
        "scroll",
        { ...wheel, selector: "body" },
        { tab_id: 1, window_id: 2 },
      ),
    ),
    { delivery: "cdp" },
  );
});
test("a scroll still fails for anything other than its page leaving", async () => {
  const seen = (world) => world.pending--;
  for (const [code, afterWheel, script] of [
    // The tab was dragged into another window: the page has not left.
    ["stale_window", (world) => (world.tab = { ...world.tab, windowId: 9 })],
    ["would_wake", (world) => (world.tab = { ...world.tab, discarded: true })],
    // A person used the page while the scroll waited.
    ["activity_interrupted", (world) => world.sequence++],
    [
      "page_error",
      (world) => (seen(world), (world.broken = true)),
      (world, command) =>
        world.broken && command === "activity"
          ? [{ result: { __error: { code: "page_error", message: "boom" } } }]
          : undefined,
    ],
  ]) {
    scrolling(afterWheel, script);
    await assert.rejects(
      execute(request("scroll", wheel)),
      (e) => e.code === code,
      code,
    );
  }
  // A mistake in the extension itself is not mistaken for a page that left.
  scrolling(
    (world) => (seen(world), (world.broken = true)),
    (world, command) => {
      if (world.broken && command === "activity")
        throw new TypeError("not a function");
    },
  );
  await assert.rejects(
    execute(request("scroll", wheel)),
    (e) => e instanceof TypeError,
  );
});
test("eval maps script to expression and rejects missing or conflicting expressions before attaching", async () => {
  const sent = [];
  const calls = browser();
  chrome.debugger.sendCommand = async (_t, method, params) => {
    calls.push(method);
    sent.push({ method, params });
    return { result: { value: 42 } };
  };
  await execute(request("eval", { expression: "21 * 2" }));
  await execute(request("eval", { script: "40 + 2" }));
  await execute(request("eval", { expression: "42", script: "42" }));
  assert.deepEqual(
    sent.map((entry) => entry.params.expression),
    ["21 * 2", "40 + 2", "42"],
  );
  calls.length = 0;
  for (const bad of [
    {},
    { expression: "" },
    { script: "" },
    { expression: 123 },
    { script: null },
    { expression: "1", script: "2" },
  ]) {
    await assert.rejects(
      execute(request("eval", bad)),
      (e) => e.code === "invalid_arguments" && e.outcome === "not_started",
    );
  }
  assert.deepEqual(calls, []);
});
test("type rejects missing or non-string text before attaching or injecting", async () => {
  const calls = browser();
  let injected = 0;
  chrome.scripting.executeScript = async () => {
    injected++;
    return [{ result: {} }];
  };
  for (const args of [
    {},
    { text: undefined },
    { text: null },
    { text: 123 },
    { selector: "#name", trusted: true },
    { selector: "#name", text: 42, trusted: true },
  ]) {
    await assert.rejects(
      execute(request("type", args)),
      (e) => e.code === "invalid_arguments" && e.outcome === "not_started",
    );
  }
  assert.deepEqual(calls, []);
  assert.equal(injected, 0);
});
test("trusted type upgrades post-focus verification failures from not_started to unknown", async () => {
  const calls = browser();
  let focusCalls = 0;
  chrome.scripting.executeScript = async ({ args: [command, args] }) => {
    if (command === "activity")
      return [
        {
          result: {
            idle_seconds: 10,
            last_activity: 0,
            activity_sequence: 0,
            visible: true,
          },
        },
      ];
    if (command === "expect_input") return [{ result: { pending: 1 } }];
    if (command === "focus") {
      focusCalls++;
      if (args.verify_only)
        return [
          {
            result: {
              __error: {
                code: "element_not_editable",
                message: "The selected element is disabled or read-only.",
                outcome: "not_started",
              },
            },
          },
        ];
      return [{ result: { focused: true } }];
    }
    return [{ result: {} }];
  };
  await assert.rejects(
    execute(request("type", { selector: "#mut", text: "hi", trusted: true })),
    (e) => e.code === "element_not_editable" && e.outcome === "unknown",
  );
  assert.equal(focusCalls, 2);
  assert.ok(!calls.includes("Input.insertText"));
});
test("trusted type reports unknown when request expires after Input.insertText", async () => {
  browser();
  const req = request("type", { selector: "#field", text: "hi", trusted: true });
  chrome.scripting.executeScript = async ({ args: [command] }) => {
    if (command === "activity")
      return [
        {
          result: {
            idle_seconds: 10,
            last_activity: 0,
            activity_sequence: 0,
            visible: true,
          },
        },
      ];
    if (command === "expect_input") return [{ result: { pending: 1 } }];
    return [{ result: { focused: true } }];
  };
  chrome.debugger.sendCommand = async (_t, method) => {
    if (method === "Input.insertText") req.expires_at = 0;
    return {};
  };
  await assert.rejects(
    execute(req),
    (e) => e.code === "expired" && e.outcome === "unknown",
  );
});
test("screenshot detail='fast' uses scaled document-relative CDP JPEG clip and caps wide Retina viewports", async () => {
  browser();
  const cdpCalls = [];
  chrome.scripting.executeScript = async ({ args: [command] }) => {
    if (command === "read") {
      return [
        {
          result: {
            document_id: "doc-1",
            geometry: {
              viewport_width: 1728,
              viewport_height: 1080,
              device_scale_factor: 2,
              scroll_x: 120,
              scroll_y: 450,
            },
          },
        },
      ];
    }
    return [{ result: {} }];
  };
  chrome.debugger.sendCommand = async (_t, method, params) => {
    cdpCalls.push({ method, params });
    if (method === "Page.captureScreenshot") return { data: "ZmFrZQ==" };
    return {};
  };
  const out = await execute(request("screenshot", { detail: "fast" }));
  assert.equal(out.media_type, "image/jpeg");
  assert.equal(out.route, "cdp");
  const shot = cdpCalls.find((c) => c.method === "Page.captureScreenshot");
  assert.ok(shot);
  assert.equal(shot.params.format, "jpeg");
  assert.equal(shot.params.quality, 80);
  // Document-relative clip preserves scroll offsets and caps Retina wide viewports to <= 1440px:
  // min(1, 1440 / 1728) / 2 == 0.416666...
  assert.equal(shot.params.clip.x, 120);
  assert.equal(shot.params.clip.y, 450);
  assert.equal(shot.params.clip.width, 1728);
  assert.equal(shot.params.clip.height, 1080);
  assert.ok(Math.abs(shot.params.clip.scale - (1440 / 1728) / 2) < 1e-9);
  assert.deepEqual(out.geometry.target_rect, { x: 0, y: 0, width: 1728, height: 1080 });
});
test("screenshot detail='fast' on visible_tab uses jpeg and invalid detail fails closed", async () => {
  browser();
  const prevGet = chrome.tabs.get;
  chrome.tabs.get = async (id) => ({ ...(await prevGet(id)), active: true });
  let visibleArgs = null;
  chrome.tabs.captureVisibleTab = async (_wid, opts) => {
    visibleArgs = opts;
    return "data:image/jpeg;base64,ZmFrZQ==";
  };
  chrome.scripting.executeScript = async ({ args: [command] }) => {
    if (command === "read") {
      return [
        {
          result: {
            document_id: "doc-1",
            geometry: {
              viewport_width: 1200,
              viewport_height: 800,
              device_scale_factor: 2,
              scroll_x: 0,
              scroll_y: 0,
            },
          },
        },
      ];
    }
    return [{ result: {} }];
  };
  const out = await execute(
    request("screenshot", { capture_hidden: false, detail: "fast" }),
  );
  assert.equal(out.media_type, "image/jpeg");
  assert.deepEqual(visibleArgs, { format: "jpeg", quality: 80 });
  await assert.rejects(
    execute(request("screenshot", { detail: "ultra" })),
    (e) => e.code === "invalid_request",
  );
});
