# Direct maintenance handoff — 2026-11-01

## Dated update — B-Intel acceptance, 2026-11-04

The owner subsequently authorized the B-Intel hardware run and accepted its
agreed Phase 1 scope after the measured window, physical controls, exact original
restoration and automatic CrowPanel recovery passed. See the
[sanitized acceptance record](phase1-bintel-2026-11-04.md) for all ten gates,
measured limits and remaining native/platform/power-order caveats. That dated
result supersedes this historical handoff's offline-only and Phase-2-blocked
status for the agreed B-Intel scope. It does not change repository approvals,
branch/security policy, or authorize unrelated device operations. Phase 2
Disconnect + Select host source work may now begin while preserving pairings
and leaving host Bluetooth on; its own builds and physical matrix remain required.

The sections below retain the November 1 maintenance history and its evidence
boundaries. They are not a claim that the later authorized hardware run did not
occur or that all other hardware cases have passed.

The owner has paused Copilot usage because the monthly allowance is exhausted
and authorized Codex to finish applicable work in both repositories and the Mac
editor using tested direct commits and normal pushes to `origin/main`, without
new PRs. This supersedes the earlier Copilot-only and draft-PR delivery rules.
It does not authorize hardware operation or changes to branch/security policy.

## Delivery procedure

1. Fetch both repositories and preserve the original dirty/frozen investigation
   checkouts. Integrate existing draft commits in separate clean worktrees.
2. Repair the known review findings with failed-before/passed-after host tests:
   client offline/handshake expiry, held-volume cleanup and socket status;
   policy allowlists, optional PyYAML discovery and scoped editor instructions;
   private receiver-profile packaging; receiver handshake replay, BLE reply
   correlation, tick-based limiting and refusal of remote reset while USB is up.
3. Regenerate changed firmware modules with the pinned compiler. Run host tests,
   static/security checks, dependency audits and exact paired badge/test parity.
4. Commit and push normally, rechecking remote ancestry first. Never force-push,
   change rules or fabricate a review approval. If push is rejected, retain the
   commits and report the rejection. No new PR or paid AI request is needed.
5. Verify remote containment and report the checks at that revision. Existing
   draft discussion remains historical evidence; closure is not physical approval.

## Ownership and automation

The active Copilot assignment on Universe #10 and the four scheduled-improvement
issues in BM83 were removed while preserving human ownership. The reliability
issues #190–#195 remain human-owned and open. The two weekly AI workflows are
retired so they cannot create more sessions or PRs. Security scans, ordinary
host CI and dependency alerting remain. No stored secret or permission changed.

Mac editor changes are local preferences, not repository configuration: Todo
Tree uses a verified installed ripgrep, and the unused localhost LLM gateway is
disabled while retaining its installation/settings. Private backups and live
verification evidence are kept outside Git. Model extension activation is not
an AI backend response test; Copilot requests are intentionally paused.

## Explicit remaining gates

- **Hardware reliability:** no devices, serial ports, device disks, radio probes,
  Music/helper controls, resets or deployments are part of this maintenance.
  Keep BM83/CrowPanel offline. The original and receiver observations in the
  runbook are incomplete or failed evidence, not acceptance. Preserve all frozen
  native candidates and private captures. The host changes are uninstalled.
- **Receiver admission:** replay memory is bounded to 512 bytes and 64 unique
  HELLO nonces per activation. It fails closed for additional new sessions at
  capacity; established clients, retries and required releases continue. A local
  restart is required to admit more sessions. This is a host-tested candidate,
  not a deployed or physically accepted protocol change.
- **Native build dependencies:** the [active recipe](../../tools/circuitpython-runtime/README.md)
  pins cryptography and its constraint override for an isolated Linux amd64
  builder. It preserves the original source/compiler pins, board patch and
  historical reference hashes. See the [separate validation record](../../tools/circuitpython-runtime/VALIDATION-2026-11-01.md)
  for tool checks and fresh-build comparison with cryptography 50.0.0, not
  later dependency updates. Original frozen images and
  backups are preserved. Dependency remediation does not prove native fault
  cause or close issue #193's radio/resource investigation.
- **Phase 1 acceptance:** the [November 4 B-Intel run](phase1-bintel-2026-11-04.md)
  was accepted for its agreed scope. Other configurations still require a separately
  authorized run card, measured latency budgets, fresh-only status, at least
  30 uninterrupted stable minutes and actual screens/buttons/reconnect checks.
  Unit tests do not establish that acceptance.
- **Phase 2 BLE HID Disconnect + Select host:** source work may proceed after
  that scoped Phase 1 result. Its own builds, full host-selection matrix,
  qualified timing window and physical acceptance gates remain required.
  BM83/CrowPanel stay offline during repository maintenance; this grants no
  new device authorization.

The full work graph and evidence classifications remain in
[the reliability runbook](README.md). Universe retains the matching badge add-on
and host tests; its offline validation must not be described as real radio or
physical display verification.

## Offline validation at delivery

- BM83: 1,294 tests and 116 subtests passed, including the enabled real-compiler
  test (no skipped compiler gate); pinned mpy-cross 10.3.1 build passed.
- Universe: 272 tests passed; all seven badge app files and three shared test
  files match the BM83 add-on exactly. HYB26 validation reports zero warnings.
- Policy suites pass (16 BM83, 15 Universe); clean no-PyYAML discovery skips are
  verified. Retired workflow filenames cannot reserve exemptions.
- Strict CI lint, production Bandit analysis and whitespace checks pass. Audits
  of development/MCP/map dependencies report no known vulnerabilities. The later
  isolated native-build remediation and full-manifest audit are recorded
  separately in the validation record linked above.
- Python/Node loopback smoke checks, offline geography catalog and iOS export
  reproduction pass. Pinned HYB26 tooling tests: 68 tests, two expected skips.
- Independent final source review found no new actionable regression. The 39
  files in the pre-existing private frozen manifest remain hash-identical.

No runtime/native images were installed. These counts are host validation and
are deliberately separate from physical acceptance or backend AI connectivity.

## Existing dependency proposals

The remaining host-only proposals are integrated directly: the repo-health MCP
requirement is pinned to 2.3.0 (#185), and Codacy SARIF upload uses the verified
full commit for CodeQL action 4.39.1 (#186). No new PR is needed. The cryptography
50 update proposed by #183 is handled by the later isolated direct-maintenance
change. Optional IDF-build-apps/NVS-generator proposals #196 and #197 are not
required for that security fix; their existing bounds are retained to limit
compatibility changes. Existing Dependabot automation may open proposals
independently; alerting and security settings have not been disabled.

The repo-health registration also uses a portable Node launcher selecting the
checkout's `.venv`, replacing bare `python` (unavailable in the Mac's clean PATH).
Only command/args changed; existing servers, environment and permissions were
preserved. Both direct-venv and exact registered-command stdio initialization
listed the same six tools with unchanged read-only annotations, without tool
execution, AI requests or hardware access. Four launcher fixtures cover missing
venv, inherited stdio/exit status, paths with spaces and platform-specific layout.
