# Private QX VLESS Node Health Manager

A private-repository-oriented GitHub Actions job that checks a fixed 50-node Quantumult X subscription, retains exactly ten slots for each of HK/TW/SG/US/DE, and publishes a complete replacement file only after the whole set is valid.

## Safety and behavior

- The health workflow remains remotely `disabled_manually`. The schedule below describes the checked-in configuration, not an enabled production job. This round is a local candidate only; do not enable, dispatch, or rerun it remotely as part of this change.
- The checked-in workflow schedules an ordinary health run at `17 21 * * *` UTC (05:17 Asia/Shanghai, once daily). The former scheduled full-pool rebuild is paused; `rebuild_best=true` remains configured for manual dispatch, but is not permission to execute it.
- Pull requests and pushes to `main` run a separate read-only validation workflow (tests, compile, dependency check, wheel build); it has no secrets and never invokes the health manager.
- The manual `preflight` workflow fetches and validates only the subscription and anonymous local state. It uses `SUBSCRIPTION_URL` alone, has read-only repository permissions, and never probes nodes, calls the maintenance endpoint, or writes state. It reports only counts and safe phase/error codes.
- Scheduled health runs deliberately pass `--force-replace-failed`, so they can replace a node after one failed round. A manual run retains the two-consecutive-failure threshold unless `force_replace_failed=true` is explicitly selected.

- GitHub Actions dependencies are pinned to full commit SHAs (with their release tags retained as comments) so a movable tag cannot silently change the workflow's action code.
- The workflow also supports manual `force_replace_failed` and phone-confirmed `force_slots` overrides. `force_slots` is passed to the shell as an environment variable rather than interpolated into the script.
- Parses native QX `vless = ...` lines with `password`, `obfs=wss`, `obfs-host`, `obfs-uri`, and `tag`.
- Requires exactly slots 01–10 HK, 11–20 TW, 21–30 SG, 31–40 US, and 41–50 DE.
- Ordinary health checks require three successful Google 204 probes and stop immediately on the first failure. Up to eight nodes are checked concurrently. A subscription may use one entry endpoint for multiple logical nodes when their WebSocket paths differ; the logical identity is `entry endpoint + WebSocket path`.
- A failed node is retained after its first failed round. Its stable state key is lower-cased `entry endpoint|WebSocket path`. It is eligible for replacement after its second consecutive failed round. A success resets the counter.
- Manual `force_replace_failed=true` lowers the eligibility threshold for that invocation only; every replacement candidate must still pass its own probe.
- Candidate lists come from `wanwushequ/cfyxip/random-region/{HK,TW,SG,US,DE}/100.txt`. HK/TW/SG/DE lines must contain HKG/TPE/SIN/FRA respectively. US accepts any listed US source entry because the requested policy is “any US”. Ordinary replacements exclude existing endpoints.
- Full-pool rebuild (`--rebuild-best` / manual `rebuild_best=true`) combines current endpoints with source candidates, deduplicates them, and caps each region at 100 entries. It benchmarks with at most 12 workers and exactly three complete WSS + VLESS + inner TLS + Google `HEAD /generate_204` attempts per endpoint (12 seconds maximum per attempt).
- Rebuild ordering is stability first (successful attempts descending), then nearest-rank p95/worst latency ascending, then median latency ascending, with endpoint text only as a deterministic final tie-break. Only 3/3 results are eligible. The top ten unique endpoints per region are assigned fixed slots 01–50, with no endpoint duplicated globally.
- Generated paths are `/region-auto/{region}{index}`, for example `/region-auto/HK01`.
- The maintenance endpoint receives JSON `{add_txt, expected_sha256, report}` using `Authorization: Bearer ...`. The client accepts a publication only after HTTP success and a JSON acknowledgement of `{success: true, count: 50, sha256: <matching digest>}`; a missing or mismatched acknowledgement leaves local health state unchanged.
- If any ordinary slot cannot be filled or the logical-slot shape is invalid, no maintenance POST occurs. The CLI logs anonymous slots/healthy/failed/replaced/shape_valid counts and failed region/index pairs, never endpoint data; persisted failure state is not advanced. GitHub Actions does not commit files when the process exits nonzero.
- Before publishing a complete result, the CLI emits an anonymous readiness summary. A timeout, HTTP error status, invalid JSON ACK or digest mismatch is reported with a stable safe code; the client never logs response bodies or credentials and never automatically retries. An uncertain ACK must be reconciled before rerunning.

