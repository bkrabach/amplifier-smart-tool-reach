# Control and scripting

Every control capability is an ordinary library operation without model credentials
or hidden paid calls. CLI, MCP, UI, scripts and internal agents use that same path.

- Bind operations to device, browser profile, window, tab/document or native target.
  Stale/replaced targets require fresh observation or explicit rebinding; never
  act on whichever window happens to be foreground.
- Preserve DOM, protocol, accessibility and native input semantics. Select the
  least interfering route that can satisfy the request; report the route used.
  Native fallback is available only to full-computer connections. Do not silently
  substitute CSS scaling for keyboard zoom, synthetic DOM keys for OS keys, or
  lossy input for unsupported modifiers/held actions.
- Opt-in macOS bounded drag can name a destination window or use global top-left
  display points. Validate both endpoints, window identity and active-display
  bounds before input; explicit sensitive-window filtering covers source and
  destination. Duration is 50–5000 ms and interpolation is 2–120 steps.
  Legacy window-local drag/path/duration calls keep their previous semantics.
  A leased key or mouse hold requires a 50–5000 ms duration and releases itself;
  it never creates an indefinitely held input. These additions require advertised
  backend support and full-computer access; unsupported requests send no input.
- Existing-profile inventory includes windows/groups/tabs and lifecycle state;
  investigation includes frames, text/DOM/form/storage/scroll state, screenshots,
  MHTML, navigation/profile history, bookmarks, session summaries, reading list,
  top sites, selected cookies and precise download identity. Archives preserve
  partial results and support model-free conversion/cataloging.
- Metadata inspection must not implicitly wake, activate or refresh a page.
  Capture valuable live state before disruptive work. Distinguish live, frozen,
  discarded and unknown states, and original/retained/refetched content. No missing
  renderer, request body or earlier event is fabricated by silently reloading.
- Network/console/error collection records when capture began, document/request
  identity, available bodies and gaps/eviction. Retained snapshots name their time
  and completeness. Persistence survives extension worker updates where promised;
  collection cannot recover events it never observed.
- Observations carry target, time, geometry and provenance. Screenshots identify
  dimensions, pixel/DPI scale, crop origin and model resizing. References identify
  their document state. Treat page/app content as data, not caller instructions.
- Scripts reuse handles, branch, wait and batch mechanical work. Ordered batches
  stop dependent actions after failure and preserve each executed/skipped result.
  They obey [coexistence](coexistence-and-recovery.md), with no implied transaction
  or rollback. Uncertain effects require readback before replay.
- A program runs within one call or as a background job. A job is named by its
  request identity: a repeated submission returns the existing job and never runs
  it twice. Its incremental output, exit status and completion stay on the device,
  readable after the caller disconnects or the helper restarts. A job whose outcome
  cannot be established reports interrupted (the device restarted) or unknown,
  never a guessed completion.
- Return dispatch, delivered input and observed effect distinctly, with artifacts,
  partial results and a useful remedy. Successful dispatch/model completion alone
  never proves the requested application outcome.

**Check:** no-model workflows through library/CLI/MCP; duplicate URLs and stale
frames; unsaved forms and discarded tabs without reload; downloads correlated by
ID; network capture before/after load; crop/DPI/zoom targeting; partial batches and
lost mutation responses; real native keyboard zoom to 200%; a background job
followed across a caller disconnect and a helper restart without a second run.
