# codemap — Change Explainer for AI-Assisted Codebases

**Spec version:** 2.0 (supersedes 1.0 — architecture changed, do not follow v1)
**Status:** Implemented through M21 (see §8 Milestones, §18, §19) — this document is a
design record, not a task list; treat it as historical context for *why* the
code is shaped the way it is, not a to-do.
**Audience:** contributors, and Claude Code when extending the implementation

---

## 1. Problem and product

The user writes code largely through AI assistants and has lost track of what happens in
their own repositories. Reading every diff is not viable; reading a full generated
architecture document is not either.

`codemap` is a git-triggered CLI that answers one question after each commit:

> What changed, why, what does it affect, and which forty lines should I read myself?

It maintains a symbol-level graph of the repository across commits, computes a **semantic
diff** between consecutive graphs, classifies each change by severity, attaches the stated
intent behind the change, and appends a short markdown entry.

The graph is not the deliverable. The graph exists so that a diff can be explained.

---

## 2. Two artifacts

| Artifact | Content | Regenerated | Read frequency |
|---|---|---|---|
| **Delta** | Per-commit change entries — what changed, why, impact | Every commit | Often. This is the point of the tool. |
| **Snapshot** | Current architecture, entry points, module map | On demand | Rarely |

Build the delta first. The snapshot is M9 and optional.

---

## 3. Non-goals

Do not implement these, even partially, even if they look easy:

- File watcher, daemon, background service, or any always-running process
- No server, no daemon, no IDE plugin. A statically generated, self-contained
  HTML artifact **is** in scope (M10–M14, §12); it is rendered from the DB by
  deterministic code and never runs a process. The one exception is
  `codemap live` (§21): it starts the *user's own* Django dev server in the
  foreground, only when asked, and ends with it.
- Full type inference or a compiler-grade index (see §5 on resolution tiers)
- A many-language, compiler-grade type resolver: type resolution (§20) covers Python,
  JavaScript and TypeScript, conservatively, and no language is added to the built-in
  indexer without a user request
- Vector search / embeddings / RAG
- Multi-repo or cross-repo analysis
- Automatic code review, linting, or quality scoring — this tool explains, it does not judge

---

## 4. Constraints

- Python 3.11+, CLI only, installed via `uv` / `pipx`
- Parsing: `tree-sitter` with per-language `tags.scm` queries. **Not** language-specific ASTs, **not** regex
- Storage: SQLite at `.codemap/index.db`. Single file, no server
- Git access via `subprocess`. No `GitPython`
- Allowed deps: `tree-sitter` + a grammar bundle, `pathspec`, `networkx`, `pytest`, `anthropic` (M8 only)
- Must never block or fail a commit. The post-commit hook wraps everything and exits 0 unconditionally
- Deterministic: same commit range in, same deterministic output out (M0–M7). Only M8 is non-deterministic

---

## 5. Locked design decisions

Do not revisit these. If one appears to be causing a problem, stop and ask.

**5.1 — Tree-sitter core, tiered resolution.**
Compiler-grade indexers (SCIP) are accurate but require a full rebuild per update and drag in
each language's toolchain. Tree-sitter parses one file at a time with no toolchain, which is
what makes incremental indexing possible. Accuracy is recovered selectively via tiers:

| Tier | Provides | Cost |
|---|---|---|
| **T1** universal | Declarations, raw import strings, references by name | Free for any language with a grammar |
| **T2** per-language | Imports resolved to files, same-file and same-class call edges | ~200 lines per language |
| **T3** external | True cross-file typed call graph | Out of scope for v1; keep the interface open |

Every language records its tier in the DB, and every report states it. "No callers found" must
be distinguishable from "callers not resolvable at this tier".

**5.2 — Stable symbol keys.**
`relative/path.ext::Qualified.Name`. Every edge and change record references keys, never bare
names.

**5.3 — Intent is captured, not inferred.**
Reverse-engineering why a change was made produces confident, plausible, sometimes wrong
narratives. Since the AI session that produced the change already stated the intent, capture
it at commit time. Inference is the last resort and must be labelled as such. See M6.

**5.4 — SQLite with symbol-level history.**
A semantic diff is a statement about two graphs. The DB stores versions per commit, not a
single current state.

**5.5 — Progress output: three modes, stderr, no ANSI.**
`scan`/`explore`/`trace` report live progress (`codemap/progress.py`) in whichever of three
modes fits where output is going — an animated `\r`-redrawn bar in a real terminal, plain
milestone lines when redirected or piped (the post-commit hook, CI, Claude Code capturing
output), or nothing at all (`--no-progress` / `CODEMAP_NO_PROGRESS` / `explore --quiet`). It
always writes to **stderr**, never stdout, so `explore --json` and friends stay parseable and
§4's "same input, same output" determinism contract stays about stdout. It never emits an ANSI
escape sequence —
`\r` plus pad-to-clear only — so it renders correctly in Windows conhost and Git Bash/MINTTY as
well as a real VT100 terminal, without needing to enable VT processing anywhere.

---

## 6. Project layout