- Rebuild reports are anonymous: per-region `pool_checked`, `eligible`, `selected`, and aggregate selected latency statistics only. Endpoint strings, full URIs, and UUIDs are never included; the complete candidate/selected lists remain in process memory only.
- Console output contains aggregate counts, anonymous region/index, and publication metadata (random attempt ID, payload digest, byte/line counts). The digest is a configuration fingerprint, not encryption. It never intentionally logs subscription content, UUID credentials, full node URIs, maintenance token, or candidate endpoint credentials.
- On failure, the CLI reports a fixed processing stage and, for known input-validation failures, a stable non-sensitive error code. It never prints exception text or rejected input; this helps distinguish parse/state/check/publish/persist failures without exposing subscription data.
- The concurrency group queues overlapping scheduled/manual runs instead of cancelling the active run. The checkout is full-depth because the last step commits and pushes only anonymous state/status files.

## Anonymous publication receipts and failure handling

The CLI accepts `--receipt-dir` (default `diagnostics/publication`). Each publication attempt uses an independent random UUID hex attempt ID and writes `publication-<uuidhex>.json` in that directory. The attempt ID is not a payload digest: identical payloads on separate attempts must still have different IDs. Preflight or failures before publication need not produce a receipt. Do not commit receipts.

Receipts use a strict metadata-only field whitelist:

| Field | Meaning |
|---|---|
| `schema_version` | Receipt format version |
| `attempt_id` | Independent random UUID hex identifier for this publication attempt |
| `payload_sha256` | SHA-256 of the exact UTF-8 encoded publication payload bytes, not JSON serialization, an endpoint hash, or a normalized body |
| `payload_bytes` | Length of those exact UTF-8 payload bytes |
| `nonempty_lines` | Count of nonempty payload lines; no line content |
| `created_at`, `updated_at` | UTC timestamps; update time is present when recorded |
| `phase` | `prepared`, `attempting`, or `finished` |
| `publication_ack` | `not_sent`, `unconfirmed`, or `confirmed`, as supported by available evidence |
| `code` | Optional allowlisted, stable safe error code; never raw exception text |

No secrets, subscription/node text, full URI, UUID credential, endpoint, request/response body, or log text belong in a receipt. A payload digest is a fingerprint, not encryption; restrict access to artifacts appropriately.

- `prepared`: pre-request evidence is saved. It does not prove that the remote service received or applied anything.
- `attempting`: evidence is persisted before invoking publication. The process may stop before sending or after sending; this phase is not proof of either outcome.
- `finished`: the attempt reached a locally observed outcome, not necessarily success. Inspect ACK and safe code; `finished` alone is not confirmation. A transport error, timeout, malformed/mismatched ACK, or interrupted process can leave publication uncertain even if the remote service applied it.
- Only the validated success/count/digest ACK confirms publication. If writing the receipt fails after a confirmed ACK, the CLI exits nonzero, reports `publication_ack=confirmed`, and does **not** update local `state.json` or `status.json`. Do not republish merely because that run failed or local state is stale.

The health command explicitly passes `--receipt-dir diagnostics/publication`. Immediately after that step and before the commit step, `if: always()` attempts to upload **only** `diagnostics/publication/publication-*.json` using `actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02` (v4.6.2, previously verified against GitHub read-only). Its artifact name is `publication-receipts-${{ github.run_id }}-${{ github.run_attempt }}`, retention is seven days, and missing files are ignored. It never uploads `data/**`, logs, or node/request/response bodies. The commit allowlist remains only `data/state.json data/status.json`; receipt upload does not turn a failed health run into a successful run or permit its commit step.

