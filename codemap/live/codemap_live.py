"""The half of ``codemap live`` that runs inside the target Django app.

Loaded by the *target's* Python through ``PYTHONPATH``, so it may use only the
standard library and Django itself, never the rest of codemap.

- Every HTML tag in a project template is stamped, in memory, with where it was
  written (``data-cm="<template id>:<offset>"``). No file is changed.
- Each request records the project functions that ran, from which line they were
  called, and the SQL they sent (statement text only, never its values).
- ``/__codemap__/explain`` joins the two for the element that was clicked.

Local development only: it shows source code, so it answers to nobody but a
browser on this computer, and refuses to load with ``DEBUG`` off.
"""

from __future__ import annotations

import ast
import contextlib
import functools
import inspect
import json
import os
import re
import sys
import textwrap
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from pathlib import Path

ROOT = Path(os.environ.get("CODEMAP_LIVE_ROOT") or ".").resolve()
PREFIX = "/__codemap__/"
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
MAX_REQUESTS = 50
MAX_SQL = 500
MAX_TREE = 60

_state = threading.local()
_templates: dict[str, str] = {}               # template id -> path in the repo
_records: "OrderedDict[str, Record]" = OrderedDict()
_lock = threading.Lock()


@functools.lru_cache(maxsize=None)
def project_path(filename) -> str | None:
    """Path relative to the repo, or None for anything that isn't its own code."""
    if not filename or str(filename).startswith("<"):                    # "<frozen abc>", "<string>"
        return None
    try:
        path = Path(filename).resolve()
        rel = path.relative_to(ROOT)
    except (TypeError, ValueError, OSError):
        return None
    if path == Path(__file__).resolve() or {"site-packages", "dist-packages", "node_modules"} & set(rel.parts):
        return None
    return rel.as_posix()


# ------------------------------------------------------------------ templates

_DJANGO = r"\{%.*?%\}|\{\{.*?\}\}|\{#.*?#\}"
_TEXT = re.compile(
    rf"<!--.*?-->|<(script|style|title)\b.*?</\1\s*>|{_DJANGO}|<(?P<tag>[a-zA-Z][\w-]*)(?=[\s>/{{])", re.S | re.I)
_IN_TAG = re.compile(
    rf"{_DJANGO}|\"(?:{_DJANGO}|\{{(?![%{{#])|[^\"{{])*\"|'(?:{_DJANGO}|\{{(?![%{{#])|[^'{{])*'|(?P<end>>)", re.S)
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}


def _tag_end(src: str, pos: int) -> int:
    """Just past the ``>`` closing the tag that ``pos`` is inside of."""
    for m in _IN_TAG.finditer(src, pos):
        if m["end"]:
            return m.end()
    return len(src)


def mark_id(path: str, src: str) -> str:
    """Changes with the text, so an old page never points into an edited template."""
    return format(zlib.crc32(f"{path}\n{src}".encode()), "x")


def stamp(src: str, template_id: str) -> str:
    """``src`` with every HTML tag marked; line numbers stay the same."""
    out, done, pos = [], 0, 0
    while m := _TEXT.search(src, pos):
        pos = m.end()
        if m["tag"]:
            out += [src[done:pos], f' data-cm="{template_id}:{m.start()}"']
            done = pos
            pos = _tag_end(src, pos)
    return "".join(out) + src[done:]


def element_end(src: str, start: int) -> int:
    """Where the element that starts at ``start`` ends."""
    name = re.match(r"<([\w-]+)", src[start:])[1]
    end = _tag_end(src, start + 1)
    if name.lower() in _VOID or src[end - 2:end] == "/>":
        return end
    depth = 1
    for m in re.finditer(rf"<(/?){re.escape(name)}(?=[\s>/{{])", src[end:], re.I):
        depth += -1 if m[1] else 1
        if not depth:
            return _tag_end(src, end + m.end())
    return end


_NAME = re.compile(r"[A-Za-z_][\w.]*")
_KEYWORDS = {"and", "or", "not", "in", "is", "if", "else", "True", "False", "None", "as", "with", "only", "by"}


def _resolve(name: str, scope: dict[str, str]) -> str:
    head, _, rest = name.partition(".")
    if head not in scope:
        return name
    return scope[head] + ("." + rest if rest else "")


def _assignments(text: str, scope: dict[str, str]) -> dict[str, str]:
    return {k: _resolve(v, scope) for k, v in re.findall(r"(\w+)=([A-Za-z_][\w.]*)", text)}


