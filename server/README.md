# Frello cassette server

This fork adds an independent Rust server for the claim → proof → independent
review workflow. The upstream local CLI remains separate. The server has no
SQLite dependency and does not import CLI data.

Build inside this directory with `cargo build --locked --release`.
Provide PGHOST (matching the certificate), PGDATABASE, PGUSER, PGPASSWORD,
PG_CA (PEM trust anchor), and IDENTITIES (JSON array from a secret manager).
Each identity has a unique actor string, a unique random token (at least
32 bytes), a projects array of exact keys and a read_only boolean.
Reserve the wildcard project "*" for trusted operators. The database role
needs DDL rights in its own schema. Startup installs schema.sql.

Serve behind a private network boundary on TCP 8080. Protect traffic with
TLS or a secure tunnel across untrusted links. The stateless Streamable HTTP
endpoint accepts JSON-RPC POST /mcp with Authorization Bearer and no Origin.
Use a backend client. GET /ready probes the database. Browser requests with
Origin are denied. Notifications return 202. No sessions or SSE are required.

* cassette_list accepts project, limit (default 50, maximum 100), after.
  Read structuredContent.items and pass next as after until null. ID order,
  no snapshot guarantee. List excludes evidence and history.
* cassette_get accepts id and returns the card including event history.
* cassette_create requires project and title, accepts human, agent, acceptance
  and threads (up to 32 opaque string IDs or links).
* cassette_edit patches these descriptive fields on an open card.
* cassette_claim acquires an open card or replaces an expired claim.
  Repeat with the current revision to renew a 30 minute lease.
* cassette_submit requires an active claim by the caller and UTF-8 evidence
  (up to 32768 bytes). SHA-256 covers the exact bytes. Use references for
  large artifacts. Verification of external content is the reviewer's job.
* cassette_verify requires a different identity, boolean pass and a nonempty
  verdict. Failure reopens the card and retains prior evidence in history.

All existing-card writes require id and current revision. On conflict read
again before deciding whether to retry. Check JSON-RPC errors and isError.
The state sequence is open → claimed → submitted → verified. Projects are
immutable. Writers within a project are peers, so issue separate credentials
to distinct trust principals. Tokens are loaded only at startup.

Run `python3 smoke.py` against a disposable deployment with MCP_URL,
READER (global read only), WORKER and REVIEWER (smoke-a), OTHER (smoke-b)
in the process environment. Re-run with the printed card UUID after restart.

## Human decisions

Create or edit with `question`, 1–8 distinct `options` (recommended first),
and optional `recommendation` to block claims until a decision. `info` is
supplementary text and `plan` is a list of steps. A writer explicitly given
`may_decide: true` can use `cassette_decide` with id, revision and either
`choice` (one offered string) or `reply` (free text). A reply is an instruction
to interpret, never blanket approval. The card returns to the available queue.
No external command runs. Changing approved instructions requires a new question.

## Planning a cassette

Existing cards default to a ready task. Use cassette_create or cassette_edit
with kind (intent, epic, task), phase (idea, forming, icebox, ready, cancelled),
parent UUID, depends_on UUIDs or supersedes (traceability only). Epics require
a kill_test. Links stay in one project. Parents wait for all non-cancelled
children and explicit prerequisites must be verified. No auto-approval of epics.
Use cassette_list with ready_only=true and sort by priority_score (priority
1–5, age in days capped at 30, less 5 per failure capped at 30). Short CAS
codes are display hints. Use full UUIDs with the API.

Capture story, before, after, operator_checks, checklist, sources, tags,
skills, preconditions, files, checks, constraints, required_caps, risk,
points and budget_tok. List fields contain distinct strings. Checks and
capability requirements are instructions, never commands run by the service.
Estimates and cumulative tokens_used are self-reported, not billing limits.

cassette_note adds text and optional source, approach and reason. History
retains every note. The latest eight failed approaches appear in dead_paths.
Use cassette_progress with completed (all checked labels so far) and optional
cumulative tokens_used. It preserves the lease. Send all labels before or
with cassette_submit. Independent review remains mandatory. Three consecutive
rejections block claims until explicit replanning via edit with phase=ready.
cassette_reopen requires a reason. It marks downstream work in progress,
submitted or verified as stale, releases leases and preserves history. Replan
with phase=ready once inputs are reviewed. An existing human decision requires
a new question when editing instructions.

