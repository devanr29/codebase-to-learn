"""``codemap`` command-line entry point.

Subcommands: scan, explain, catchup, reviewed, note, install-hook, status, mcp, ...
Only a subset is wired up per milestone; unimplemented ones say so and exit 0
so a post-commit hook can never turn a stubbed command into a failed commit.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, config, db
from . import progress as _progress

_COUNT_QUERIES = {
    "commits": "SELECT COUNT(*) AS n FROM commits",
    "files": "SELECT COUNT(*) AS n FROM files",
    "symbols": "SELECT COUNT(*) AS n FROM symbols",
    "refs": "SELECT COUNT(*) AS n FROM refs",
    "changes": "SELECT COUNT(*) AS n FROM changes",
}


def _find_root(start: Path | None = None) -> Path:
    """Walk up from ``start`` to the nearest dir containing ``.codemap`` or ``.git``."""
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / config.CODEMAP_DIR).is_dir() or (candidate / ".git").is_dir():
            return candidate
    return cur


# --------------------------------------------------------------------------- status


def cmd_status(args: argparse.Namespace) -> int:
    root = _find_root(Path(args.path) if args.path else None)
    fresh = not (root / config.CODEMAP_DIR).exists()
    cfg = config.init(root)  # M0: status bootstraps .codemap/, config.toml, db
    conn = db.connect(cfg.db_path)
    db.migrate(conn)
    try:
        print(f"codemap {__version__}")
        print(f"root:        {root}")
        if fresh:
            print(f"initialized: {cfg.codemap_dir}")
        print(f"config:      {cfg.config_path}")
        schema_version = db.get_meta(conn, "schema_version", "?")
        last_indexed = db.get_meta(conn, "last_indexed_commit")
        last_reviewed = db.get_meta(conn, "last_reviewed_commit")
        graph_head = db.get_meta(conn, "graph_head")

        counts = {
            name: conn.execute(sql).fetchone()["n"]
            for name, sql in _COUNT_QUERIES.items()
        }
        by_tier = conn.execute(
            "SELECT tier, COUNT(*) AS n FROM files GROUP BY tier ORDER BY tier"
        ).fetchall()

        print(f"schema:      v{schema_version}")
        print(f"db:          {cfg.db_path}")
        print(f"last indexed:  {last_indexed or '(never)'}")
        print(f"last reviewed: {last_reviewed or '(never)'}")
        graph_desc = "worktree (uncommitted changes included)" if graph_head == "worktree" else (graph_head or "(none)")
        print(f"graph:         {graph_desc}")
        from .enrich import engine as _engine

        print(f"engine:        {_engine.describe(cfg)}")
        print("js facts:      " + ("off (engine.native = \"off\")" if cfg.engine.native == "off" else
                                   "on — web requests tied to routes (JS/TS, Python), config reads and browser storage (JS/TS)"))
        if sum(counts.values()) == 0:
            print("index:       empty")
        else:
            print("index:       " + ", ".join(f"{n} {name}" for name, n in counts.items()))
            if by_tier:
                tiers = ", ".join(f"T{row['tier']}: {row['n']}" for row in by_tier)
                print(f"files by tier: {tiers}")
        return 0
    finally:
        conn.close()


# ------------------------------------------------------------------- scan / explain


def cmd_scan(args: argparse.Namespace) -> int:
    from . import indexer

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.init(root)
    conn = db.connect(cfg.db_path)
    if getattr(args, "rebuild", False):
        # Drop every table and re-migrate from scratch, then fall through to
        # an ordinary full-history scan (since=None). Needed whenever parsing/
        # detection *output* changes for unchanged file content — an
        # incremental scan skips such files by content hash and would
        # silently keep their stale rows otherwise.
        conn.executescript(
            "DROP TABLE IF EXISTS meta; DROP TABLE IF EXISTS commits; "
            "DROP TABLE IF EXISTS files; DROP TABLE IF EXISTS file_versions; "
            "DROP TABLE IF EXISTS symbols; DROP TABLE IF EXISTS symbol_versions; "
            "DROP TABLE IF EXISTS refs; DROP TABLE IF EXISTS imports; "
            "DROP TABLE IF EXISTS entry_points; DROP TABLE IF EXISTS changes; "
            "DROP TABLE IF EXISTS intents;"
        )
        args.since = None
    db.migrate(conn)
    rep = _progress.from_args(args, command="scan", root=root)
    try:
        try:
            stats = indexer.scan(conn, cfg, since=args.since, progress=rep)
        finally:
            rep.close()
        print(
            f"indexed {stats.commits_indexed} commit(s), "
            f"{stats.files_parsed} file(s) parsed, "
            f"{stats.files_skipped} unchanged"
        )
        if stats.errors:
            print(f"{len(stats.errors)} file(s) could not be parsed (see below):")
            for path, msg in stats.errors[:20]:
                print(f"  {path}: {msg}")
        if stats.gaps:
            print(
                f"{len(stats.gaps)} file(s) parsed with gaps "
                "(syntax errors in part of the file; symbols elsewhere were still extracted)"
            )
        return 0
    finally:
        conn.close()


def cmd_explain(args: argparse.Namespace) -> int:
    from . import impact, indexer, report, semdiff

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet — run `codemap scan` first")
        return 0
    conn = db.connect(cfg.db_path)
    try:
        # "worktree" is the live pseudo-commit (spec M15) — uncommitted changes
        # included. It isn't a git ref, so it bypasses resolve_sha entirely.
        sha = indexer.WORKTREE_SHA if args.rev == "worktree" else indexer.resolve_sha(root, args.rev)
        parent = indexer.parent_sha(conn, sha)
        changes = semdiff.load_changes(conn, sha)
        if not changes and parent is not None:
            # recompute without persisting — explain never writes to the index;
            # analyze() below folds the impact summary in memory, so annotate()'s
            # DB UPDATE (which would match nothing here) is not needed
            changes = semdiff.diff_commits(conn, cfg, parent, sha, persist=False)
        impacts = impact.analyze(conn, cfg, parent, sha, changes) if changes else {}
        print(report.render_commit(conn, cfg, sha, changes=changes, impacts=impacts))
        if args.breakdown:
            print()
            semdiff.print_breakdown(sha, changes, impacts)
        return 0
    finally:
        conn.close()


# ------------------------------------------------------ catchup / reviewed / note


def cmd_catchup(args: argparse.Namespace) -> int:
    from . import digest

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet — run `codemap scan` first")
        return 0
    conn = db.connect(cfg.db_path)
    try:
        print(digest.catchup(conn, cfg))
        return 0
    finally:
        conn.close()


def cmd_snapshot(args: argparse.Namespace) -> int:
    from . import digest

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet — run `codemap scan` first")
        return 0
    conn = db.connect(cfg.db_path)
    try:
        body = digest.snapshot(conn, cfg)
        cfg.codemap_dir.mkdir(parents=True, exist_ok=True)
        out = cfg.codemap_dir / "snapshot.md"
        out.write_text(body + "\n", encoding="utf-8")
        print(body)
        print(f"\n(written to {out})")
        return 0
    finally:
        conn.close()


def cmd_explore(args: argparse.Namespace) -> int:
    import json as _json

    from . import db as _db
    from .site import model as _model

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet — run `codemap scan` first")
        return 0
    if getattr(args, "if_enabled", False) and not cfg.explore.rebuild_on_commit:
        return 0
    conn = _db.connect(cfg.db_path)
    # progress goes to stderr and never touches the --json/--emit-brief output
    # on stdout; `--quiet` (the post-commit hook's flag) silences it too, via
    # from_args(). Built and closed around model.build()+render() together so
    # the terminal is left clean before any of this command's own print()s.
    rep = _progress.from_args(args, command="explore", root=root)
    try:
        try:
            data = _model.build(
                conn,
                cfg,
                max_symbols=args.max_symbols or cfg.explore.max_symbols,
                max_snippet_lines=cfg.explore.max_snippet_lines,
                max_source_bytes=cfg.explore.max_source_bytes,
                progress=rep,
            )
            html = out = None
            if not data.get("empty") and not getattr(args, "emit_brief", False) and not args.json:
                from .site import render as _render

                with rep.phase("render") as p:
                    out = Path(args.out) if args.out else (cfg.codemap_dir / "explore.html")
                    html = _render.render(data)
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_text(html, encoding="utf-8")
                    p.set_summary(f"{len(html.encode('utf-8')) / 1_048_576:.1f} MB written")
        finally:
            rep.close()

        if data.get("empty"):
            print("index is empty — run `codemap scan` first")
            return 0
        if getattr(args, "emit_brief", False):
            from .site import brief as _brief

            paths = _brief.emit(conn, cfg, data)
            print(f"wrote {len(paths)} brief(s) under {cfg.codemap_dir / 'briefs'}")
            return 0
        if args.json:
            # the embedded file text is for the HTML page, not for tooling
            print(_json.dumps({k: v for k, v in data.items() if k != "sources"}, indent=2, sort_keys=True))
            return 0

        size_mb = len(html.encode("utf-8")) / 1_048_576
        if size_mb > 8:
            print(f"warning: {out.name} is {size_mb:.1f} MB", file=sys.stderr)
        if not args.quiet:
            from .site import validate as _validate

            bad = sum(1 for i in _validate.check_db(conn, cfg, data) if i.severity == _validate.ERROR)
            if bad:
                print(
                    f"{bad} problem{'' if bad == 1 else 's'} in the authored .codemap/*.json "
                    "(entries that won't show) — run `codemap check`",
                    file=sys.stderr,
                )
            s = data["stats"]
            print(
                f"wrote {out}  ({s['files']} files, {s['symbols']} symbols, "
                f"{s['edges']} edges)"
            )
        if args.open:
            import webbrowser

            webbrowser.open(out.resolve().as_uri())
        return 0
    finally:
        conn.close()



# --------------------------------------------------------------------------- check


def cmd_check(args: argparse.Namespace) -> int:
    """Compare the skill-authored ``.codemap/*.json`` with the graph and say what
    would be silently dropped. Exit 1 on errors only with ``--strict``."""
    import json as _json

    from .site import model as _model
    from .site import validate as _validate

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)

    def finish(issues: list, *, authored: list[str]) -> int:
        summary = _validate.summarize(issues)
        if args.json:
            print(_json.dumps({**summary, "authored": authored}, indent=2))
        elif not authored and not issues:
            print("codemap check: no authored files under .codemap/ — nothing to check")
        else:
            print(_validate.format_text(issues))
        return 1 if args.strict and not summary["ok"] else 0

    if not cfg.db_path.exists():
        return finish(
            [_validate.Issue("", "", _validate.ERROR, "no index yet — run `codemap scan` first")],
            authored=[],
        )
    authored = _validate.authored_files(cfg)
    if not authored:
        return finish([], authored=[])

    conn = db.connect(cfg.db_path)
    rep = _progress.from_args(args, command="check", root=root)
    try:
        try:
            data = _model.build(
                conn,
                cfg,
                max_symbols=cfg.explore.max_symbols,
                max_snippet_lines=cfg.explore.max_snippet_lines,
                max_source_bytes=0,
                progress=rep,
            )
        finally:
            rep.close()
        if data.get("empty"):
            return finish(
                [_validate.Issue("", "", _validate.ERROR, "index is empty — run `codemap scan` first")],
                authored=authored,
            )
        return finish(_validate.check_db(conn, cfg, data), authored=authored)
    finally:
        conn.close()


# --------------------------------------------------------------------------- calls


def cmd_calls(args: argparse.Namespace) -> int:
    """What a symbol calls (``--out``, the default) or what calls it (``--in``),
    read straight off the resolved call graph. Exit 1 when the symbol isn't
    found or the name is ambiguous, so a script can tell."""
    import json as _json

    from . import calls as _calls

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)

    def fail(error: str, message: str, candidates: list | None = None) -> int:
        if args.json:
            print(_json.dumps({"error": error, "message": message,
                               "candidates": [{"key": s.key, "file": s.file, "line": s.start}
                                              for s in candidates or []]}, indent=2))
        else:
            print(message)
            for s in (candidates or [])[:15]:
                print(f"  {s.key}   {s.where()}")
            if candidates and len(candidates) > 15:
                print(f"  ... and {len(candidates) - 15} more; use a `path::Name` key (`--json` lists them all)")
        return 1

    if not cfg.db_path.exists():
        return fail("no_index", "no index yet — run `codemap scan` first")
    conn = db.connect(cfg.db_path)
    try:
        sha = _calls.graph_sha(conn)
        if not sha:
            return fail("no_index", "index is empty — run `codemap scan` first")
        symbols = _calls.load_symbols(conn, sha)
        hits = _calls.find(symbols, args.target)
        if not hits:
            return fail("not_found", f"no symbol matches {args.target!r} — try a `path::Name` key "
                                     "(`codemap explore --json` lists them)")
        if len(hits) > 1:
            return fail("ambiguous", f"{args.target!r} matches {len(hits)} symbols — use one of these keys:", hits)
        target = hits[0]

        g = _calls.build_graph(conn, cfg, sha)
        raw_lines = _calls.call_lines(conn, sha)
    finally:
        conn.close()

    depth = max(1, args.depth)
    directions = ("out", "in") if args.direction == "both" else (args.direction,)
    results = {}
    for d in directions:
        edges, truncated = _calls.walk(g, target.key, direction=d, depth=depth, guesses=not args.no_guesses)
        results[d] = (edges, truncated, _calls.edge_lines(edges, symbols, raw_lines, g))

    if args.json:
        payload = {
            "target": {"key": target.key, "kind": target.kind, "file": target.file, "line": [target.start, target.end]},
            "depth": depth,
        }
        for d, (edges, truncated, lines) in results.items():
            payload[d] = _calls.as_dict(symbols, target, edges, truncated, direction=d, lines=lines)
        print(_json.dumps(payload, indent=2))
        return 0

    titles = {"out": "calls (what it calls)", "in": "callers (what calls it)"}
    for i, (d, (edges, truncated, lines)) in enumerate(results.items()):
        if i:
            print()
        if len(results) > 1:
            print(f"# {titles[d]}")
        if not edges:
            print(f"{target.key}   {target.where()}")
            print("  (no resolved " + ("calls out of it)" if d == "out" else "callers)"))
            continue
        print("\n".join(_calls.render_tree(symbols, target, edges, direction=d, lines=lines)))
        if truncated:
            print(f"  ... more beyond depth {depth} (raise --depth)")
    return 0


# --------------------------------------------------------------------------- trace


def cmd_trace(args: argparse.Namespace) -> int:
    """Record a real run of the target codebase for the Simulate tab's Lane 3
    (see ``codemap/tracer.py``). Runs *in this process* -- pass what you'd
    type after ``python``, e.g. ``codemap trace -- -m codemap explore``."""
    from . import tracer as _tracer

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet -- run `codemap scan` first")
        return 0
    argv = list(args.cmd or [])
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("codemap trace: nothing to run -- pass a command after `--`", file=sys.stderr)
        return 2

    name = args.name or " ".join(argv)
    # Built *before* tracer.record() swaps sys.stdout/sys.stderr for its
    # capture tee, so the reporter's bound stream is the real terminal, never
    # the tee -- see progress.Reporter's stream-binding note and
    # tracer._CaptureStream.
    rep = _progress.from_args(args, command="trace", root=root)
    try:
        trace = _tracer.record(cfg, argv, name=name, values=args.values, progress=rep)
    finally:
        rep.close()
    out_path = _tracer.write(cfg, trace)
    n_steps = len(trace["steps"])
    msg = f"wrote {out_path}  ({n_steps} step{'' if n_steps == 1 else 's'})"
    if trace.get("truncated"):
        msg += f" -- truncated at {_tracer.MAX_STEPS}"
    if trace.get("crashed"):
        msg += "\n  target raised: " + trace["crashed"]
    print(msg)
    return 0


def cmd_live(args: argparse.Namespace) -> int:
    """Run a Django project locally with the Inspect panel (``codemap/live``)."""
    from . import live

    root = _find_root(Path(args.path) if args.path else None)
    try:
        return live.run(root, args.project, args.port, args.python)
    except live.LiveError as e:
        print(f"codemap live: {e}", file=sys.stderr)
        return 2


def cmd_reviewed(args: argparse.Namespace) -> int:
    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.load(root)
    if not cfg.db_path.exists():
        print("no index yet — run `codemap scan` first")
        return 0
    conn = db.connect(cfg.db_path)
    try:
        from . import indexer

        sha = indexer.resolve_sha(root, args.rev or "HEAD")
        db.set_meta(conn, "last_reviewed_commit", sha)
        print(f"marked {sha[:7]} as reviewed")
        return 0
    finally:
        conn.close()


def cmd_note(args: argparse.Namespace) -> int:
    from . import intent

    root = _find_root(Path(args.path) if args.path else None)
    cfg = config.init(root)
    note_path = intent.write_note(cfg, args.text)
    print(f"intent recorded at {note_path} (consumed on the next commit's scan)")
    return 0


def cmd_install_hook(args: argparse.Namespace) -> int:
    from . import intent

    root = _find_root(Path(args.path) if args.path else None)
    return intent.install_hook(root)


def cmd_mcp(args: argparse.Namespace) -> int:
    """Serve the repo to an AI assistant over MCP (stdio). Read tools, open
    questions, and verified writes to ``.codemap/*.json`` -- see ``query.py``."""
    from . import mcp_server

    return mcp_server.main(Path(args.path) if args.path else None)


# --------------------------------------------------------------------------- parser


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="codemap", description=__doc__.splitlines()[0])
    p.add_argument("--version", action="version", version=f"codemap {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, fn, help_: str) -> argparse.ArgumentParser:
        sp = sub.add_parser(name, help=help_)
        sp.add_argument("--path", help="repo path (default: search up from cwd)")
        sp.add_argument(
            "--no-progress", action="store_true",
            help="plain output only — no animated progress display",
        )
        sp.set_defaults(func=fn)
        return sp

    add("status", cmd_status, "show index state")

    sp = add("scan", cmd_scan, "index commits into the graph")
    sp.add_argument("--since", help="index from this commit forward (default: last indexed)")
    sp.add_argument(
        "--rebuild", action="store_true",
        help="drop the existing index and re-scan full history from scratch "
             "(use after a codemap upgrade that changes parsing/detection, since "
             "an incremental scan skips unchanged files by content hash)",
    )

    sp = add("explain", cmd_explain, "print the markdown change entry for a commit")
    sp.add_argument(
        "rev", nargs="?", default="HEAD",
        help="commit, or 'worktree' for uncommitted changes (default: HEAD)",
    )
    sp.add_argument("--breakdown", action="store_true", help="also print the raw change list")

    add("catchup", cmd_catchup, "digest every change since the last-reviewed marker")
    add("snapshot", cmd_snapshot, "render the current architecture snapshot")

    sp = add("explore", cmd_explore, "render the self-contained explore.html surface")
    sp.add_argument("--out", help="output path (default: .codemap/explore.html)")
    sp.add_argument("--json", action="store_true", help="print the graph model as JSON, write nothing")
    sp.add_argument("--emit-brief", action="store_true", help="write module briefs for the course-authoring skill")
    sp.add_argument("--max-symbols", type=int, default=0, help="cap graph nodes (default: config)")
    sp.add_argument("--open", action="store_true", help="open the result in a browser")
    sp.add_argument("--quiet", action="store_true", help="suppress the summary line and progress output")
    sp.add_argument("--if-enabled", action="store_true",
                    help="no-op unless [explore] rebuild_on_commit is true (used by the hook)")

    sp = add("check", cmd_check, "check the skill-authored .codemap/*.json against the graph")
    sp.add_argument("--json", action="store_true", help="machine-readable result: ok, errors, warnings, issues")
    sp.add_argument("--strict", action="store_true", help="exit 1 when there are errors")

    sp = add("calls", cmd_calls, "show what a symbol calls, or what calls it, from the call graph")
    sp.add_argument("target", help="a symbol key (path::Name), a qualified name (Class.method) or a bare name")
    way = sp.add_mutually_exclusive_group()
    way.add_argument("--out", dest="direction", action="store_const", const="out", help="what it calls (default)")
    way.add_argument("--in", dest="direction", action="store_const", const="in", help="what calls it")
    way.add_argument("--both", dest="direction", action="store_const", const="both", help="both directions")
    sp.set_defaults(direction="out")
    sp.add_argument("--depth", type=int, default=3, help="hops to follow (default: 3)")
    sp.add_argument("--no-guesses", action="store_true", help="leave out AMBIGUOUS edges (name-only matches)")
    sp.add_argument("--json", action="store_true", help="machine-readable nodes and edges")

    sp = add("trace", cmd_trace, "record a real run for the Simulate tab (Lane 3)")
    sp.add_argument("--name", help="scenario title (default: the command itself)")
    sp.add_argument("--values", action="store_true", help="capture call-argument reprs (truncated; secret-named args redacted)")
    sp.add_argument("cmd", nargs=argparse.REMAINDER, help="what to run, e.g. `-- -m codemap explore`")

    sp = add("live", cmd_live, "run a Django project locally and click its pages to see the code behind them")
    sp.add_argument("project", nargs="?", help="manage.py or its folder (default: the only one in the repo)")
    sp.add_argument("--port", type=int, default=8000, help="default: 8000")
    sp.add_argument("--python", help="the project's Python (default: its .venv)")

    sp = add("reviewed", cmd_reviewed, "advance the last-reviewed marker")
    sp.add_argument("rev", nargs="?", default="HEAD", help="commit (default: HEAD)")

    sp = add("note", cmd_note, "record the intent for the next commit")
    sp.add_argument("text", help="what the next commit is meant to do")

    add("install-hook", cmd_install_hook, "install the post-commit hook")

    add("mcp", cmd_mcp, "serve this repo to an AI assistant over MCP (stdio)")

    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # em dashes in report output
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        sys.stderr.write("\ninterrupted\n")
        return 130


if __name__ == "__main__":
    sys.exit(main())