def scope_at(src: str, pos: int, outer: dict[str, str]) -> dict[str, str]:
    """What each loop or ``with`` variable stands for at ``pos``."""
    stack = [dict(outer)]
    for m in re.finditer(r"\{%-?\s*(\w+)\s*(.*?)\s*%\}", src[:pos], re.S):
        tag, args = m[1], m[2]
        if tag == "for":
            names, _, items = args.partition(" in ")
            found = _NAME.match(items.strip())
            source = _resolve(found[0], stack[-1]) + "[]" if found else "?"
            stack.append({**stack[-1], **{n.strip(): source for n in names.split(",")}})
        elif tag == "with":
            stack.append({**stack[-1], **_assignments(args, stack[-1])})
        elif tag in ("endfor", "endwith") and len(stack) > 1:
            stack.pop()
    return stack[-1]


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def template_scope(chain: list[tuple[str, int]]) -> dict[str, str]:
    """Variables visible at ``chain[0]``. The rest of the chain is the nearest
    enclosing element in each template that includes the one before it."""
    (path, pos), outer = chain[0], {}
    if len(chain) > 1:
        parent, parent_pos = chain[1]
        src = read(parent)
        for m in re.finditer(r"\{%\s*include\s+[\"']([^\"']+)[\"']\s*(.*?)\s*%\}", src[parent_pos:], re.S):
            if path.endswith("/" + m[1]):
                inside = scope_at(src, parent_pos + m.start(), template_scope(chain[1:]))
                outer = {**inside, **_assignments(m[2], inside)}
                break
    return scope_at(read(path), pos, outer)


def expressions(src: str, start: int, end: int, scope: dict[str, str]) -> list[dict]:
    """Every value shown or tested between two offsets, traced to the view's own names."""
    found: dict[str, str] = {}
    for m in re.finditer(r"\{\{\s*(.*?)\s*\}\}|\{%\s*(for|if|elif|include|with)\s+(.*?)\s*%\}", src[start:end], re.S):
        text = m[1] or m[3]
        text = re.sub(r"\"[^\"]*\"|'[^']*'", " ", text)
        text = re.sub(r"\|\w+(:[\w.]+)?", " ", text)                 # filters and their arguments
        if m[2] == "for":
            text = text.partition(" in ")[2]
        elif m[2] in ("include", "with"):
            text = " ".join(re.findall(r"=([A-Za-z_][\w.]*)", text))
        here = scope_at(src[start:], m.start(), scope)
        for name in _NAME.findall(text):
            if name not in _KEYWORDS and not name.startswith(("forloop", "block.")):
                found.setdefault(_resolve(name, here), name)
    return [{"name": name, "from": full} for full, name in found.items()]


# ------------------------------------------------------- where a value is made


def _bound(target) -> set[str]:
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        return set().union(*map(_bound, target.elts)) if target.elts else set()
    if isinstance(target, (ast.Subscript, ast.Attribute, ast.Starred)):
        return _bound(target.value)
    return set()


def _names(node) -> set[str]:
    return {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}


def _binding(st, hints: set[str]):
    """(names bound, expressions they come from) for one statement."""
    if isinstance(st, ast.Assign):
        return set().union(*map(_bound, st.targets)), [st.value]
    if isinstance(st, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr)):
        return _bound(st.target), [st.value] if st.value else []
    if isinstance(st, (ast.For, ast.AsyncFor)):
        rows = getattr(st.iter, "elts", None)
        # a loop over a literal table: keep only the row the template asked for
        if rows and all(isinstance(r, (ast.Tuple, ast.List)) and r.elts for r in rows):
            picked = [r for r in rows if isinstance(r.elts[0], ast.Constant) and r.elts[0].value in hints]
            return _bound(st.target), picked or [st.iter]
        return _bound(st.target), [st.iter]
    if isinstance(st, ast.withitem) and st.optional_vars:
        return _bound(st.optional_vars), [st.context_expr]
    if isinstance(st, ast.Expr) and isinstance(st.value, ast.Call) and isinstance(st.value.func, ast.Attribute):
        return _bound(st.value.func.value), [st.value]                # rows.append(...)
    if isinstance(st, ast.FunctionDef):
        return {st.name}, [st]
    return set(), []


def definition(source: str, line: int, kinds=(ast.FunctionDef, ast.AsyncFunctionDef)):
    """The function whose ``def`` or first decorator is on ``line``."""
    return next((n for n in ast.walk(ast.parse(source))
                 if isinstance(n, kinds) and line in (n.lineno, *(d.lineno for d in n.decorator_list))), None)