Repo root ships two separately installable things — see `README.md`'s "Two
pieces" section. The Python package is what actually gets built into the
wheel (`pyproject.toml`'s `force-include`); everything else is packaging,
docs, or the Claude Code plugin sitting alongside it.

```
codemap/                     # THE TOOL — the installable Python package
  __init__.py
  cli.py                # scan, explain, catchup, reviewed, note, install-hook, status, explore, trace
  config.py             # .codemap/config.toml
  db.py                 # connection, migrations, SCHEMA_VERSION
  schema.sql
  discovery.py          # M1 — file walking, language detection
  gitio.py              # git plumbing (commit walking, diffs)
  entrypoints.py         # route/CLI/task/entry-point detection for the graph + Simulate
  languages/
    registry.py         # extension -> grammar + queries + optional T2 resolver
    queries/<lang>/tags.scm
    (per-language T2 resolvers live in registry.py's registrations)
  parsing.py            # M1 — tree-sitter -> symbols, refs, imports
  normalize.py          # M4 — comment/whitespace-stripped body hashing
  indexer.py            # M2/M3 — incremental index, per-commit snapshots
  resolve.py            # caller/callee resolution across tiers
  semdiff.py            # M4 — change detection and classification
  impact.py             # M5 — callers, entry-point reachability
  intent.py             # M6 — intent capture and fallback chain
  report.py             # M7 — deterministic markdown entries
  narrate.py            # M8 — optional LLM stage (isolated)
  digest.py             # catchup digest across multiple change entries
  retention.py          # change-entry retention/pruning
  tracer.py             # M18 — `codemap trace`, records a real run for Simulate
  live/                 # §21 — `codemap live`: __init__ starts the project, codemap_live.py + panel.js run inside it
  progress.py           # scan/explore/trace's live terminal progress (see §5.5)
  hooks/post-commit
  site/                 # M10-M18 — the `explore` renderer (see §12)
    model.py, render.py, brief.py, explain.py, libraries.py, scenarios.py, simulate.py
    assets/             # explore.html shell, CSS, JS, vendored icon font

tests/
  fixtures/build_repo.py   # constructs a real git repo with scripted commits
  test_parsing.py, test_semdiff.py, test_impact.py, test_incremental.py, …

skills/                     # THE SKILLS — Claude Code plugin content
  codebase-to-course/
    SKILL.md
    references/*.md         # schema + authoring-rule docs the skill reads
commands/                   # /codemap:explore, /codemap:course, /codemap:review
.claude-plugin/
  plugin.json, marketplace.json

docs/                       # spec.md (this file), install.md, cli.md,
                             #   explore-guide.md, skills.md, images/
```

---

## 7. Database schema

`SCHEMA_VERSION` starts at 1. Every table that varies over time is keyed by `commit_sha`.

```sql
meta(key TEXT PRIMARY KEY, value TEXT)
  -- schema_version, last_indexed_commit, last_reviewed_commit

commits(sha TEXT PRIMARY KEY, parent_sha TEXT, ts INTEGER,
        author TEXT, message TEXT, indexed_at INTEGER)

files(id INTEGER PRIMARY KEY, path TEXT UNIQUE, lang TEXT, tier INTEGER)

file_versions(file_id INTEGER, commit_sha TEXT, content_hash TEXT,
              loc INTEGER, status TEXT,   -- added|modified|deleted|unchanged
              PRIMARY KEY(file_id, commit_sha))

symbols(id INTEGER PRIMARY KEY, file_id INTEGER, key TEXT UNIQUE,
        kind TEXT, name TEXT, qualified_name TEXT)

symbol_versions(symbol_id INTEGER, commit_sha TEXT,
                signature TEXT, start_line INTEGER, end_line INTEGER,
                body_hash TEXT,          -- normalized, see M4
                decorators TEXT, docstring TEXT,
                PRIMARY KEY(symbol_id, commit_sha))

refs(id INTEGER PRIMARY KEY, commit_sha TEXT,
     from_symbol_id INTEGER, target_name TEXT,
     target_symbol_id INTEGER,          -- NULL when unresolved
     resolved INTEGER, tier INTEGER, line INTEGER)

imports(id INTEGER PRIMARY KEY, commit_sha TEXT, file_id INTEGER,
        raw TEXT, resolved_file_id INTEGER, external INTEGER, line INTEGER)

entry_points(id INTEGER PRIMARY KEY, commit_sha TEXT, symbol_id INTEGER,
             kind TEXT, detail TEXT)

changes(id INTEGER PRIMARY KEY, commit_sha TEXT, symbol_id INTEGER, file_id INTEGER,
        change_type TEXT, severity TEXT, details_json TEXT)

intents(commit_sha TEXT PRIMARY KEY, source TEXT, text TEXT)
  -- source: session|note|env|commit_message|inferred
```

Index `refs(target_symbol_id, commit_sha)` and `refs(target_name, commit_sha)` — impact
analysis is a hot path.

---

## 8. Milestones

Build in order. Commit after each with the milestone ID in the message. **Stop at the M4
checkpoint and report before continuing.**

### M0 — Skeleton
CLI scaffold, `.codemap/` creation, SQLite migrations, `config.toml` (ignore patterns,
languages, impact depth, LLM on/off). `codemap status` prints DB state.

*Acceptance:* `codemap status` runs on a fresh repo and reports an empty index.

### M1 — Parsing (T1, universal)
Walk files honoring `.gitignore` plus hard exclusions (`.venv`, `node_modules`, `vendor`,
`dist`, `build`, `target`, `__pycache__`, `.git`). Map extension → grammar via the registry.
Parse with tree-sitter and run `tags.scm` to extract per file:

- definitions (functions, methods, classes, types) with name, kind, line span
- references (call sites, identifier uses) with the raw target name
- import statements as **raw strings** — no resolution at this tier
- decorators/annotations as raw source text (M5 needs them)

Ship Python and TypeScript/JavaScript grammars first. Adding a language must require only a
registry entry and a `tags.scm` — if it requires Python code, the abstraction is wrong.

*Acceptance:* on `tests/fixtures`, extracted symbol keys match a hand-written golden list for
both languages.

### M2 — Incremental index
```
resolve range: meta.last_indexed_commit .. HEAD
git diff --name-status <last>..HEAD
  A/M -> reparse; DELETE rows WHERE file_id=? AND commit_sha=?; insert
  D   -> mark file_version deleted
  R   -> treat as D + A, but preserve file identity for history
```
Also compare content hashes so a dirty tree or a non-git directory still indexes.
First run with no `last_indexed_commit`: full index of HEAD.

*Acceptance:* full index, then touch one file and re-run — only that file is reparsed
(assert via a parse counter), and the resulting DB equals a from-scratch index of the same
commit.

### M3 — Per-commit snapshots
Index each commit in a range, not just HEAD, so consecutive graphs exist to diff.
`codemap scan --since <sha>` walks commits in order.

Retention: keep full graphs for the last N commits (default 50, configurable); older commits
keep their `changes` rows but drop `symbol_versions`. Do not let the DB grow unbounded.

### M4 — Semantic diff

Normalized body hashing first (`normalize.py`): strip comments and normalize whitespace using
tree-sitter node types before hashing. This is what makes cosmetic-change detection
deterministic rather than heuristic.

Change types, computed between commit N-1 and N:

| change_type | Detection |
|---|---|
| `symbol_added` / `symbol_removed` | key present in one graph only |
| `signature_changed` | same key, different signature |
| `body_changed` | same signature, different normalized body_hash |
| `symbol_moved` | same body_hash + name, different file |
| `renamed` | same body_hash + file, different name |
| `file_added` / `file_removed` | — |
| `import_added` / `import_removed` | — |
| `dependency_added` / `dependency_removed` | external import appearing/disappearing repo-wide |
| `entry_point_added` / `entry_point_removed` | — |

Severity:
- **structural** — signature change, add/remove of a symbol with callers, dependency change, entry point change
- **behavioral** — body change on a symbol that has callers
- **cosmetic** — normalized hash unchanged, or rename with all references updated in the same commit

*Acceptance:* the fixture repo's scripted commits each produce the expected change set,
including one commit that is purely cosmetic and must classify as such.

**→ Checkpoint. Run against one of the user's real repos and report the change breakdown
before continuing.**

### M5 — Impact analysis
For each changed symbol, at the N-1 graph:
- direct callers (inbound refs), then transitive to `impact_depth` (default 3)
- whether each caller was also modified in this commit — this drives the
  "2 updated, 2 unchanged (worth checking)" signal, which is the most actionable line in the report
- reachability from entry points: report the shortest path, e.g. `GET /api/users -> UserView.get -> get_user`

Entry point detection by decorator/annotation heuristics, per language, in the language pack:
`main` guards, HTTP route decorators, CLI decorators, task queues, `[project.scripts]`,
Dockerfile `CMD`/`ENTRYPOINT`. Express-style routes (`router.get(path, handler)`)
are not decorators: each JS/TS file's routes, mounts and imports are stored in
`server_route_facts` and `indexer._resolve_server_routes` joins them across files
after every snapshot (`enrich/jsfacts.served_routes`), giving the handler a
`route` entry point at its full mounted path.

At T1, caller lookup is name-based and will include false positives. That is acceptable here —
a slightly over-broad list of affected callers is useful, where it would not be in an
architecture document. Mark such results `tier: 1` in the output.

### M6 — Intent capture
Resolution chain, first hit wins, source recorded:

1. `.codemap/pending-intent` file — an AI agent or the user writes the goal before committing; consumed and deleted by the hook
2. `CODEMAP_INTENT` environment variable
3. `codemap note "<text>"` run before the commit
4. Commit message body
5. `inferred` — no stated intent; the report says so explicitly

Never fabricate an intent at this layer. M8 may summarize a stated intent; it must not invent
one where `source = inferred` without labelling it.

`codemap install-hook` writes `.git/hooks/post-commit`, chaining any existing hook. The hook
runs `codemap explain HEAD` in the background, redirects output to a log, and **always exits 0**.

### M7 — Report rendering (deterministic)
Append one markdown file per commit to `.codemap/changes/<ts>-<sha7>.md`:

```markdown
## a3f9c21 — 2026-08-30
**Intent:** [from session] Fix duplicate emails when retrying failed sends.
**Structural:** `EmailQueue.send()` signature changed, added `idempotency_key`.
**Impact:** 4 callers — 2 updated, 2 unchanged (worth checking).
**On path from:** POST /api/notify
**New dependency:** none.
**Read this first:** app/queue/email.py:88-140
```

Cosmetic changes are counted in a single line, never expanded. The tool's value depends on
this output staying short enough to actually read.

`Read this first` selects the highest-severity changed symbol's line span, ranked by
structural > behavioral, then caller count.

This milestone must work with the LLM disabled.

### M8 — LLM narrative (optional, isolated)
One function, one call site, behind `narrate.py`. Input is the structured change record from
M4–M6 — never the raw repository. Output is prose that replaces the bullet lines.

Rules: if `intent.source == inferred`, the output must be hedged and marked. The model may
summarize and connect the structured facts; it may not introduce facts absent from the record.
Disabled by default in config.

### M9 — Catch-up and snapshot
`codemap catchup` — aggregate `meta.last_reviewed_commit .. HEAD` into one digest. Collapse
repeated changes to the same symbol into a net change across the range. `codemap reviewed`
advances the marker.

`codemap snapshot` — the architecture document from spec v1 (module map, entry points,
dependencies, hotspots), rendered from the current graph.

---

## 12. Explorer — `codemap explore` (M10–M14)

A second-order artifact: one self-contained `.codemap/explore.html`, rendered
from the same DB by deterministic code (no LLM in the render path), that becomes
the primary way to *read* the repository. Three tabs sharing one hash router:

- **Graph** — the whole file/function structure as a neural-style graph: a source
  tree in the left rail, module "lobes" with organic dendritic edges on the
  canvas, a soma-and-dendrites neuron view when a symbol is focused, and an
  inspector (fan-in/out, blast radius, entry path, a source preview plus a
  slide-over viewer of the whole file with call-site links back into the graph
  — files are embedded under `[explore] max_source_bytes`, most relevant first —, the file's
  third-party / built-in / internal imports, and a "what this does" blurb from
  `.codemap/explanations.json` when present).
- **Learn** — a guided project walkthrough: an Orientation landing screen, an
  optional frontend/backend-style "parts of this app" split, an optional
  topic-grouped "what this app is made of" category map, and one page per
  repo folder that contains at least one indexed file (derived from the file
  tree; always present for such folders, even with zero authored content,
  showing derived facts instead — a folder holding only unindexed file types,
  such as Markdown-only docs or a data-only directory, has no indexed file to
  derive it from and gets no page at all). Prose comes from
  `.codemap/walkthrough.json` (authored by the `codebase-to-course` skill);
  missing or malformed input falls back to a bare derived folder tree.
- **Packages** — a library / module reference: every imported package (third-party
  + stdlib) and every top-level repo module, with what it does in general and
  its job in this codebase. Prose comes from `.codemap/libraries.json` (authored
  by the `codebase-to-course` skill) over a bundled table of common-library
  one-liners; the import graph supplies the fallback (importers, call sites).
  `libraries.json` and `explanations.json` are optional and fall back silently.
- **Timeline** — newest-first commits with intent source, severity counts, the
  `report._pick_headline` change, its impact line, and a read-this-first jump
  into the Graph tab.

Milestones:

- **M10** — `resolve.py` (raw import → file id, query-time, does **not** touch
  the incremental index path), `site/model.py` (DB → one JSON-serializable
  dict), `codemap explore --json`.
- **M11** — `site/render.py` + the frozen `site/assets/{shell.html,explore.css,
  explore.js}`, the `explore` subcommand. Assets are hand-authored once and
  never regenerated; all variation flows through the inlined JSON.
  `site/assets/phosphor-icons.css` is the exception: a vendored, generated
  asset (pinned Phosphor Icons v2.1.1, base64 woff2, trimmed to the glyphs
  `explore.js` actually references) so icons render without depending on
  `unpkg.com` being reachable — regenerate it with a fresh grep of `explore.js`
  for `ph-*`/`ph-fill ph-*` classes whenever a new icon is added there.
- **M12** — the Timeline tab; fold the impact/headline data into the model.
- **M13** — `site/brief.py` (`--emit-brief`), `site/learn.py`, the Orientation
  fallback, and the ported interactive components (translation blocks, quizzes,
  glossary tooltips, call-path replay, trace exercise).
- **M14** — the `codebase-to-course` skill (`SKILL.md` + `references/*`,
  originally at the repo root, moved into `skills/codebase-to-course/` when the
  repo was packaged as a Claude Code plugin), hook auto-rebuild
  (`codemap explore --quiet --if-enabled`, gated by
  `[explore] rebuild_on_commit`), these spec/README amendments.

Constraints: every `explore` code path returns 0 (the hook must never fail a
commit); the render is deterministic apart from a `built_at` timestamp; the
graph never shows an edge absent from `impact.call_graph`, and labels a
name-based cross-file edge as tier 1. `anthropic` stays an M8-only optional dep —
the explorer does not use it.

---

## 13. Worktree-rooted graph (M15)

Through M14, the graph a user *reads* (`explore`/`status`/`snapshot`) was
always the last commit `scan()` had processed — the working tree only entered
the picture for a non-git directory. M15 makes the worktree the graph's root
for every repository, git included, so the explorer shows the code as it is
on disk right now, uncommitted changes included, without gating that view
behind a commit.

`scan()` gains a second, independent step: after the git-history walk (M2/M3,
unchanged), it syncs the `worktree` pseudo-commit (`indexer.WORKTREE_SHA`) —
the same content-hash-based incremental mechanism M2 already used for a
non-git directory, now exercised for a real repo too. This step runs whenever
a caller asks for the ordinary "everything up to now" scan (`until` at its
default, `"HEAD"` — every real invocation; the CLI never overrides it). A
caller that bounds `until` to a specific historical commit — the test suite
does this throughout, to inspect one point in history in isolation — leaves
the live graph untouched, so M2–M14's contracts hold exactly as written.

Two meta keys now do different jobs: `last_indexed_commit` still means "how
far the git-history walk has resumed from" (M2's resumption pointer,
unchanged). A new `graph_head` is what a *view* should read to find the graph
a user actually wants to see: `"worktree"` once a sync has run, else falling
back to `last_indexed_commit` (the bounded-`until` case above).
`site/model.py::build()` and `digest.snapshot()` read `graph_head` first.