**Uncertain publication must not be retried.** Stop and reconcile the remote active configuration/digest through an authorized, private operational channel before considering any separate approved attempt. Neither `prepared`/`attempting` nor a missing receipt is sufficient evidence to rerun. Artifact upload is best-effort: runner termination, skipped upload, upload failure, deletion, or seven-day expiration can remove evidence. **Artifact absence or disappearance is not proof that no request was sent.** A confirmed ACK must remain treated as confirmed even when final receipt persistence failed.

Receipts are evidence, **not a cross-runner publication gate**, durable distributed lock, or server-side idempotency guarantee. The concurrency group serializes this workflow only; it does not exclude another workflow, runner, or manual client. Keep the remote workflow `disabled_manually`; this local candidate does not change remote settings or authorize a real publication. These receipts cannot be retroactively reconstructed for old runs and make no claim about what those runs sent or applied. This round performs only local file edits and offline tests: no network writes, commits, pushes, workflow runs, or real-node probes.

## Required repository secrets

| Secret | Meaning |
|---|---|
| `SUBSCRIPTION_URL` | URL returning the current 50 native-QX node lines |
| `NODE_UUID` | UUID placed in VLESS requests and generated `ADD.txt` content |
| `MAINT_URL` | Protected Pages maintenance endpoint |
| `MAINT_TOKEN` | Bearer token accepted by that endpoint |

The repository may be public, but node UUID, subscription URL, maintenance URL/token remain Actions Secrets. Only anonymous slot failure counters, rejected endpoint hashes, and aggregate status are committed. The endpoint hashes are pseudonymous fingerprints, not a guarantee of anonymization (a small or known candidate pool can make them guessable); keep the repository private if that history is sensitive. Full node URIs and generated `ADD.txt` exist only in workflow memory and are sent directly to the protected Pages endpoint. `GITHUB_TOKEN` is limited to `contents: write`.

## Probe details

The checker opens WSS to the node's entry endpoint while using `quiet-meadow-pages-qx.pages.dev` as TLS SNI and HTTP Host. It sends a VLESS v0 TCP request for `www.gstatic.com:443`. Inside the VLESS stream it performs a second, certificate-verifying TLS handshake using Python `ssl.MemoryBIO`, sends `HEAD /generate_204`, and requires HTTP status 204. Connect, I/O, total-probe, job, and workflow timeouts are bounded.

## Local development

Python 3.11+ is required.

```sh
python -m pip install -e .
PYTHONPATH=src python -m unittest discover -s tests -v
```

A real local run requires all four environment variables:

```sh
cf-node-health
cf-node-health --force-replace-failed
cf-node-health --rebuild-best                 # defaults: 12 workers, 100/region
cf-node-health --rebuild-best --rebuild-workers 8 --pool-limit 60
```

Do not paste secrets into shell history. The repository never commits generated node lists.

## Files

- `.github/workflows/health.yml` — scheduled/manual workflow and anonymous-state-only changed commit.
- `src/cf_node_health/checker.py` — WSS, VLESS, MemoryBIO TLS, and HTTP 204 probe.
- `src/cf_node_health/parser.py` — strict QX parser and slot mapping.
- `src/cf_node_health/manager.py` — parallel checks, failure state, candidate replacement, rendering, POST.
- `src/cf_node_health/cli.py` — secret loading and fail-closed orchestration.
- `tests/` — mocked checker, candidate/network maintenance, parser, and protocol tests.

## Honest limitations

- GitHub-hosted runner routing, IPv4/IPv6 support, DNS, TLS interception, and Cloudflare reachability can differ materially from a phone's network. A runner failure does not prove the node fails on-device.
- Candidate source region/colo labels can drift, be stale, or change format. The manager validates the requested textual markers but cannot independently prove physical geography.
- A successful synthetic `www.gstatic.com` probe is narrow evidence, not a guarantee that every destination or Quantumult X behavior works.
- User-observed Quantumult X feedback supersedes this automated signal. Operators should restore/replace entries manually when device evidence conflicts with GitHub Actions.
- GitHub schedules are best-effort and can be delayed. Repository Actions availability and quotas also affect execution.