def origin(source: str, first_line: int, render_line: int | None, value: str) -> list[tuple[int, int]] | None:
    """Line spans of the function at ``first_line`` that build the context value
    ``value`` (a dotted path). None when the function doesn't pass that name.

    shortcut: follows names only, so it can list a line that turns out not to
    matter; a value changed through another name (an alias) is missed.
    """
    fn = definition(source, first_line)
    if fn is None:
        return None
    key, hints = re.split(r"[.\[]", value)[0], set(re.split(r"[.\[\]]+", value)[1:])
    if render_line is None:
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Return) and n.value]
    else:
        calls = [n for n in ast.walk(fn) if isinstance(n, ast.Call) and n.lineno <= render_line <= n.end_lineno]
    dicts = [d for c in calls for d in ast.walk(c) if isinstance(d, ast.Dict)]
    passed = {a.id for c in calls for a in ([c.value] if isinstance(c, ast.Return) else c.args) if isinstance(a, ast.Name)}
    for st in ast.walk(fn):                                            # context = {...}; context["x"] = ...
        if isinstance(st, ast.Assign):
            for t in st.targets:
                if _bound(t) & passed:
                    if isinstance(st.value, ast.Dict):
                        dicts.append(st.value)
                    if isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant):
                        dicts.append(ast.Dict([t.slice], [st.value]))
    values = [v for d in dicts for k, v in zip(d.keys, d.values) if isinstance(k, ast.Constant) and k.value == key]
    values = values or [v for d in dicts for k, v in zip(d.keys, d.values) if k is None]    # {**summary}
    if not values:
        return None

    last = render_line or fn.end_lineno
    spans = {(v.lineno, v.end_lineno) for v in values}
    todo, seen = set().union(*map(_names, values)), set()
    while todo:
        name = todo.pop()
        seen.add(name)
        for st in ast.walk(fn):
            if st is fn or getattr(st, "lineno", 0) > last:
                continue
            bound, exprs = _binding(st, hints)
            if name in bound:
                for e in exprs:
                    whole = isinstance(st, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Expr))
                    spans.add((st.lineno, st.end_lineno) if whole else (e.lineno, e.end_lineno))
                    todo |= _names(e) - seen
    return sorted(spans)


# ------------------------------------------------------------ what really ran


@functools.lru_cache(maxsize=None)
def node_of(code) -> tuple[str, str, int] | None:
    """(file, qualified name, first line) of a project function."""
    if code.co_name.startswith("<") or not code.co_flags & inspect.CO_OPTIMIZED:
        return None                                                     # lambdas, comprehensions, class bodies
    path = project_path(code.co_filename)
    if path is None:
        return None
    name = getattr(code, "co_qualname", code.co_name).replace(".<locals>", "")
    return path, name, code.co_firstlineno


def call_site(frame):
    """The nearest project function at or above ``frame``, and the line it is on.

    Stops where Django hands the request on: past that are middleware, which
    wrap every page and made none of it."""
    while frame and not frame.f_globals.get("__name__", "").startswith("django.core.handlers"):
        if node := node_of(frame.f_code):
            return node, frame.f_lineno
        frame = frame.f_back
    return None, 0


class Record:
    """What one request did.

    shortcut: sys.setprofile sees every call, so a page that makes very many is
    several times slower; move to sys.monitoring (3.12+) if that gets in the way.
    """

    def __init__(self, request):
        self.id = uuid.uuid4().hex
        self.request = f"{request.method} {request.path}"
        self.calls: dict[tuple, int] = {}                              # (caller, line, callee) -> times
        self.sql: list[dict] = []
        self.n_sql = 0
        self.page = (None, 0)                                          # where the view rendered its template
        self.tags: dict[str, tuple] = {}                               # template -> the template tag that drew it
        self.depth = 0
        self.view = None

    def profile(self, frame, event, arg):
        if event == "call" and (node := node_of(frame.f_code)):
            caller, line = call_site(frame.f_back)
            key = (caller, line, node)
            self.calls[key] = self.calls.get(key, 0) + 1

    def query(self, execute, sql, params, many, context):
        started = time.perf_counter()
        try:
            return execute(sql, params, many, context)
        finally:
            self.n_sql += 1
            if len(self.sql) < MAX_SQL:
                node, line = call_site(sys._getframe(1))
                self.sql.append({"sql": str(sql), "ms": round((time.perf_counter() - started) * 1000, 1),
                                 "node": node, "line": line, "in_template": self.depth > 0})


def locate(func) -> dict:
    """Name and place of a view, whatever it is wrapped in."""
    while True:
        inner = (getattr(func, "view_class", None) or getattr(func, "__wrapped__", None)
                 or (func.func if isinstance(func, functools.partial) else None))
        if inner is None:
            break
        func = inner
    name = getattr(func, "__qualname__", type(func).__qualname__).replace(".<locals>", "")
    try:
        path = project_path(inspect.getsourcefile(func))
        line = inspect.getsourcelines(func)[1]
    except (TypeError, OSError):
        path, line = None, 0
    return {"name": name, "module": getattr(func, "__module__", "") or "", "path": path, "line": line}