`codemap explain worktree` reuses `semdiff.diff_commits`/`impact.analyze`
unchanged, diffing HEAD against the live pseudo-commit, to explain what's
changed but not yet committed — the same machinery M4/M5 already built,
pointed at a pseudo-commit instead of two real ones.

Non-goal, deliberately: M15 does not persist a diff for `worktree` into the
`changes` table (`codemap explain worktree` recomputes it on demand, the same
"unpersisted" path M4 already had for a pruned commit) — the timeline and
`catchup` continue to iterate only real commits.

---

## 14. Language breadth (M16)

Go, Rust, Java, C#, Ruby, PHP, C and C++ join Python/TS/TSX/JS — one
`LanguageSpec` + one `tags.scm` each, exactly the M1 registry contract, using
grammars `tree-sitter-language-pack` already ships. All eight land at **tier
1**: capture-only, no per-language resolver, matching javascript's existing
precedent for "works, isn't specially validated yet." Two real limitations,
both from grammar shape rather than a missed spot:

- **Go and Rust methods get a flat name, not a receiver-qualified one.** A Go
  method is declared via a receiver (`func (s *Store) Put(...)`), not nested
  inside the type it operates on; a Rust `impl` block is a separate top-level
  declaration from the `struct`/`trait` it implements. Neither byte-range-nests
  inside a captured parent the way Python/TS/Java/C#/Ruby/C++ methods do, so
  `parsing.py`'s generic function->method promotion (and the qualified-name
  prefix that comes with it) doesn't fire. Go's grammar at least distinguishes
  `method_declaration` from `function_declaration` at the node-type level, so
  it's captured directly as `kind="method"`; Rust's `function_item` is used for
  both, and a second, impl-scoped pattern to recover the distinction would
  double-capture every impl method (tree-sitter matches overlapping patterns
  independently, not exclusively) — left as plain `kind="function"` instead.
