// Injected on demand into one exact document. No page reload or navigation.
export async function pageOperation(command, args = {}) {
  const fail = (code, message) => {
    const e = new Error(message);
    e.code = code;
    throw e;
  };
  let state = globalThis.__amplifierReachPage2;
  if (!state) {
    state = {
      document: crypto.randomUUID(),
      refs: new Map(),
      epoch: 0,
      lastHuman: 0,
      expected: [],
      activitySequence: 0,
    };
    Object.defineProperty(globalThis, "__amplifierReachPage2", {
      value: state,
    });
    for (const name of [
      "pointerdown",
      "pointerup",
      "pointermove",
      "keydown",
      "keyup",
      "wheel",
      "input",
    ])
      addEventListener(
        name,
        (e) => {
          if (!e.isTrusted) return;
          const now = Date.now();
          state.expected = state.expected.filter((item) => item.expires >= now);
          // The browser carries pointer positions and wheel deltas as 32-bit
          // floats in device pixels, so a requested 100.3 arrives as
          // 100.30000305. Numbers match within a hundredth of a CSS pixel.
          const same = (wanted, actual, within) =>
            typeof wanted === "number" && typeof actual === "number"
              ? Math.abs(actual - wanted) <= within
              : actual === wanted;
          // A wheel reports its position in whole pixels, and under page zoom
          // one pixel short of the requested one: it matches within a pixel.
          const within = (key) =>
            e.type === "wheel" && (key === "clientX" || key === "clientY")
              ? 1
              : 0.01;
          const index = state.expected.findIndex(
            (item) =>
              item.type === e.type &&
              Object.entries(item).every(
                ([key, value]) =>
                  key === "expires" ||
                  key === "type" ||
                  same(value, e[key], within(key)),
              ),
          );
          if (index >= 0) {
            state.expected.splice(index, 1);
            return;
          }
          state.lastHuman = now;
          state.activitySequence++;
        },
        { capture: true, passive: true },
      );
  }
  const roots = () => {
    const all = [document];
    for (let i = 0; i < all.length; i++)
      for (const el of all[i].querySelectorAll("*"))
        if (el.shadowRoot) all.push(el.shadowRoot);
    return all;
  };
  const select = (selector) =>
    roots().flatMap((r) => [...r.querySelectorAll(selector)]);
  const name = (el) =>
    el.getAttribute("aria-label") ||
    el.labels?.[0]?.textContent ||
    el.innerText ||
    el.getAttribute("placeholder") ||
    "";
  const signature = (el) =>
    [
      el.tagName,
      el.id,
      el.getAttribute("name"),
      el.getAttribute("type"),
      el.getAttribute("href"),
      name(el).slice(0, 200),
    ].join("|");
  const info = (el) => {
    const b = el.getBoundingClientRect();
    return {
      tag: el.tagName.toLowerCase(),
      role: el.getAttribute("role"),
      text: name(el).slice(0, 1000),
      disabled: !!el.disabled,
      type: el.getAttribute("type"),
      bounds: { x: b.x, y: b.y, width: b.width, height: b.height },
      checked: "checked" in el ? el.checked : null,
    };
  };
  const element = () => {
    if (args.ref) {
      const saved = state.refs.get(args.ref);
      if (
        !saved ||
        saved.epoch !== state.epoch ||
        !saved.el.isConnected ||
        signature(saved.el) !== saved.signature
      )
        fail(
          "stale_reference",
          "Element changed; observe this document again.",
        );
      return saved.el;
    }
    if (!args.selector)
      fail("element_required", "Select an observation ref or unique selector.");
    const els = select(args.selector);
    if (els.length !== 1)
      fail(
        "ambiguous_element",
        `Selector matched ${els.length} elements; select exactly one.`,
      );
    return els[0];
  };
  const mutate = new Set([
    "click",
    "type",
    "key",
    "scroll",
    "back",
    "forward",
    "select",
    "check",
    "hover",
    "focus",
    "rect",
  ]);
  try {
    if (args.page_document && args.page_document !== state.document)
      fail(
        "stale_document",
        "The page was replaced; observe the current document.",
      );
    if (
      mutate.has(command) &&
      Date.now() - state.lastHuman < (args.idle_ms ?? 1000)
    )
      fail(
        "user_active",
        "This page is in use; wait until idle and observe again.",
      );
    if (
      args.observed_activity != null &&
      mutate.has(command) &&
      state.lastHuman > args.observed_activity
    )
      fail(
        "reobserve_required",
        "Human input changed this page; observe before sending new input.",
      );
    const envelope = (value) => ({
      ...value,
      page_document: state.document,
      generation: state.epoch,
      observed_activity: state.lastHuman,
      geometry: {
        viewport_width: innerWidth,
        viewport_height: innerHeight,
        device_scale_factor: devicePixelRatio,
        scroll_x: scrollX,
        scroll_y: scrollY,
      },
      observed_at: new Date().toISOString(),
    });
    if (command === "activity")
      return {
        idle_seconds: state.lastHuman
          ? (Date.now() - state.lastHuman) / 1000
          : null,
        last_activity: state.lastHuman,
        activity_sequence: state.activitySequence,
        visible: document.visibilityState === "visible",
        scope: "page",
        attribution:
          "Exact expected protocol events are matched once; unmatched events interrupt. Identical simultaneous physical events require OS sensing to distinguish.",
      };
    if (command === "expect_input") {
      if (args.clear) state.expected = [];
      // An expectation lasts as long as the request that sends the input, and
      // the sender clears what is left when it finishes. A release is announced
      // when the button goes down; a long drag or a busy page delivers it
      // seconds later, and it must still count as the browser's own.
      const expires = args.until ?? Date.now() + 2000;
      for (const event of args.events || [])
        state.expected.push({ ...event, expires });
      state.expected = state.expected.slice(-128);
      return { pending: state.expected.length };
    }
    if (command === "snapshot" || command === "query") {
      state.epoch++;
      state.refs.clear();
      const els = select(
        args.selector ||
          "button,a,input,textarea,select,[role],[contenteditable=true]",
      );
      const limit = args.limit ?? 500;
      return envelope({
        title: document.title,
        url: location.href,
        text: (document.body?.innerText || "").slice(
          0,
          args.text_limit ?? 30000,
        ),
        elements: els.slice(0, limit).map((el) => {
          const ref = `${state.document}:${state.epoch}:${state.refs.size}`;
          state.refs.set(ref, {
            el,
            epoch: state.epoch,
            signature: signature(el),
          });
          return { ...info(el), ref };
        }),
        total: els.length,
        truncated: els.length > limit,
      });
    }
    if (command === "describe") return envelope(info(element()));
    if (command === "read") {
      const text = document.body?.innerText || "";
      return envelope({
        url: location.href,
        title: document.title,
        text: text.slice(0, args.limit ?? 30000),
        truncated: text.length > (args.limit ?? 30000),
      });
    }
    if (command === "page_state") {
      const storage = (getter) => {
        try {
          const s = getter();
          return {
            status: "ok",
            values: Object.fromEntries(
              Array.from({ length: s.length }, (_, i) => s.key(i)).map((k) => [
                k,
                s.getItem(k),
              ]),
            ),
          };
        } catch (e) {
          return { status: "unavailable", error: String(e) };
        }
      };
      const html = document.documentElement.outerHTML,
        limit = args.html_limit ?? 2000000;
      return envelope({
        url: location.href,
        title: document.title,
        outer_html: html.slice(0, limit),
        outer_html_truncated: html.length > limit,
        forms: [...document.forms].map((f) => ({
          id: f.id,
          fields: [...f.elements].map((el) => ({
            name: el.name,
            type: el.type,
            value: el.type === "password" ? null : el.value,
            checked: el.checked,
          })),
        })),
        local_storage: storage(() => localStorage),
        session_storage: storage(() => sessionStorage),
      });
    }
    if (command === "wait_for" || command === "wait_text") {
      const end = Date.now() + (args.timeout_ms ?? 10000);
      while (Date.now() < end) {
        if (
          command === "wait_for"
            ? select(args.selector).length
            : (document.body?.innerText || "").includes(args.text)
        )
          return envelope({ matched: true });
        await new Promise((r) => setTimeout(r, 100));
      }
      fail(
        "wait_timeout",
        "The selected condition was not observed before the I/O timeout.",
      );
    }
    if (command === "rect") {
      const el = element();
      return envelope({ ...info(el), scroll_unchanged: true });
    }
    const textInputTypes = new Set([
      "text",
      "search",
      "url",
      "tel",
      "email",
      "password",
    ]);
    const constrainedInputTypes = new Set([
      "number",
      "date",
      "time",
      "datetime-local",
      "month",
      "week",
    ]);
    const tagOf = (el) => (el?.localName || el?.tagName || "").toLowerCase();
    const activeElementDeep = () => {
      let current = document.activeElement;
      while (current?.shadowRoot?.activeElement)
        current = current.shadowRoot.activeElement;
      return current;
    };
    const editKind = (el, { trusted = false } = {}) => {
      if (!el || el === document.body || el === document.documentElement)
        return null;
      const tag = tagOf(el);
      if (tag === "input") {
        const inputType = (el.type || "text").toLowerCase();
        if (textInputTypes.has(inputType)) return "input";
        if (constrainedInputTypes.has(inputType)) {
          if (trusted && inputType !== "number") return null;
          return "constrained_input";
        }
        return null;
      }
      if (tag === "textarea") return "textarea";
      if (el.isContentEditable) return "contenteditable";
      return null;
    };
    const requireEditable = (el, explicit, { trusted = false } = {}) => {
      const kind = editKind(el, { trusted });
      if (!kind) {
        if (
          trusted &&
          tagOf(el) === "input" &&
          constrainedInputTypes.has((el.type || "").toLowerCase())
        )
          fail(
            "element_not_editable",
            "Trusted text input is not supported for date/time inputs; use type without trusted.",
          );
        fail(
          explicit ? "element_not_editable" : "element_required",
          explicit
            ? "The selected element is not editable."
            : "There is no editable focused element; focus an input or pass ref/selector.",
        );
      }
      if (el.disabled || el.readOnly || Boolean(el.matches?.(":disabled")))
        fail(
          "element_not_editable",
          "The selected element is disabled or read-only.",
        );
      return kind;
    };
    if (command === "focus") {
      const el = element();
      if (args.editable) {
        const kind = requireEditable(el, true, { trusted: true });
        if (!args.verify_only) el.focus({ preventScroll: true });
        const active = activeElementDeep();
        const activeTag = tagOf(active);
        const focused =
          active === el ||
          (kind === "contenteditable" &&
            active != null &&
            el.contains(active) &&
            active.isContentEditable &&
            activeTag !== "input" &&
            activeTag !== "textarea");
        if (!focused)
          fail(
            "focus_lost",
            "The selected element did not retain focus for text input.",
          );
      } else {
        el.focus({ preventScroll: true });
      }
      return { focused: true };
    }
    if (command === "click") {
      const el = element();
      for (let i = 0; i < (args.count ?? 1); i++) el.click();
      return { delivery: "dom", count: args.count ?? 1 };
    }
    if (command === "type") {
      if (typeof args.text !== "string")
        fail("invalid_arguments", "type requires a string text parameter.");
      const explicit = Boolean(args.ref || args.selector);
      const el = explicit ? element() : activeElementDeep();
      const kind = requireEditable(el, explicit);
      const value =
        (args.append ? (el.value ?? el.textContent ?? "") : "") + args.text;
      if (
        kind === "input" ||
        kind === "constrained_input" ||
        kind === "textarea"
      ) {
        if (kind === "constrained_input" && value !== "") {
          const probe = document.createElementNS(
            "http://www.w3.org/1999/xhtml",
            "input",
          );
          probe.type = (el.type || "text").toLowerCase();
          probe.value = value;
          if (probe.value === "")
            fail(
              "invalid_arguments",
              `Value is not valid for input type ${probe.type}.`,
            );
        }
        const proto =
          kind === "textarea"
            ? HTMLTextAreaElement.prototype
            : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
        if (setter) setter.call(el, value);
        else el.value = value;
      } else {
        el.textContent = value;
      }
      el.dispatchEvent(
        new InputEvent("input", {
          bubbles: true,
          inputType: "insertText",
          data: args.text,
        }),
      );
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { delivery: "dom" };
    }
    if (command === "key") {
      const el = args.ref || args.selector ? element() : document.activeElement;
      for (const type of ["keydown", "keyup"])
        el.dispatchEvent(
          new KeyboardEvent(type, {
            key: args.key || args.keys,
            bubbles: true,
          }),
        );
      return { delivery: "dom", native_shortcut: false };
    }
    if (command === "scroll") {
      const el = args.ref || args.selector ? element() : window;
      el.scrollBy(args.delta_x ?? args.x ?? 0, args.delta_y ?? args.y ?? 500);
      return envelope({ delivery: "dom" });
    }
    if (command === "scroll_info") {
      const el = args.selector ? element() : document.scrollingElement;
      return {
        x: el.scrollLeft,
        y: el.scrollTop,
        height: el.clientHeight,
        total: el.scrollHeight,
      };
    }
    if (command === "restore_scroll") {
      const el = args.selector ? element() : window;
      el.scrollTo(args.x, args.y);
      return { restored: true };
    }
    if (command === "back") {
      history.back();
      return { delivered: true };
    }
    if (command === "forward") {
      history.forward();
      return { delivered: true };
    }
    if (command === "select") {
      const el = element(),
        values = Array.isArray(args.values) ? args.values : [args.values];
      for (const option of el.options)
        option.selected = values.includes(option.value);
      el.dispatchEvent(new Event("change", { bubbles: true }));
      return { values };
    }
    if (command === "check") {
      const el = element();
      if (el.checked !== !!args.checked) el.click();
      return { checked: el.checked };
    }
    if (command === "hover") {
      element().dispatchEvent(new MouseEvent("mouseover", { bubbles: true }));
      return { delivery: "dom" };
    }
    fail("unsupported_action", `Unsupported page action ${command}`);
  } catch (e) {
    return {
      __error: {
        code: e.code || "page_error",
        message: String(e.message || e),
        outcome: [
          "user_active",
          "reobserve_required",
          "stale_reference",
          "stale_document",
          "ambiguous_element",
          "element_required",
          "element_not_editable",
          "invalid_arguments",
        ].includes(e.code)
          ? "not_started"
          : mutate.has(command)
            ? "unknown"
            : "failed",
      },
    };
  }
}