# -------------------------------------------------------------------- answers


def explanations() -> dict:
    """Read every time, so a newly written explanation shows without a restart."""
    try:
        found = json.loads((ROOT / ".codemap" / "explanations.json").read_text(encoding="utf-8"))["symbols"]
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


def describe(node, written: dict) -> dict:
    path, name, line = node
    entry = written.get(f"{path}::{name}")
    entry = entry if isinstance(entry, dict) else {}
    return {"name": name, "path": path, "line": line, "what": entry.get("what", ""), "why": entry.get("why", "")}


def call_tree(record: Record, start, spans, written) -> tuple[list[dict], set]:
    """Calls made from ``start`` (only from ``spans``, when given), and theirs."""
    seen: set = set()

    def children(node, within, depth):
        out: dict = {}
        for (caller, line, callee), times in record.calls.items():
            if caller != node or callee in seen or len(seen) >= MAX_TREE:
                continue
            if within is not None and not any(a <= line <= b for a, b in within):
                continue
            seen.add(callee)
            out[callee] = {**describe(callee, written), "times": times}
        for callee, item in out.items():
            item["times"] = sum(n for (c, _, x), n in record.calls.items() if c == node and x == callee)
            item["calls"] = children(callee, None, depth + 1) if depth < 6 else []
        return list(out.values())

    return children(start, spans, 0), seen


def explain(record: Record | None, chain: list[tuple[str, int]]) -> dict:
    path, pos = chain[0]
    src = read(path)
    end = element_end(src, pos)
    values = expressions(src, pos, end, template_scope(chain))
    written = explanations()
    answer: dict = {
        "template": {"path": path, "line": src.count("\n", 0, pos) + 1, "code": src[pos:min(end, pos + 600)],
                     "cut": end - pos > 600},
        "values": values[:12], "more_values": max(0, len(values) - 12),
    }
    if record is None:
        answer["note"] = "The server restarted since this page was loaded. Reload the page to see which code ran."
        return answer

    drawn_by = record.tags.get(path)
    node, line = (drawn_by, None) if drawn_by else record.page
    answer["request"], answer["view"], answer["n_sql"] = record.request, record.view, record.n_sql
    if record.view and record.view["path"]:
        answer["view"] = {**record.view, **describe((record.view["path"], record.view["name"], record.view["line"]), written)}
    if node is None:
        return answer
    if record.view is None or node[:2] != (record.view["path"], record.view["name"]):
        answer["maker"] = describe(node, written)

    source = read(node[0])
    spans: set[tuple[int, int]] = set()
    for v in values:
        found = origin(source, node[2], line, v["from"])
        v["known"] = found is not None
        spans.update(found or ())
    if not spans:
        return answer
    lines = source.splitlines()
    answer["steps"] = [{"line": a, "code": inspect.cleandoc("\n".join(lines[a - 1:b]))} for a, b in sorted(spans)]
    answer["ran"], reached = call_tree(record, node, spans, written)
    answer["sql"] = [
        {"sql": q["sql"], "ms": q["ms"], "by": q["node"][1], "path": q["node"][0], "line": q["line"]}
        for q in record.sql if q["node"] and not q["in_template"]
        and (q["node"] in reached or (q["node"] == node and any(a <= q["line"] <= b for a, b in spans)))]
    return answer