- **`indexer.classify_import` needed genuine per-language code**, contradicting
  the "registry entry + tags.scm, no Python code" claim for extraction. Each
  language's import statement has different syntax (`"quoted"` Go paths,
  `use a::b;` Rust, `import a.b;` Java, `#include <x>` vs `"x"` C/C++, …), and
  the fallback for anything unlisted was silently assuming Python's syntax —
  correct for nothing new here. Each new language's stdlib-vs-third-party
  signal is a small, well-known set or a simple heuristic (Go: no dot in the
  first path segment, since every real module path is domain-shaped; Rust:
  `std`/`core`/`alloc`/`proc_macro`; Java/C#: `java./javax.` and
  `System/Microsoft` prefixes; Ruby: a short common-gems list), not an
  exhaustive package registry — the same "best effort" bar Python/JS already
  held to. `resolve.py::_kind_of` mirrors the same signals for the `internal
  |stdlib|third_party` bucket the explorer shows, and takes `internal_names` to
  disambiguate a same-repo path from a real stdlib one where a heuristic could
  otherwise collide (concretely: a Go module declared without a domain-shaped
  path, e.g. `module myrepo` rather than `module github.com/user/myrepo` —
  both legal).

Not shipped: Kotlin and Swift. Both grammars declared the definition/name
relationship without the named `field:` this whole capture contract leans on
(Kotlin's `class_declaration`/`function_declaration` hold their name as an
un-fielded child; Swift's parameter list isn't wrapped in any single node a
`@params` capture could point at), so a clean tags.scm for either needs either
a grammar-version-specific workaround or a change to the capture contract
itself — a real design decision, not a mechanical add, and out of scope here.
Also not shipped, same reason it's out of scope rather than an oversight: Dart
(no `tree-sitter-language-pack` grammar carried at all) and Vue/Svelte (a
single-file-component format layering its own template/script/style split on
top of a host grammar — a different extraction shape than "one grammar, one
tags.scm"). A Flutter/Dart, native-Kotlin, native-Swift, or Vue/Svelte
frontend is therefore invisible to `codemap scan` today, same as any other
unregistered extension (§1 discovery.py `_accept`): zero files indexed, zero
entry points, zero Simulate scenarios — not partially covered, not silently
degraded, just absent. See §17 for what *is* covered on the JS/TS side.

## 15. Resolution uplift (M17)

`impact.call_graph` gains a middle tier between "same file" and "any same-named
symbol repo-wide": before falling all the way to the T1 fallback, it now checks
whether a same-named symbol lives in a file the caller actually imports, using
`resolve.resolve_imports` — the same import-resolution machinery
`site/model.py`'s file graph already relies on. Every edge is tagged with which
tier won:

| Confidence | Won by |
|---|---|
| `EXTRACTED` | a same-named symbol in the caller's own file |
| `INFERRED` | nothing same-file, but exactly one same-named symbol in a file the caller imports |
| `AMBIGUOUS` | the T1 fallback — every same-named symbol repo-wide, one candidate with no import evidence or several genuinely competing ones |

**Confidence is metadata, not a filter**: which edges exist in the graph is
byte-for-byte unchanged from before this tier existed — `test_impact.py`'s
existing caller-set assertions pass with zero changes, and
`test_resolution_uplift.py::test_confidence_never_changes_which_edges_exist`
states that guarantee directly. `site/model.py`'s edges gain a `confidence`
field alongside the existing `tier`/`namebased` pair (kept, not replaced —
other consumers already read those two).

Deliberately not built: `refs.target_symbol_id` / `imports.resolved_file_id`
staying persisted (still always NULL, computed at query time as before) —
promoting them into the write path would need re-resolving on every commit
during the history walk, and the columns already exist unused in the schema
for whoever picks that up later. Also not built: the real cross-file
resolution graphify has for JS/TS specifically (tsconfig `paths`/`baseUrl`,
workspace packages, `index.*` barrels) — a substantial, JS/TS-specific
undertaking on its own, separate from the general three-tier mechanism above.

> **Superseded by §19.** "Confidence is metadata, not a filter" held only
> through M17. M21 (§19) replaces it: `refs.receiver` now decides whether an
> edge exists **at all**, not just how it's labelled, and
> `test_confidence_never_changes_which_edges_exist` was rewritten to express
> the new contract instead of the old one.

---

## 16. Simulate tab (M18)

Every explorer view through M17 is static and simultaneous — the whole
structure at once. M18 adds a fifth tab, **Simulate**: a transport-controlled
player that walks one *scenario* — one thing a person does with the software —
call by call, pairing the user's world (one of seven Stage mockups — terminal,
browser, API, UI component tree, background job, database, file — picked by
`resolveSurface()` in `explore.js`: an authored `trigger.surface` wins,
otherwise it's inferred from the root symbol's entry-point kind and its file/
excerpt, falling back to terminal) with the code's world (an animated
call-flow graph, a live call stack, the source line executing) and two
narration lines per step. Three lanes feed the same normalized step shape,
increasing in fidelity:

1. **Derived** (⚡) — computed entirely client-side in `explore.js` from the
   call graph, the same architectural pattern as Timeline's Hot files
   treemap and Architecture's import-cycle list (payload facts in, view
   derived in the browser). The one new fact it needed: `site/model.py` now attaches a
   call-site `line` to every edge (re-deriving `impact.call_graph`'s own
   `(from_symbol_id, target_name)` match against `refs.line`, without
   touching that shared hot path) — without it, a frame's calls are an
   unordered set. Works on any repo, authors nothing; the tab always shows
   the honesty banner that branches/loops are possibilities, not choices.
