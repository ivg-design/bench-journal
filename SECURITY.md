# Security

## Reporting
Please report security problems privately through GitHub's "Report a vulnerability" (Security tab) on this
repository rather than in a public issue.

## Design
- **Localhost only.** The server binds to 127.0.0.1 and has no authentication. Do not expose port 8787 to a
  network or put it behind a reverse proxy.
- **Supply guards live in the server**, so every client (UI, `benchctl`, scripts) gets the same checks:
  more than 20 V is always refused, with no override in the driver, the server, the API, the CLI or the UI; current
  is capped at 5.1 A;
  protection thresholds are range- and sanity-checked; turning the output on takes two steps (prepare, then
  confirm within 30 s with the token) and is followed by a fresh read-back. OFF invalidates pending confirmations
  and takes priority over queued writes. A missing read-back leaves the actual output state unknown.
  The 2C23T enable-control gate is off at every server start.
- **Serial ports.** A driver picks its port by USB VID:PID, never opens a port another process holds, and opens
  it exclusively. The 2C23T driver has no firmware, flash or raw commands.
- **GitHub sync tokens** are stored only in the macOS Keychain (service "Bench Journal"). They are never written
  to config files, logs, git remotes, the timeline or `benchctl` output. Projects that select a token share one
  Keychain entry. The UI flag on credential requests is a client convention. Git reads credentials through
  `GIT_ASKPASS`. New repositories are private unless public is confirmed explicitly.
  Sync never force-pushes; a diverged remote stops sync and is shown.
- **Agent API.** Anything on the machine that can reach 127.0.0.1 can drive the bench within the guards above.
  Requests with a foreign `Origin` or `Host` header are refused (browser pages and DNS rebinding can't reach it).
  Credential entry, repository creation and linking are refused unless the request carries the UI's `X-Bench-UI`
  header. That keeps cooperating agents and `benchctl` out of credentials; it is not a defence against hostile code
  running as your user, which could send the header too. No endpoint ever returns a stored token.