def function_code(path: str, name: str, line: int) -> dict:
    """One function or class of the project. Never a whole file: a settings file
    can hold passwords."""
    if not path.endswith(".py") or project_path(ROOT / path) != path:
        return {"error": "That is not a Python file of this project."}
    source = read(path)
    node = definition(source, line, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    if node is None or node.name != name.rpartition(".")[2]:
        return {"error": f"{path} changed since this page was loaded. Reload the page and click again."}
    first = min([node.lineno, *(d.lineno for d in node.decorator_list)])
    return {"line": first, "code": textwrap.dedent("\n".join(source.splitlines()[first - 1:node.end_lineno]))}


def explain_action(method: str, path: str) -> dict:
    """What a link or button would run. It is looked up, never called."""
    from django.urls import Resolver404, resolve
    try:
        view = locate(resolve(path).func)
    except Resolver404:
        return {"method": method, "path": path, "view": None}
    if view["path"]:
        view |= describe((view["path"], view["name"], view["line"]), explanations())
    return {"method": method, "path": path, "view": view}


# ----------------------------------------------------------------- middleware


def install() -> None:
    """Stamp project templates as Django compiles them, and note who renders."""
    from django.template.base import Template
    if getattr(Template, "_codemap", False):
        return
    compile_, render = Template.__init__, Template.render

    def init(self, template_string, origin=None, name=None, engine=None):
        path = project_path(getattr(origin, "name", None))
        if path and path.endswith((".html", ".htm")):
            template_string = str(template_string)
            template_id = mark_id(path, template_string)
            _templates[template_id] = path
            template_string = stamp(template_string, template_id)
        compile_(self, template_string, origin, name, engine)

    def render_(self, context):
        record = getattr(_state, "record", None)
        if record is None:
            return render(self, context)
        caller = sys._getframe(1)
        if record.depth == 0:
            record.page = call_site(caller)
        elif func := getattr(caller.f_locals.get("self"), "func", None):     # an inclusion tag
            code = getattr(inspect.unwrap(func), "__code__", None)
            path = project_path(getattr(self.origin, "name", None))
            if code and path and (node := node_of(code)):
                record.tags[path] = node
        record.depth += 1
        try:
            return render(self, context)
        finally:
            record.depth -= 1

    Template.__init__, Template.render, Template._codemap = init, render_, True


class Panel:
    def __init__(self, get_response):
        from django.conf import settings
        from django.core.exceptions import MiddlewareNotUsed
        if not settings.DEBUG:
            raise MiddlewareNotUsed("codemap live only runs with DEBUG on")
        self.get_response = get_response
        install()

    def __call__(self, request):
        host = re.sub(r":\d+$", "", request.META.get("HTTP_HOST", "")).strip("[]").lower()
        # the Host check also keeps out tunnels and proxies, which connect from this computer
        if host not in LOCAL_HOSTS or request.META.get("REMOTE_ADDR") not in LOCAL_HOSTS:
            return self.get_response(request)
        if request.path.startswith(PREFIX):
            return self.serve(request)

        from django.db import connections
        record = _state.record = Record(request)
        before = sys.getprofile()
        with contextlib.ExitStack() as stack:
            for connection in connections.all():
                stack.enter_context(connection.execute_wrapper(record.query))
            sys.setprofile(record.profile)
            try:
                response = self.get_response(request)
            finally:
                sys.setprofile(before)
                _state.record = None
        match = getattr(request, "resolver_match", None)
        record.view = locate(match.func) if match else None
        return self.add_panel(response, record)

    def add_panel(self, response, record):
        if (response.streaming or response.has_header("Content-Encoding")
                or not response.get("Content-Type", "").startswith("text/html")):
            return response
        head, body, tail = response.content.rpartition(b"</body>")
        if not body:
            return response
        with _lock:
            _records[record.id] = record
            while len(_records) > MAX_REQUESTS:
                _records.popitem(last=False)
        script = f'<script src="{PREFIX}panel.js" data-request="{record.id}" defer></script>'
        response.content = head + script.encode() + body + tail
        if response.has_header("Content-Length"):
            response["Content-Length"] = str(len(response.content))
        return response

    def serve(self, request):
        from django.http import HttpResponse, JsonResponse
        if request.path == PREFIX + "panel.js":
            response = HttpResponse(Path(__file__).with_name("panel.js").read_bytes(), content_type="text/javascript; charset=utf-8")
        elif request.path == PREFIX + "explain" and request.method == "GET":
            response = JsonResponse(self.answer(request.GET))
        elif request.path == PREFIX + "code" and request.method == "GET":
            response = JsonResponse(self.code(request.GET))
        else:
            response = HttpResponse(status=404)
        response["Cache-Control"] = "no-store"
        return response

    def code(self, query) -> dict:
        try:
            return function_code(query["path"], query["name"], int(query["line"]))
        except (KeyError, ValueError, OSError, SyntaxError):
            return {"error": "This code could not be read. Reload the page and click again."}

    def answer(self, query) -> dict:
        try:
            chain = []
            for mark in query.getlist("at"):
                template_id, _, pos = mark.partition(":")
                path = _templates[template_id]
                if mark_id(path, read(path)) != template_id:
                    return {"error": f"{path} changed since this page was loaded. Reload the page and click again."}
                chain.append((path, int(pos)))
            answer = explain(_records.get(query.get("request", "")), chain) if chain else {}
        except (KeyError, ValueError, OSError):
            answer = {"error": "This page is older than the running server. Reload it and click again."}
        if query.get("path"):
            answer["action"] = explain_action(query.get("method", "GET").upper(), query["path"])
        return answer