For a disposable deployment, PGPORT defaults to 5432 and FRELLO_LISTEN to
0.0.0.0:8080. Smoke tests create additional fixtures in both test projects.

## Background acceptance

Set REVIEW_URL to an internal OpenAI-compatible chat completions endpoint and
REVIEW_MODEL to a structured-output model. Leave REVIEW_URL unset to pause
consumption. No client access token is required by the internal verifier.
It accepts only the current revision via the same verify transition as MCP.

PostgreSQL stores submitted work and leases. A worker checks every eight
seconds, leases one eligible submission for three minutes, validates SHA-256,
and sends only the criteria, selected task fields and submitted evidence.
A stale revision cannot be accepted. A crash, transport error or malformed
output lets the lease expire without counting as a failed review.
The model has no checkout, filesystem, network tools or chat history. Include
actual outputs, relevant excerpts or test summaries rather than local paths.
Desktop clients deliver persisted retry requests when their T3 host is online.

## Server-side correction

Set REWORK_MODEL alongside REVIEW_URL and REVIEW_MODEL. For new automatic
returns the frello-rework worker leases an open ready card, checks the latest
submission digest and uses the same restricted payload as the verifier.
It can redo calculations, analysis and text entirely contained in a card.
It cannot run commands, read a repository, impersonate a T3 session or
act on external systems. High risk and missing inputs trigger a note and
the existing desktop handoff. No command from a card is executed.

A correction is published directly as a single cassette_submit event under
the project lock with a revision check. The original submit remains in history.
Manual claims and edits supersede pending corrections. Only the independent
reviewer can accept a correction. The third rejection still escalates.
Unset REWORK_MODEL to pause pending jobs and route new returns to clients.

## Isolated code work

An operator binds one CODE_PROJECT to one CODE_RUNNER containing the
allowed Python sources from a fixed revision. No repository URL or command
is taken from a task. Create a low-risk task with risk=low and files set to
one to six exact existing project-relative Python paths. Claim it, then use
cassette_code with id and revision to queue a first implementation. To send
only a rejected submission to this worker, set required_caps to include
server-code when creating the task and submit normally.

The coding model receives the project snapshot, selected task fields and
last submission if any. Up to three proposed edits are tested per job.
The runner applies exact replacements to a fresh copy. It runs the original
tests against edited code and then the candidate suite. The worker stores a
unified diff, base revision, and test output in the submission for independent
review. Review the diff, check the base, run git apply --check and rerun
tests before merging. The service never writes to the remote. A claim or
edit supersedes a queued task. Gateway errors leave a ten-minute lease.
The current runner supports plugins/cassettes/*.py and Python unittest only.

## Per-task source snapshots

For additional repositories, a trusted, project-bound MCP adapter may include a
fleet object in tools/call params._meta on cassette_code, or on cassette_submit
for server-code tasks. It contains repo, base (40-character Git commit ID) and
files (UTF-8 text keyed by exact relative path). The adapter must check the
checkout, approved paths and Git remote and scan for secrets before transmission.
Do not send unapproved private material. Never accept caller-supplied metadata
as an alternative to those checks.

CODE_FLEET is a whitespace-separated set of SHA-256 digests of the scoped
project key, a newline, then the registered repository ID. These are routing
checks, not credentials. The server requires an active lease, low risk, a
matching binding, and exact file-set equality (1–6 files, no extra context).
The source column is separate from events and public card data. Successful
verification, a manual reclaim, edit or handoff clears the input snapshot.
Evidence and the patch are retained in project history. A blocked job can
retain its snapshot while waiting for an owner decision.

The runner edits in memory and checks syntax for supported languages or text
format for supported documents. It never executes code from fleet snapshots.
This differs from the built-in panel profile, which uses a pinned image and
runs Python tests. The Git base is supplied by the adapter. Always review
patches and test in the owning project before applying or publishing.

The panel-only cassette_reserve_delivery operation validates the project,
linked thread reference, revision and delivery type under a card row lock.
The unique delivery_reservations.review_id points to the latest verification
event. The transaction commits before returning granted=true, never advances
the card revision and never returns a second grant. Preserve this table with
the event history on backup and restore. Deploy the server before the panels.
