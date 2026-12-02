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
