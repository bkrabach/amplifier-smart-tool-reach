import test from "node:test";
import assert from "node:assert/strict";
globalThis.__REACH_EXTENSION_TEST__ = true;
const { execute, setConnection, isDormant, wireChunks } =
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
