"""`codemap live`: template marks, tracing a shown value to its code, and the
panel inside a real Django project (skipped where Django isn't installed)."""

import json
import re
import subprocess
import sys
import textwrap

import pytest

from codemap import live
from codemap.live import codemap_live as panel


def marks(src):
    out = panel.stamp(src, "t")
    return out, [int(p) for p in re.findall(r'data-cm="t:(\d+)"', out)]


def test_stamp_marks_every_real_tag_and_nothing_else():
    src = (
        "<!-- <b>no</b> --><script>if (a <b) {}</script>\n"
        "<tr{% if x > 1 %} class=\"n\"{% endif %}><td title=\"<i>\">{{ v }}</td></tr>\n"
        "<a href=\"{% url \"home\" %}\">{% if a <b %}x{% endif %}</a><br/>"
    )
    out, found = marks(src)
    assert [src[p:p + 3] for p in found] == ["<tr", "<td", "<a ", "<br"]
    assert out.count("\n") == src.count("\n")
    assert re.sub(r' data-cm="t:\d+"', "", out) == src


def test_element_end_handles_nesting_and_void_tags():
    src = "<div><div>a</div><img src='>'>b</div><p>c</p>"
    assert src[:panel.element_end(src, 0)] == "<div><div>a</div><img src='>'>b</div>"
    img = src.index("<img")
    assert src[img:panel.element_end(src, img)] == "<img src='>'>"


def test_values_are_traced_through_loops_and_includes(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "ROOT", tmp_path)
    (tmp_path / "t").mkdir()
    page = '<table>{% include "head.html" with list=lists.day %}{% for d in lists.day.rows %}<td>{{ d.total|floatformat:n }}</td>{% endfor %}</table>'
    head = "{% for c in list.cells %}<th>{{ c.title }}</th>{% endfor %}"
    (tmp_path / "t/page.html").write_text(page, encoding="utf-8")
    (tmp_path / "t/head.html").write_text(head, encoding="utf-8")

    def values(chain):
        src = panel.read(chain[0][0])
        return [v["from"] for v in panel.expressions(src, chain[0][1], panel.element_end(src, chain[0][1]), panel.template_scope(chain))]

    assert values([("t/page.html", page.index("<td"))]) == ["lists.day.rows[].total"]
    assert values([("t/head.html", head.index("<th")), ("t/page.html", 0)]) == ["lists.day.cells[].title"]


VIEW = textwrap.dedent('''\
    def view(request):
        rows = load()
        trend = by_day(rows)
        best = top(rows)
        unused = other()
        lists = {}
        for name, items in (("day", trend), ("best", best)):
            lists[name] = arrange(items)
        return render(request, "page.html", {"lists": lists, "user": who(), **extra(rows)})
''')


@pytest.mark.parametrize("value, lines", [
    ("lists.day.rows[].total", {2, 3, 6, 7, 8, 9}),       # not line 4: "best" is another row of the loop
    ("lists.best", {2, 4, 6, 7, 8, 9}),
    ("user.name", {9}),
    ("from_the_spread", {2, 9}),
])
def test_origin_keeps_only_the_lines_behind_a_value(value, lines):
    assert {a for a, _ in panel.origin(VIEW, 1, 9, value)} == lines


def test_origin_is_none_for_a_name_the_view_does_not_pass():
    assert panel.origin("def view(request):\n    return render(request, 'p.html', {'a': 1})\n", 1, 2, "messages") is None


def test_function_code_gives_one_definition_and_nothing_else(tmp_path, monkeypatch):
    monkeypatch.setattr(panel, "ROOT", tmp_path)
    panel.project_path.cache_clear()
    (tmp_path / "app.py").write_text(
        'PASSWORD = "secret"\n\nclass A:\n    @cached\n    def go(self):\n        return 1\n\nx = 2\n', encoding="utf-8")
    assert panel.function_code("app.py", "A.go", 4) == {"line": 4, "code": "@cached\ndef go(self):\n    return 1"}
    assert "error" in panel.function_code("app.py", "PASSWORD", 1)
    assert "changed since" in panel.function_code("app.py", "other", 4)["error"]
    (tmp_path / "inside").mkdir()
    monkeypatch.setattr(panel, "ROOT", tmp_path / "inside")
    panel.project_path.cache_clear()
    for path in ("../app.py", str(tmp_path / "app.py")):
        assert "not a Python file of this project" in panel.function_code(path, "A.go", 4)["error"]
    panel.project_path.cache_clear()


def test_project_choice_and_settings(tmp_path, monkeypatch):
    monkeypatch.delenv("DJANGO_SETTINGS_MODULE", raising=False)
    with pytest.raises(live.LiveError, match="Django projects only"):
        live.find_manage(tmp_path, None)
    for name in ("shop", "blog"):
        (tmp_path / name).mkdir()
        (tmp_path / name / "manage.py").write_text(f'os.environ.setdefault("DJANGO_SETTINGS_MODULE", "{name}.settings")')
    with pytest.raises(live.LiveError, match='codemap live "blog"'):
        live.find_manage(tmp_path, None)
    argv, env, cwd = live.command(tmp_path, "shop", 9000, "py")
    assert argv == ["py", str(tmp_path / "shop" / "manage.py"), "runserver", "127.0.0.1:9000"]
    assert (env["CODEMAP_LIVE_SETTINGS"], env["DJANGO_SETTINGS_MODULE"], cwd) == ("shop.settings", "codemap_live_settings", tmp_path / "shop")