2. **Authored** (✏) — `.codemap/scenarios.json`, loaded by `site/scenarios.py`
   (absent/malformed fails soft, same contract as `learn.py`/`explain.py`),
   written by the course-authoring skill (`SKILL.md`, "Simulate" step;
   `references/scenarios-schema.md`). `--emit-brief` also writes
   `.codemap/briefs/scenarios-derived.json` — a Python mirror of the same
   derive algorithm — so authoring means narrating a real call tree, not
   reconstructing one by hand.
3. **Recorded** (⏺) — a new top-level command, `codemap trace -- <command>`
   (`tracer.py`): a `sys.setprofile` call/return recorder that runs the
   target **in-process** (the only way to see its frames at all), maps every
   frame to a symbol key via the existing index rather than re-parsing
   source, and tees stdout/stderr with real timing so the terminal stage
   replays actual output at the actual moments. Real branches taken, real
   loop counts, real values (`--values`, off by default, secret-named
   arguments redacted), real durations. Written to
   `.codemap/traces/<slug>.json`; never hand-authored.

`site/simulate.py` assembles `data.sim` from lanes 2 and 3 only (lane 1 stays
client-side on purpose, so it never goes stale relative to a `max_symbols`
budget cut and keeps working on a repo with neither `scenarios.json` nor a
trace) — resolving every step's symbol key to a graph node index, silently
dropping a step whose key doesn't resolve to a currently-kept node (same
fail-soft contract as `explanations.json`), and dropping a scenario left with
fewer than 2 resolvable steps.

`paintStep(i)` is a pure function of `i` — every normalized step carries its
own call-stack snapshot, computed once by `normalizeSteps()` (which also
back-fills `from` and default plain-fact narration for a recorded step that
carries neither, from the same stack). Scrubbing is therefore exact and
instant, and `#/sim/<scenario-id>/<step>` deep-links reproduce a frame
byte-for-byte identical to reaching it by playback. Layout is computed once
per scenario switch, never per step, so nodes never move while playing.

---

## 17. Frontend awareness (M19)

Through M18 a JS/TS frontend was *indexed* (`.tsx`/`.jsx` are tier-1/2
languages since M1) but structurally invisible to everything that mattered:
`entrypoints.py` only knew server frameworks (Flask/FastAPI/NestJS decorators,
`[project.scripts]`, Dockerfile, Python `__main__`), so a repo with a real
Expo/Next/Remix frontend detected zero frontend entry points, which meant zero
frontend Simulate scenarios (`site/brief.py`'s candidates are entry-points-
only) — the whole frontend half of a full-stack repo was absent from the
Simulate rail and the Scenario index, not just under-covered. M19 closes three
separate gaps that all had to move together for a screen to become a real,
playable scenario:

1. **Frontend entry-point detection** (`entrypoints.py`) — file-based routing
   (expo-router, Next.js app + pages router, Remix/React Router v7 flat
   routes) is path-based and deterministic, gated on a matching dependency in
   the nearest `package.json` (`frontend_roots`) so an `app/` directory in a
   Node *backend* is never mistaken for a router. Registration-based detection
   (React Navigation `<Stack.Screen>`, an app root like
   `AppRegistry.registerComponent`/`ReactDOM.render`) is regex-over-source,
   best-effort, and explicitly documented as such — a screen assembled in a
   loop or imported from elsewhere is invisible to it. A route file resolves
   to a symbol via its `export default` (`parsing.py::_default_export_name`,
   a new JS/TS-only `ParsedFile.default_export` field) or, for an anonymous
   default export, the first top-level capitalized function/class — the React
   component-naming convention.
