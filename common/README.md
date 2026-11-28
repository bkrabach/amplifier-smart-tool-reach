# Common

`reach/` owns the ordinary library, device connection, execution state, browser
control, intelligence, CLI, MCP and helper dashboard. It chooses a native backend
through a small capability interface. Platform implementation details stay in
`platforms/<os>/`.

All caller surfaces use this library. Shared promises live in `contracts/`.