PROJECT = {
    "manage.py": 'os.environ.setdefault("DJANGO_SETTINGS_MODULE", "settings")',
    "settings.py": """
        import os
        DEBUG = os.environ.get("SITE_DEBUG", "1") == "1"
        SECRET_KEY = "test"
        ALLOWED_HOSTS = ["*"]
        ROOT_URLCONF = "urls"
        MIDDLEWARE = ["views.middleware"]
        DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
        TEMPLATES = [{"BACKEND": "django.template.backends.django.DjangoTemplates", "DIRS": [os.path.join(os.path.dirname(__file__), "templates")]}]
    """,
    "urls.py": """
        from django.urls import path
        from django.views.generic import TemplateView
        import views
        urlpatterns = [path("", views.page), path("delete/<int:pk>/", views.delete),
                       path("generic/", TemplateView.as_view(template_name="page.html"))]
    """,
    "views.py": """
        from django.db import connection
        from django.shortcuts import render

        def middleware(get_response):
            def inner(request):
                return get_response(request)
            return inner

        def number():
            with connection.cursor() as c:
                c.execute("SELECT %s", ["private value"])
                return c.fetchone()[0]

        def other():
            return 1

        def page(request):
            shown = number()
            rest = other()
            return render(request, "page.html", {"shown": shown, "rest": rest})

        def delete(request, pk):
            raise AssertionError("must only be looked up, never called")
    """,
    "templates/page.html": "<html><body><b>{{ shown }}</b><i>{{ rest }}</i></body></html>",
    "check.py": """
        import json, re
        import django
        django.setup()
        from django.test import Client
        out = {}
        page = Client(HTTP_HOST="localhost").get("/")
        html = page.content.decode()
        out["length_ok"] = page.get("Content-Length") in (None, str(len(page.content)))
        request = re.search(r'data-request="(\\w+)"', html)[1]
        mark = re.search(r'<b data-cm="([^"]+)"', html)[1]
        ask = lambda **q: Client(HTTP_HOST="localhost").get("/__codemap__/explain", q).json()
        out["answer"] = ask(request=request, at=mark, path="/delete/3/", method="post")
        generic = Client(HTTP_HOST="localhost").get("/generic/").content.decode()
        out["generic"] = ask(request=re.search(r'data-request="(\\w+)"', generic)[1], at=mark)
        out["outside"] = Client(HTTP_HOST="tunnel.example").get("/").content.decode()
        out["outside_ask"] = Client(HTTP_HOST="tunnel.example").get("/__codemap__/explain", {"at": mark}).status_code
        made = out["answer"]["ran"][0]
        out["code"] = Client(HTTP_HOST="localhost").get("/__codemap__/code", {k: made[k] for k in ("path", "name", "line")}).json()
        out["outside_code"] = Client(HTTP_HOST="tunnel.example").get("/__codemap__/code", {"path": "views.py"}).status_code
        with open("templates/page.html", "a") as f:
            f.write("<!-- edited -->")
        out["edited"] = ask(request=request, at=mark)
        print(json.dumps(out))
    """,
}


@pytest.fixture
def project(tmp_path):
    pytest.importorskip("django")
    for name, text in PROJECT.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(textwrap.dedent(text), encoding="utf-8")
    (tmp_path / ".codemap").mkdir()
    (tmp_path / ".codemap/explanations.json").write_text('{"symbols": {"views.py::number": {"what": "Reads the number."}}}')

    def run(**extra):
        _, env, cwd = live.command(tmp_path, None, 8000, sys.executable)
        return subprocess.run([sys.executable, "check.py"], env={**env, **extra}, cwd=cwd, capture_output=True, text=True)
    return run


def test_panel_inside_a_django_project(project):
    done = project()
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    answer = out["answer"]
    assert out["length_ok"]
    assert answer["view"]["name"] == "page"
    assert [(c["name"], c["what"]) for c in answer["ran"]] == [("number", "Reads the number.")]
    assert [(q["by"], q["sql"]) for q in answer["sql"]] == [("number", "SELECT %s")]
    assert "private value" not in json.dumps(answer)
    assert answer["action"]["view"]["name"] == "delete"
    assert out["generic"]["view"]["name"] == "TemplateView" and "maker" not in out["generic"]   # not the middleware
    assert "__codemap__" not in out["outside"] and out["outside_ask"] == 404
    assert out["code"]["code"].startswith("def number():") and "def other" not in out["code"]["code"]
    assert out["outside_code"] == 404
    assert "changed since" in out["edited"]["error"]


def test_panel_refuses_to_run_with_debug_off(project):
    done = project(SITE_DEBUG="0")
    assert done.returncode != 0 and "only runs with DEBUG" in done.stderr
