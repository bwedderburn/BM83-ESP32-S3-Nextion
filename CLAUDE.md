# Working notes for Claude in this repo

Read `AGENTS.md` for the current clean-baseline troubleshooting rule, automatic
programming workflow, AI collaboration roles and evidence requirements. It
applies to Claude Code as well as Codex. The local handoff records the active
Claude session and private source/reproduction artifacts; attribute findings
and inspect those actual files rather than treating screenshots as proof.

## Bash sandbox is a snapshot — edit through the file tools, run git on Windows

In a sandbox such as Cowork, the bash mount of this repo
(`/sessions/.../mnt/BM83-ESP32-S3-Nextion/`) is **not** a live view of the
Windows working tree. Treat it as possibly stale: it can lag behind whatever
Brian has pulled or edited locally — sometimes by days. The file tools
(`Read` / `Edit` / `Write`) operate on the real Windows checkout and are
authoritative. Writes from bash can propagate outward to the real disk, which
means a "fix" applied to the stale snapshot can corrupt the real files (e.g.
appending duplicate content past a file's true end that bash thought was
truncated).

**Rule:** never apply a fix to the stale snapshot. Read and edit through the
file tools. Treat anything bash reports — file contents, test or build
results — as describing the mount's copy, and check it against the file-tool
view before acting on it.

**Do not run git inside the mount**, not even `git status`, which can rewrite
`.git/index`. Git there is Linux git on a lagging copy of a Windows checkout:
it works from stale files, a checkout or pull writes through to the real disk,
and it cannot follow worktrees created on Windows (their `.git` files hold
`C:/...` paths), so `git gc` (which can run automatically after a fetch or
commit) or `git worktree prune` can delete their records. Run git for this
repo from Windows, not from the Cowork Linux VM. When the checkout needs
updating, ask Brian to run `git pull --ff-only` on Windows, then reread the
files through the file tools. If it won't fast-forward, leave the choice of
branch or state to Brian — don't reset.

For an explicitly frozen read-only review or builder snapshot, verify the
supplied base, post-images and hashes instead. Do not pull newer work into a
qualified frozen candidate or mix a supplied diff with a different base.

**Symptoms that the mount is stale (trust the file-tool view, not bash):**

- `wc -l` / `tail` / `od` show a file truncated mid-statement, but the
  `Read` tool shows the same file is complete.
- `python -m ast` parsing the bash-mount file fails with
  `unterminated triple-quoted string`, while the file-tool view parses
  cleanly.
- The bash file size / mtime is older than recent file-tool writes
  Brian or Claude just made.

**Do not** "repair" the bash file by appending content via `cat >> file
<<EOF` heredocs. That writes garbage to disk because the file tool's
view of the same file is already complete; you'll end up with the real
content followed by a duplicate fragment.

## Source-of-truth layout

- `firmware/circuitpython/` — canonical source. `deploy.sh` rsyncs from
  here to `CIRCUITPY` (`.py` files, not `.mpy`).
- `dist/circuitpython/` — build artifact from `build_mpy.sh`. `main.py`
  is a verbatim copy of the firmware version; `lib/**/*.mpy` are
  compiled with `mpy-cross -O2`. Regenerate after any change under
  `firmware/circuitpython/lib/`.

When `firmware/` changes, run `build_mpy.sh` to refresh `dist/`. Do not
hand-edit `dist/` — it will be overwritten on the next build.

For qualified device work, intentional compiled MPY payloads are authoritative
for that installation. Do not run a generic deployment or delete their MPY
files under the assumption that all compiled imports are stale.


## Current change workflow — direct commit and push

The owner has moved the active paired BM83/Universe maintenance work to Codex
because the Copilot allowance is exhausted. Commit validated changes and push
normally to `origin/main`; do not create PRs or request Copilot reviews/jobs.
Use an isolated integration checkout to preserve frozen candidates and user edits.
Fetch first, check ancestry/concurrent changes and run the relevant host gates.
Never force-push or change branch protection, credentials or approval settings.
If a normal push is rejected, retain the commits and report the actual rejection.

Repository integration is separate from deployment and physical acceptance.
Code-only maintenance defaults to offline work; it does not itself authorize
device access. Apply the latest task's scope rather than treating that default
as a permanent device hold. The November 12 iPhone-enrollment goal has standing
owner approval for necessary controller/CrowPanel access, programming, cleanup
and testing, with physical intervention only where automation cannot perform
the required action. Its later clean-baseline directive supersedes preserving
the three old active saved bonds. Follow `AGENTS.md`: retain recovery backups,
clear the authorized suspect state, then enroll and verify hosts individually.
Preserve private captures/configuration and frozen source/compiler/artifact
manifests outside Git. No CI or simulator result proves the screens, metadata,
radio lifecycle or stable audio.
The November 4 B-Intel Phase 1 acceptance supplies its agreed prerequisite for
Phase 2 Disconnect + Select host source work. Phase 2 retains its own build,
host-selection matrix, qualified timing-window and physical acceptance gates;
see `docs/reliability/phase1-bintel-2026-11-04.md`,
`docs/reliability/phase2-host-selection.md` and `docs/reliability/README.md`.
For future tasks, determine device authorization from the current owner
instructions; do not reimpose a superseded restriction from this historical
maintenance note.

The two weekly AI workflows have been retired so this work cannot automatically
create new paid agent sessions or PRs. The Codacy security scan and host checks
remain. Existing secrets and security policy are unchanged.