2. **JSX composition as real graph edges** — `tags.scm` gains a
   `@reference.render` capture (`jsx_opening_element`/
   `jsx_self_closing_element`), filtered in `parsing.py` to capitalized names
   only (the JSX convention separating a component from an intrinsic host
   element like `<div>`, which the grammar doesn't encode) and folded into the
   same `refs` rows a `@reference.call` produces — no schema change, and it
   rides the existing EXTRACTED/INFERRED/AMBIGUOUS resolution tiers (§15) for
   free. This is why gap 3 mattered: without alias resolution, `<Foo/>`
   composed from an aliased import (`@/components/Foo`) never earns an
   INFERRED edge, and reads as a leaf. `tsx` gets its **own** query_dir
   (`queries/tsx/`, not shared with `typescript`) because the plain
   `typescript` grammar has no JSX node types and fails to *compile* a query
   that references them — not merely "matches nothing." `javascript`'s single
   grammar already parses JSX, so `.jsx` needed no split.
3. **tsconfig/jsconfig `paths` aliases** (`resolve.py::load_ts_aliases`,
   `TsAlias`) — the M17 non-goal ("the real cross-file resolution graphify has
   for JS/TS... a substantial, JS/TS-specific undertaking on its own") is now
   scoped down and shipped: `paths` (JSONC-tolerant parse, `extends` not
   followed since it typically points into hard-excluded `node_modules`) is
   read and expanded before falling back to plain relative resolution. A
   match classifies as `internal` even when the exact target file isn't among
   the indexed set (e.g. a re-export barrel) — the whole point of an alias is
   that it names something in this repo, not a package. This is opt-in via
   `resolve_imports(..., aliases=...)`: `site/model.py` (which builds the live
   graph `codemap explore` renders) loads and passes them; `impact.analyze`'s
   per-commit pass across a full `codemap scan` history deliberately does not,
   so a large repo's history walk doesn't pay a tsconfig read on every
   historical commit for a feature that only matters for the live view.

`site/brief.py`'s `_SCENARIO_GROUP` gains `screen`/`layout` kinds, sorted
ahead of the backend groups ("The app shell mounts", "A screen opens" before
"A request comes in") so a full-stack repo's Scenario index reads as one
narrative across the seam. The flat `_HERO_STEP_BUDGET` (first 8 candidates
got a derived step tree) becomes a **per-group** budget (2 per group, 12
overall) — otherwise 20+ screens sorting ahead of the routes would spend the
whole budget on the frontend and leave the backend with none.

`codemap scan` gained `--rebuild` (drop every table, re-migrate, full-history
rescan): all three gaps change parse/detection *output* for file content that
hasn't changed, and an incremental scan skips unchanged files by content hash
— without `--rebuild`, upgrading `codemap` on an already-indexed repo would
silently keep every frontend file's stale (entry-point-less, edge-less) rows.

**Deliberately out of scope**, same boundary §14 draws: Flutter/Dart, native
Kotlin/Swift, Vue/Svelte stay unindexed (no registered grammar) — nothing in
M19 changes that. "All frontend-friendly," here, means every JS/TS frontend
convention in common use, not every mobile UI toolkit.

---

## 18. Architecture tab (M20)

The Graph tab says what calls what, file by file and function by function. It
never names a *role* or a *vendor* — nothing on the page
said "this is the API, it runs on Flask, it talks to Postgres." M20 adds a
seventh tab, **Architecture** (`#/arch`): the diagram a person sketches for a
new teammate. Whoever drives the app sits at the top, then **Routes & entry** →
**Views & UI** beside **API** → **Logic** → **Data & models**, with **Shared &
cross-cutting** and **Tests** in a side panel. Each box names the tech it's
built on, data stores are cylinders, and outside services are clouds.

`site/architecture.py::build()` is a pure function over pieces
`site/model.py::build()` already assembled (`files`, `file_edges`, `folders`,
`entry_points`, `nodes`) and ships as `DATA.architecture`. Its only I/O is a
manifest reader the caller injects: `package.json`, `requirements*.txt`,
`pyproject.toml`, `go.mod` and `docker-compose*.yml` aren't indexed source, so
`model.py` reads them through the same commit-vs-worktree split the indexer
uses for frontend-root detection (`gitio.ls_tree`/`show_bytes` for a commit,
`discovery.raw_worktree_paths`/`read_worktree_bytes` for `worktree`). At most
60 manifests are read, none under `node_modules`, `.venv`, `vendor`, `dist`,
`build`, `target` or `.codemap`; an unparseable one is skipped.

**Placement is a score with evidence, never a verdict.** Every non-test file
earns points per layer, and each point is recorded as a human-readable reason
("folder named routes/", "3× HTTP route", "imports flask") that the page shows
under "Why it's here":

| Signal | Points |
|---|---|
| test path or stem (`test_*`, `*_test`, `conftest`, `*.test`/`*.spec`) | 100 to `tests`; nothing else is scored |
| detected entry point: route/controller/cli/script → entry, screen/layout → views, task → logic | 4 |
| nearest folder segment matches a layer token (`routes/`, `api/`, `services/`, `models/`, `utils/`, …) | 3 |
| file stem matches a layer token (`cli.py`, `db.py`, `render.py`, …) | 2.5 |
| an ancestor folder segment matches | 2 |
| a bare `__main__` guard (scripts have one too) | 2 |
| a `.tsx` file | 1 to `views` |
| a catalog vendor import with a `role` | 1, **tie-breaker only** |

The highest score wins; ties go to the first of `tests, entry, api, views,
data, logic, shared`. Four rules shape that, each one added after a real
misplacement:

- **An import never overrules a path or an entry point.** It only adds to a
  layer already tied for the top score (or names the layer outright when
  nothing else scored). `site/model.py` imports `sqlite3` and stays view code.
- **Pervasive packages give no layer signal.** A package imported by more than
  20% of non-test files (and by more than 2) is ignored for placement, and it
  labels only boxes in its own layer. `sqlite3`, used as a type hint in a dozen
  modules, had pulled `indexer`/`impact`/`semdiff` into Data.
- **An HTTP handler follows its path.** A route or controller in a file whose
  path already scores API or Views counts toward that layer, not Routes: the
  Routes band is the URL map, and the handlers live below it. A `main` entry
  whose detail matches `AppRegistry`/`registerRootComponent`/a render root is
  a screen (Views), not a program.
- **No signal means a weak guess.** The file lands in Logic with the reason
  "no clear signal — placed in Logic by default". A component is
  `confidence: "strong"` when the lines in its strongly placed files (top
  score ≥ 2.5) outweigh the weak ones; otherwise it's drawn dashed.

**Components.** Files group by their (post-fold) folder. A folder whose
non-test files all land in one layer is one box. A folder spanning two or more
layers is drawn file by file, up to 16 files per layer, and as one box per layer
beyond that. Symbol-less files of 5 lines or fewer, and `__init__`/`index`/`mod`
barrels, never become their own box. They ride along as `extra_files` of the
folder's biggest component, or of the biggest one below a folder that is only a
package marker, so imports still resolve through them. Component ids are
`"<layer>:<path>"`, which doubles as the deep link (`#/arch/<layer>:<path>`).

**Tech, stores and services** come from `site/data/architecture-catalog.json`.
It maps ~220 packages to a `label`, an optional layer `role`, a `stack` flag,
and an optional `store` (PostgreSQL, MySQL, SQLite, MongoDB, Redis, …) or
`service` (Stripe, OpenAI, Anthropic, AWS, …). Pip-name `aliases`
(`psycopg2-binary`, `mysqlclient`, …) map to those packages, and `images` maps
docker image names to stores. A box's tech line is its most-imported catalog
labels, or raw third-party names, up to 6. Each store or service carries where
it came from:

- an **import** links it to the importing component;
- a **manifest** dependency or compose image records `declared_in`, and the
  page draws it dashed when no indexed file imports a client for it;
- **`architecture.json`** adds it by hand (see below).

A framework declared in a manifest but never imported goes to
`declared_only`, not onto a box.

**Links, actors, stack.** `file_edges` are aggregated to component pairs and
tagged `down` (the expected direction: a higher layer imports a lower one),
`up` (a wrong-way import, drawn red with **!**), `same` (two layers of equal
rank, Views and API, drawn sideways across the seam between their two bands), or
`side` (touches the side panel). Actors come from the entry points of non-side components:
*Internet* (route/controller), *User's screen* (screen/layout/UI root),
*Terminal* (cli/script, or a `main` in the entry or shared layer — wherever a
standalone `__main__` guard's file happened to land) and *Scheduler* (task —
a `@shared_task`/`@task`/`@scheduled_job` decorator, or a plain
`add_job(...)`/`BackgroundScheduler()`/`schedule.every(...)` call).
The overview's stack line lists languages at ≥ 8% of non-test lines, then up
to 6 `stack` vendors (top layer first), then every store and service.

**Authored corrections** live in `.codemap/architecture.json`, loaded by
`architecture.load()` → `clean_overrides()`. An absent or malformed file, or one
that cleans down to nothing, yields `None` and never raises, the same fail-soft
contract as `scenarios.py`/`learn.py`. It holds corrections only:

- rename or describe a layer;
- retitle, move or describe a component. A folder key forces one box; a file
  key splits that file out into its own;
- prepend tech the imports can't reveal;
- add stores or services, or extend derived ones, attached through `via` paths.

An authored placement keeps the derived reasons visible under "placed here by
architecture.json". Schema:
`skills/codebase-to-course/references/architecture-schema.md`. `--emit-brief`
writes `.codemap/briefs/architecture-derived.json` (the full model, with each
component's `file_paths`) and an **Architecture** section in `00-overview.md`
that flags weak guesses and wrong-way imports. The skill corrects a derived
diagram; it never draws one from scratch.

**Rendering.** `archTab()` in `explore.js` lays out bands, boxes, cylinders and
clouds as inline SVG; `archInspector()` fills the right panel with the
evidence, tech, what the item talks to and what uses it, entry points and
files. Every entry links out: files to Graph, tech to Packages, ▶ to Simulate,
the folder to Learn. A band arrow spans a row gap, so it states a layer-to-layer
fact only: it is centred on the overlap of the two bands and titled with the two
layers, the total import count and one example pair of parts. Box-level detail
is on hover, where `paint()` draws a curve to each box. Hover and selection only rewrite classes and one highlight
`<g>`, never relayout, the same discipline as the Graph tab. Adding a seventh
tab overflowed the topbar, so tab labels now collapse to icons below 780px and
the counters hide below 1100px.

**Deliberately not built:**

- box-to-box connectors in the row gaps. A gap has about 44px of vertical room
  and, on a real repo, most pairs of boxes sit in different columns; precision
  there would cost the calls-down/results-up block arrows and duplicate the
  layer-skipping connector's look;
- placement logic in `explore.js`. It all lives in `_DIR_TOKENS`,
  `_STEM_TOKENS` and the catalog, so the brief and the page always agree;
- detection of infrastructure reached with neither an import nor a manifest
  entry (a plain-HTTP call, an ORM URL read from the environment). That gap is
  what `architecture.json`'s `stores`/`services` fill;
- any claim that the layering is *correct*. A dashed box is a guess and says
  so.

---

## 19. Receiver-aware call resolution (M21)

A user test on real builds found M17's tier alone wasn't enough: every
`x.get()` in a repo resolved to the same `WalletClient.get`, because tier 3
matches on name only, repo-wide, with no idea what `get` was actually called
*on*. M21 fixes this at the source instead of hiding it in the UI: **schema
v3** adds `refs.receiver TEXT` (`schema.sql`), and `SCHEMA_VERSION = 3`'s
migration (`db.py`) sets a `reparse_all` meta flag so the next worktree sync
(`indexer._index_worktree`) ignores its content-hash shortcut exactly once —
existing rows keep NULL (treated as a bare call, the old permissive
behaviour) until that reparse fills them in.

`parsing._receiver_of()` classifies what a call was made on, structurally, so
none of the 12 per-language `tags.scm` query files change:

| Receiver | Meaning |
|---|---|
| `-` | a bare call — the name node's parent *is* the call node |
| `self` | `self`/`cls`/`this`/`super` (`_SELF_LIKE`) |
| `N:<name>` | a capitalized identifier — a class or a module alias |
| `v:<name>` | a lowercase identifier — a local, param or module alias |
| `x` | anything else: a chained attribute, a call result, a subscript — deliberately never guessed further |

`impact.call_graph` branches on it instead of falling through a single
name-only ladder:

- **`self`** — only a method of the *same class*, same file, resolves
  (`EXTRACTED`). No enclosing class, no edge.
- **`N:X`** — only `X.<name>` resolves, same-file (`EXTRACTED`) or through
  this file's own import evidence (`INFERRED`/`AMBIGUOUS`); no repo-wide
  fallback.
- **`v:x` / `x`** — import evidence only, never a repo-wide guess, and not at
  all when the name is on `_STOP_METHOD_NAMES` (`get`, `set`, `then`, `json`,
  `split`, …) — built-in container/IO method names that exist on too many
  unrelated types to trust without a real type.
- **`-` (bare, or a pre-v3 row with no receiver yet)** — the original M17
  three tiers, unchanged: same-file, then import evidence, then a repo-wide
  `AMBIGUOUS` guess. A bare name has nothing to be precise about, so this
  stays the permissive fallback.

Two guards apply to every branch: the candidate must be in the same
**language family** as the caller (`_LANG_FAMILY` in `impact.py` — a `.ts`
calling a `.js` helper is fine, a `.py` "calling" a same-named `.ts` method is
not), and non-test code never resolves into a test file (test code may still
call into production or other test code freely).

`from X import Y as Z` aliases (`_py_import_aliases`) redirect a bare call to
`Z(...)` back to the symbol actually named `Y`, so an alias no longer reads
as unresolvable dynamic dispatch on the Simulate tab.

**Module bindings (0.3.1).** A Python import that names *modules* now binds
each local name to its file. `resolve.resolve_imports` gives every
`ResolvedImport` a `targets` tuple (one per resolvable name, so
`from . import a, b, c` reaches all three files, not just `a`) and a
`bindings` tuple of `(local name, repo file)` (`from .site import model as _model`
binds `_model` → `site/model.py`; `import x.y as m` binds `m` → `x/y.py`; a name
that is a function, not a module, binds nothing). `impact.call_graph` uses the
bindings for a `v:<name>` receiver: `_model.build()` resolves into exactly that
file's top-level `build` (`INFERRED`, or `AMBIGUOUS` if the module defines
several), and it does so *ahead of* `_STOP_METHOD_NAMES` — a module alias is
proof of the receiver's type, so `config.get()` links while `body.get()` still
does not. A same-named function in another module is never reached. Still
unresolved: a capitalized module alias (an `N:` receiver) and a call through an
`__init__.py` re-export. A method called on a local variable can still match a
same-named repo function by import evidence, drawn `AMBIGUOUS`.
`site/model.py` builds its file-to-file edges and dependency lists from the same
`all_targets`.

**Confidence now decides whether an edge exists**, not just how it's drawn —
the opposite of M17's guarantee (§15). The explorer still shows which tier
won (`EXTRACTED`/`INFERRED`/`AMBIGUOUS`) so a guess stays visibly a guess:
Graph draws an `AMBIGUOUS` edge dashed; fan-in/fan-out, blast radius, the
entry path and Simulate's derived scenarios all count confident edges only,
with a "+N guessed" note where that matters. `entrypoints.py` also gained
APScheduler/`schedule` detection (`add_job(...)`, `BackgroundScheduler()`,
`schedule.every(...)`) for the Scheduler actor (a mention inside a string
literal, a docstring or a comment is skipped, using the stdlib `tokenize`, so a
test's sample source never registers a job; a file that doesn't tokenize falls
back to the raw match, and already-indexed unchanged files need
`codemap scan --rebuild` to pick the fix up), and records a `main` entry
for every `__main__` guard so a standalone script gets a Terminal actor
wherever its file landed (`entry` or `shared`), not only inside the entry
layer — see §18.

---

## 20. Authoring checks, call grounding and type resolution (M22)

The Learn/Packages/Simulate/Architecture prose is written by the
`codebase-to-course` skill and baked in by deterministic code. Two gaps made
that prose hard to trust, and one made the call graph itself the limit. This
milestone closes them without adding a dependency.

**`codemap check`** (`site/validate.py`) re-reads the raw `.codemap/*.json` and
compares every reference with the model `explore` builds. The loaders under
`site/` fail soft by design (a bad entry is dropped and the page shows less);
that is right for the page and wrong for the author, who never learned a
scenario or a `see` key went nowhere. An **error** is an entry that is dropped,
never attaches or points at nothing (a symbol key matching no node, with a
"did you mean"; a scenario left with fewer than two resolvable steps; an
unparseable file; an architecture component that is not a folder `architecture.py`
groups on; an unknown layer). A **warning** still renders but is probably not
what was meant (a key cut by the `max_symbols` budget; a walkthrough `see` to a
file the index doesn't hold, which the page shows as plain text; a library name
with no Packages page; a glossary term nothing uses). `--json` gives
`{ok, errors, warnings, issues[], authored[]}`; `--strict` exits 1 on errors;
`explore` prints a one-line stderr note when it finds errors. The skill runs
it last and must reach zero errors.

**`codemap calls <symbol> [--in|--out|--both] [--depth N] [--no-guesses] [--json]`**
(`calls.py`) prints the call edges `impact.call_graph()` resolved around a
symbol, each with file, line and confidence, as a tree (a repeated node is `(*)`
and not expanded, so every edge prints once and a cycle ends). It is how the
skill checks a scenario's steps and an "only X does Y" claim against the graph
instead of memory. A bare name matching several symbols lists the keys and
exits 1; a bare name also matches methods (`run` finds `Job.run`).

**Type resolution** (`enrich/typeflow.py`, since 0.6). `model.build()` and
`calls.build_graph()` (so `codemap calls` and `codemap mcp` too) fold
type-resolved calls into codemap's call graph right after `call_graph()`.
codemap's symbols and keys stay the source of truth, so nothing authored against
a key moves. The design is a port of codebase-memory-mcp's "Hybrid LSP" layer
(MIT, `internal/cbm/lsp/py_lsp.c` / `ts_lsp.c`), cut down to what a call graph
needs and written in Python over codemap's own tree-sitter parse, for Python,
JavaScript and TypeScript:

- *Bind.* Every scope's names: classes, functions, variables, parameters,
  imports. Imports are followed through `__init__.py`, `export * from` /
  `export { a as b } from` barrels, default and namespace imports, and
  `require`; an import that leaves the repo (stdlib / third-party, classified by
  `resolve.py`) is *external*.
- *Type an expression.* Parameter and return annotations (`Optional`, `X |
  None`, `list[X]`, `Promise<X>`, `Type[X]`, `Self`, `Annotated`/`Mapped`/...
  unwrapped), `x = Foo()` / `new Foo()`, `self.x = ...` in any method, class
  fields and TS constructor parameter properties, a function's return type
  (annotated, or every `return` agreeing), `with ... as`, `for x in xs`,
  `await`, `as Foo`, `super()`. Flow-insensitive and conservative: a name bound
  to two different types anywhere in its scope is *unknown*; `None`/`null`
  bindings are ignored; a `TypeVar` or type alias used as an annotation is
  unknown, never a class.
- *Decide each call site*: `resolved` to symbol keys (a method also reaches
  every override in a repo subclass, since that is what can run; an
  `@abstractmethod` / `...` / `raise NotImplementedError` stub is never a target
  itself, and a `Protocol` receiver is unknown), `external` (a builtin, stdlib or
  third-party target), or `unknown`.
- *Merge* (`engine.merge`). A resolved link codemap lacked is added
  (`via="types"`, `EXTRACTED` within a file, else `INFERRED`); an `AMBIGUOUS`
  codemap edge it confirms is upgraded; when **every** call to a name from one
  symbol is decided, codemap's `AMBIGUOUS` edges from it to the other same-named
  symbols are dropped. A confident codemap edge is never touched, and an unknown
  site changes nothing.
- *Reporting.* `data.engine` (`{name: "types", files, added, upgraded,
  dropped}`), the topbar badge "+ types" when something changed, and a `typed`
  tag with a tooltip (how it was found) on each type-resolved caller/callee in
  the inspector. `[engine] types = "off"` keeps the plain name-based graph.

**Routes** (`enrich/jsfacts.py`, `enrich/pyfacts.py`). The call graph has no edge
across an HTTP request. JS/TS requests and Express routes come from `jsfacts`;
Python requests (`requests` / `httpx` / `aiohttp` / a test client / `urlopen`,
only when the URL looks like one) from `pyfacts`, and Python server routes from
the `route` entry points codemap already records. `jsfacts.link` pairs them all,
across languages, into `data.routes` (`{url, method, callers[], handlers[]}` as
node indexes). Simulate's derived tree gets a `note` step ("`main` sends
`GET /report` ...") then the handler's `call`, the brief lists a **Route links**
section and crosses the same hop in `scenarios-derived.json`, and the
Architecture payload gets `requests` (kept apart from `links`: those are
layer-ordered imports, where a frontend calling a route handler would read as a
wrong-way import), drawn as a dashed labelled connector.

### Engine scope / non-goals

- Type resolution covers **Python, JavaScript and TypeScript** only; the other
  languages in §14 keep name-based, receiver-aware matching. Another language
  gets a resolver only on a user request.
- It is not a compiler: no generics instantiation beyond unwrapping, no
  narrowing (`isinstance`), no cross-call data flow. Unsure means unknown, and
  unknown means codemap's own edges stand.
- **No new language is added to the built-in indexer without a user request.**

Two decisions worth remembering. Through 0.5, broader resolution came from
*optionally reading* a codebase-memory-mcp index; 0.6 dropped that for a native
port so codemap is standalone (one install, nothing else to index or keep in
sync), keeping the engine *additive*: never authoritative, never a rewrite of
keys. And the frontend-to-backend hop is drawn only when both ends were found
in the code.

---

## 21. Live panel — `codemap live`

Learn a running web app by pointing at it. The page the user already knows is
the way in; the graph and the authored explanations are behind it.

- **The real app, not a copy.** A duplicate page would go stale and have no real
  data. The project's files are never written: a settings module on
  `PYTHONPATH` adds one middleware.
- **Element → template** is exact: tags are stamped with their source offset as
  Django compiles the template, and a stamp stops working once the text changes.
- **Template → values** resolves loop, `with` and `include` names to the names
  the view passed.
- **Value → code** is an estimate: a backward slice by name through the function
  that rendered the template. The page says so.
- **Calls and SQL** are what really ran for that request, limited to the slice.
- **Buttons and links** are resolved to their view and never pressed.
- **Local only:** `DEBUG` on, loopback address *and* loopback `Host`. SQL is
  shown without its parameter values.
- `codemap_live.py` runs in the target's Python, so it imports the standard
  library and Django only. Django is not a dependency of codemap.

Scope: Django templates over WSGI. Other frameworks need their own half.

---

## 9. Testing

`tests/fixtures/build_repo.py` constructs a **real git repository** via `subprocess`, with a
scripted commit sequence. Build this at M1, before the differ exists.

Required commits in the fixture:
1. initial multi-file project (Python + TypeScript)
2. add a function with callers
3. change a signature (structural)
4. change a body only (behavioral)
5. reformat + add comments only (cosmetic — must not be reported as behavioral)
6. rename a symbol and update all references
7. move a symbol to another file unchanged
8. delete a file
9. add an external dependency
10. a commit with a syntax error in one file (must not crash the run)

Each commit asserts an exact expected change set. This suite is the contract; a differ change
that alters it must be deliberate.

---

## 10. Known blind spots

Put this in the generated `README.md` verbatim:

- Dynamic imports, `getattr`/dictionary dispatch, string-based routing, dependency injection,
  metaclass-generated methods, and wrapping decorators are invisible or distorted in the graph
- At T1, caller lists are name-based: expect false positives, and false negatives across
  re-exports and capitalized module aliases
- Impact analysis is structural only. It cannot tell you whether a change is *correct*
- Intent marked `inferred` is a guess, not a record

---

## 11. Rules for the implementation agent

1. Milestones in order. Do not start M4 before M2's incremental test passes.
2. Stop at the M4 checkpoint and report before continuing.
3. The post-commit hook must never fail a commit. Wrap everything; exit 0 unconditionally.
4. M0–M7 must be fully functional with the LLM disabled. If a feature only works with M8 on,
   it is in the wrong milestone.
5. Never fabricate a graph edge or an intent. Unresolved is a valid, useful value; a wrong
   edge is worse than a missing one.
6. Adding a language must mean adding a registry entry and a `tags.scm` — nothing else at T1.
7. No dependencies beyond §4 without asking. Nothing from §3 "Non-goals", even partially.
8. If a decision in §5 seems to be causing a problem, stop and ask rather than working around it.
