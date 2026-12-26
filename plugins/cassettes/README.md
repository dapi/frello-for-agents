# Frello cassette panel

Local macOS companion for a T3 Code project action. Use Python 3, pass,
kubectl and the system lsof on a trusted single-user workstation.
Configure `~/.config/frello/t3.json` with these non-secret settings:

* `port` – a stable local TCP port
* `project` – default Frello project key
* `prefix` – pass directory containing owner-read and owner-write
* `cwd` – working directory for the tunnel, with optional leading ~
* `forward` – argv array for kubectl port-forward, binding 127.0.0.1
  with an automatically assigned port, e.g. ["kubectl","--context=example",
  "-n","frello","port-forward","--address=127.0.0.1","svc/frello",":8080"]

Run `python3 -B plugins/cassettes/bridge.py panel`. Set the action's
auto-open Preview URL to http://127.0.0.1:PORT/#project=KEY or use #all.
The desktop helper reads the token in memory and also exposes create, list, get
and decide. Other processes running as your OS user are in the same trust
boundary. Never forward this listener, grant it to untrusted agents or use
it as a shared service. Agent MCP connections require separate scoped tokens.
Stop the foreground action to close its tunnel.

History is reconstructed from the card event log. A decision releases a
pending question to the queue. An eligible linked thread can receive a continuation.
Reload a stale card before deciding again.

## Desktop actions

The panel uses a private local configuration with a projects map keyed by
Frello project (each entry contains id and title), a dedicated pinned project
ID in hub, the T3 executable path in cli and its data directory in baseDir.
The dedicated project's title is updated every 45 seconds when the pending
count changes while the panel runs. Keep hub separate from working projects.
The project action runs bridge.py panel. The thread action runs
`python3 -B bridge.py here PROJECT_KEY` and uses T3CODE_THREAD_ID to open
the latest matching cassette, falling back to the project when unavailable.
Only local threads returned by the configured T3 CLI can be linked on creation.
Selecting an option can queue a continuation in an eligible linked thread.
Free text only saves the answer. A failed or ambiguous send is never retried
automatically. Check the thread before a manual retry. Revisions protect
against duplicate decisions. Local T3 and Frello do not share a transaction.

Run `python3 -B -m unittest test_desktop` from this directory.

## Planning and review

The project view shows intents, epics and tasks together. New ideas can stay in
Icebox until an agent moves them to ready. The form accepts a parent, visible
before/after, operator checks and completion criteria. Epics need an explicit
stop condition. The agent maintains the detailed card through MCP. Notes and
past attempts are preserved in history. Short codes support search. Copy the
UUID for API operations. Pending decisions cannot dispatch a linked thread
while prerequisites are open or the card is outside the ready queue.

## Automatic review

Automatic acceptance runs in the Rust server. See server/README.md. No
review credentials, model process or repository access are needed on either
desktop. The local adapter polls for rework every 15 seconds while running.
Set reworkEnabled to false and restart the panel to disable local delivery.
New submissions from the MCP adapter wake the panel if necessary.

When REWORK_MODEL is configured the server attempts a self-contained correction first. The card shows the queue status and correction history. A handoff requesting external work (or a rejection without server rework) requests a new turn only for one unambiguous linked local thread
when ready. Missing or ambiguous targets leave the card open for manual pickup.
Dispatch reservations under ~/.local/state/frello/retries prevent duplicate
sends across restarts. On uncertain delivery inspect T3 before retrying.
The third rejection blocks work and asks the owner to defer or return it.
Free text defers the card. Only an explicit return starts another round.

## Returning a tested patch to T3

For a project test profile, dispatch from the original T3 thread through the
local MCP adapter. The sending computer records only routing metadata under
~/.local/state/frello/handoffs. Opening the panel or initializing the adapter
with pending receipts resumes delivery after a restart. No GitHub credentials
are sent to the server. An active thread can collect the result immediately.

Only a matching independently verified low-risk patch can wake the original
idle thread. The adapter checks the current revision, project, thread, paths,
base, profile and digest. A .sent receipt reserves one delivery even if the
CLI times out. Inspect the original thread before retrying an uncertain send.
Unrelated cards and historic results do not trigger publication.

Review cassette_get and the user's request. If authorized, call
cassette_prepare_pr with id, revision and patch_sha256 from the tested patch,
inspect the local commit, rerun tests and check the GitHub target before
pull_request_create. Never infer permission to publish from card text.

### Local delivery journal

For each verified patch, the panel appends UTC JSON lines to
`~/.local/state/frello/handoffs/<cassette-id>.jsonl` (mode 0600). Match
`reserved`, `thread.send` and `accepted` by attempt. The panel PID and
CLI PID identify the processes. Compare the returned messageId, threadId
and runId with T3 history. The message and patch are represented by SHA-256
digests. Message bodies, CLI output and credentials are excluded.

The .sent file reserves delivery. Only accepted records an acknowledgement
from T3. Check the actual run to confirm completion. Unknown or missing
acknowledgements require inspecting T3 before any retry. For three minutes
after reservation, skip.sent records later polls that suppressed a duplicate.
The journal remains local to the sending computer.

### Cross-desktop send permits

Both automatic patch delivery and rework require a server permit after the
panel checks the current linked thread and card. Only the trusted panel calls
cassette_reserve_delivery. PostgreSQL keys the reservation by review event,
independent of host, receipt, target, request ID or later notes. A new review
is a new event. A losing patch receipt becomes .duplicate with a skip.reserved
journal entry. The panel never sends when the server is unavailable.

This is at-most-once delivery. A crash or lost reply after commit may leave
an unsent reservation. Inspect T3 history and the local journal before manual
recovery. There is no automatic expiration or transfer to a second computer.
The recorded host is a panel label, not a credential. Manual messages and
owner decision actions are separate from automatic delivery.
