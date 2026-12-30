/* The Inspect panel that `codemap live` adds to each page. Lives in a shadow
   root, so its styles and the app's never meet. Text from the server is only
   ever set as textContent. */
(() => {
  const requestId = document.currentScript.dataset.request;
  const host = document.createElement("codemap-panel");
  const root = host.attachShadow({ mode: "open" });
  const ON = "codemap-inspect";
  let inspecting = false, asked = 0;

  const h = (tag, props, ...kids) => {
    const el = Object.assign(document.createElement(tag), props);
    el.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== ""));
    return el;
  };

  root.append(h("style", { textContent: `
    :host { all: initial; }
    * { box-sizing: border-box; font: 13px/1.5 Inter, system-ui, sans-serif; }
    [hidden] { display: none !important; }
    .box { position: fixed; z-index: 2147483646; pointer-events: none; border: 2px solid #8b7cf6; border-radius: 4px; background: #8b7cf61f; }
    .box span { position: absolute; left: -2px; bottom: 100%; padding: 1px 6px; white-space: nowrap; background: #5b46d6; color: #fff; font-size: 11px; border-radius: 4px 4px 0 0; }
    .box.low span { bottom: auto; top: 0; border-radius: 0 0 4px 0; }
    button { cursor: pointer; border: 0; background: none; color: inherit; padding: 0; }
    :focus-visible { outline: 2px solid #b5abfc; outline-offset: 2px; }
    .toggle { position: fixed; right: 16px; bottom: 16px; z-index: 2147483647; padding: 9px 14px; border-radius: 20px; background: #1b1830; color: #eceaf7; border: 1px solid #4a4370; box-shadow: 0 4px 16px #0005; }
    .toggle[aria-pressed=true] { background: #5b46d6; border-color: #b5abfc; }
    aside { position: fixed; top: 0; right: 0; bottom: 0; width: min(420px, 100vw); z-index: 2147483645; overflow: auto; overscroll-behavior: contain; padding: 16px 16px 72px; background: #14121f; color: #dcd9ec; border-left: 1px solid #373152; box-shadow: -8px 0 24px #0004; }
    header { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
    header button { width: 32px; height: 32px; font-size: 18px; }
    h2 { font-size: 15px; font-weight: 600; color: #fff; margin: 0; }
    h3 { font-size: 12px; font-weight: 600; color: #b5abfc; margin: 20px 0 6px; }
    p { margin: 0 0 6px; }
    .soft { color: #a29dbd; }
    .crumbs { display: flex; flex-wrap: wrap; gap: 4px; margin: 8px 0 0; }
    .crumbs button { padding: 2px 7px; border-radius: 4px; background: #252038; }
    .crumbs button[aria-current] { background: #5b46d6; color: #fff; }
    pre, code { font: 12px/1.5 ui-monospace, Consolas, monospace; }
    pre { margin: 4px 0 8px; padding: 8px; max-height: 220px; overflow: auto; background: #1e1a30; border-radius: 6px; white-space: pre-wrap; overflow-wrap: anywhere; }
    ul { list-style: none; margin: 0; padding: 0; }
    ul ul { margin-left: 8px; padding-left: 10px; border-left: 1px solid #373152; }
    li { margin: 0 0 8px; overflow-wrap: anywhere; }
    b { font-weight: 600; color: #fff; }
    .fn { font-weight: 600; color: #fff; text-align: left; text-decoration: underline; text-decoration-color: #8b7cf6; text-underline-offset: 3px; }
    .fn:hover, .fn[aria-expanded=true] { color: #b5abfc; }
    .code { max-height: 60vh; }
    .code div { font: inherit; position: relative; padding-left: 4ch; }
    .code div::before { content: attr(data-n); position: absolute; left: 0; color: #8b86a6; }
    summary { cursor: pointer; }
    .press { margin-top: 16px; padding: 10px 12px; border-radius: 6px; background: #252038; }
    .press h3 { margin-top: 0; }
  ` }));

  const label = h("span");
  const box = h("div", { className: "box", hidden: true }, label);
  const toggle = h("button", { className: "toggle", type: "button", textContent: "Inspect" });
  const panel = h("aside", { hidden: true });
  panel.setAttribute("aria-label", "codemap: how this part works");
  toggle.setAttribute("aria-pressed", "false");
  root.append(box, panel, toggle);
  document.body.append(host);

  // ---------------------------------------------------------------- answers

  const place = (x) => h("span", { className: "soft" }, ` ${x.path ? `${x.path}:${x.line}` : x.module || ""}`);

  async function getJson(url) {
    try {
      const response = await fetch(url);
      if (!response.ok) throw new Error(response.status);
      return await response.json();
    } catch {
      return { error: "codemap could not answer. Check the terminal where `codemap live` is running." };
    }
  }

  // The name of a project function opens its code in place. Django's own stay plain.
  function functionName(f) {
    if (!f.path) return [h("b", { textContent: `${f.name}()` })];
    const code = h("div", { hidden: true });
    const button = h("button", { className: "fn", type: "button", textContent: `${f.name}()`, title: "Show or hide its code" });
    button.setAttribute("aria-expanded", "false");
    button.onclick = async () => {
      code.hidden = !code.hidden;
      button.setAttribute("aria-expanded", String(!code.hidden));
      if (code.hidden) return;
      const got = await getJson(`/__codemap__/code?${new URLSearchParams({ path: f.path, name: f.name, line: f.line })}`);
      code.replaceChildren(got.error ? h("p", { role: "alert", textContent: got.error })
        : h("pre", { className: "code" }, got.code.split("\n").map((text, i) => {
            const row = h("div", { textContent: text || " " });
            row.dataset.n = got.line + i;
            return row;
          })));
    };
    return [button, code];
  }

  const functionItem = (f) => {
    const [name, code] = functionName(f);
    return h("li", {}, name, f.times > 1 ? ` ×${f.times}` : "", place(f), code,
    f.what ? h("p", { textContent: f.what }) : "", f.why ? h("p", { className: "soft", textContent: f.why }) : "",
    f.calls?.length ? h("ul", {}, f.calls.map(functionItem)) : "");
  };
  const section = (title, ...kids) => [h("h3", { textContent: title }), ...kids];
  const folded = (title, ...kids) => h("details", {}, h("summary", { textContent: title }), ...kids);

  function show(el, crumbs, data) {
    const name = `<${el.localName}>`;
    const out = [
      h("header", {}, h("h2", { textContent: name }),
        Object.assign(h("button", { type: "button", textContent: "×", title: "Close", onclick: close }))),
      h("div", { className: "crumbs" }, crumbs.map((c) => {
        const b = h("button", { type: "button", textContent: c.localName, onclick: () => ask(c, crumbs) });
        if (c === el) b.setAttribute("aria-current", "true");
        return b;
      })),
    ];
    if (data.error) out.push(h("p", { role: "alert", textContent: data.error }));
    if (data.action) {
      const { method, path, view } = data.action;
      out.push(h("div", { className: "press" }, section("If you press this", h("p", {}, h("code", { textContent: `${method} ${path}` })),
        view ? h("ul", {}, functionItem(view)) : h("p", { textContent: "No Django view handles this address." }))));
    }
    if (data.note) out.push(h("p", { textContent: data.note }));
    if (data.template) {
      const t = data.template;
      out.push(...section("Written in", h("p", {}, h("code", { textContent: `${t.path}:${t.line}` })),
        folded("Show template code", h("pre", { textContent: t.code + (t.cut ? "\n…" : "") }))));
      out.push(...section("Values it uses", data.values.length
        ? h("ul", {}, data.values.map((v) => h("li", {}, h("code", { textContent: v.from }),
            v.known === false ? h("span", { className: "soft", textContent: " not passed by this function by name" }) : "")))
        : h("p", { className: "soft", textContent: "None. This part is fixed text or layout." }),
        data.more_values ? h("p", { className: "soft", textContent: `and ${data.more_values} more. Click a smaller part to narrow it down.` }) : ""));
    }
    if (data.view) out.push(...section("Page made by", h("p", { className: "soft", textContent: data.request }), h("ul", {}, functionItem(data.view))));
    if (data.maker) out.push(...section("This part made by", h("ul", {}, functionItem(data.maker))));
    if (data.ran?.length) out.push(...section("Code that ran for these values", h("p", { className: "soft", textContent: "×N counts every call on this page load." }), h("ul", {}, data.ran.map(functionItem))));
    if (data.steps) out.push(...section("How the values are prepared",
      folded(`${data.steps.length} related ${data.steps.length === 1 ? "line" : "lines or blocks"} (found by name, may include extra)`,
        h("ul", {}, data.steps.map((s) => h("li", {}, h("span", { className: "soft", textContent: `line ${s.line}` }), h("pre", { textContent: s.code })))))));
    if (data.sql) out.push(...section(`Database: ${data.sql.length} of this page's ${data.n_sql} queries`,
      data.sql.map((q) => folded(`${q.by}(), line ${q.line}, ${q.ms} ms`, h("pre", { textContent: q.sql })))));
    panel.replaceChildren(...out);
    panel.hidden = false;
    panel.scrollTop = 0;
    // on a wide screen move the page aside, so all of it can still be clicked
    if (innerWidth >= 1200) document.documentElement.style.marginRight = "420px";
  }

  function actionOf(el) {
    const press = el.closest("a[href], button, input[type=submit], input[type=image]");
    if (!press) return null;
    let url, method = "GET";
    if (press.localName === "a") url = press.href;
    else if (press.form && press.type !== "button" && press.type !== "reset") {
      // read the attributes: a field called "action" or "method" hides the property
      url = press.getAttribute("formaction") ?? press.form.getAttribute("action") ?? "";
      method = press.getAttribute("formmethod") ?? press.form.getAttribute("method") ?? "GET";
    } else return null;
    const to = new URL(url, location.href);
    return to.origin === location.origin ? { path: to.pathname, method } : null;
  }

  async function ask(el, crumbs) {
    const turn = ++asked;
    const query = new URLSearchParams({ request: requestId });
    for (let at = el, last = null; at; at = at.parentElement?.closest("[data-cm]")) {
      const id = at.dataset.cm.split(":")[0];
      if (id !== last) query.append("at", at.dataset.cm);
      last = id;
    }
    const action = actionOf(el);
    if (action) { query.set("path", action.path); query.set("method", action.method); }
    const data = await getJson(`/__codemap__/explain?${query}`);
    if (turn === asked) show(el, crumbs, data);
  }

  // ----------------------------------------------------------- pointing at it

  const target = (event) => event.composedPath().includes(host) ? null : event.target.closest?.("[data-cm]");

  function outline(el) {
    box.hidden = !el;
    if (!el) return;
    const r = el.getBoundingClientRect();
    Object.assign(box.style, { left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px` });
    box.classList.toggle("low", r.top < 22);
    label.textContent = el.localName + (actionOf(el) ? " · click to see what it runs" : "");
  }

  function setInspecting(on) {
    inspecting = on;
    toggle.setAttribute("aria-pressed", String(on));
    toggle.textContent = on ? "Inspecting. Esc to stop" : "Inspect";
    document.documentElement.style.cursor = on ? "crosshair" : "";
    if (!on) outline(null);
    try { sessionStorage.setItem(ON, on ? "1" : ""); } catch { /* private mode */ }
  }
  function close() {
    panel.hidden = true;
    document.documentElement.style.marginRight = "";
    toggle.focus();
  }

  // While inspecting, nothing the pointer does may reach the app: a click on
  // "Delete" has to explain it, not do it.
  for (const type of ["pointerdown", "mousedown", "pointerup", "mouseup", "touchstart", "touchend", "click", "dblclick", "auxclick", "submit"]) {
    window.addEventListener(type, (event) => {
      if (!inspecting || event.composedPath().includes(host)) return;
      event.stopImmediatePropagation();
      if (type !== "touchstart" && type !== "touchend") event.preventDefault();
      if (type !== "click") return;
      const el = target(event);
      if (!el) return show(event.target, [], { error: "This part does not come from one of this project's own templates." });
      const crumbs = [];
      for (let at = el; at && crumbs.length < 6; at = at.parentElement?.closest("[data-cm]")) crumbs.push(at);
      ask(el, crumbs.reverse());
    }, { capture: true, passive: false });
  }
  window.addEventListener("mousemove", (event) => { if (inspecting) outline(target(event)); }, true);
  window.addEventListener("scroll", () => outline(null), true);
  window.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !(inspecting || !panel.hidden)) return;
    if (inspecting) setInspecting(false); else close();
  }, true);
  toggle.addEventListener("click", () => setInspecting(!inspecting));
  try { if (sessionStorage.getItem(ON)) setInspecting(true); } catch { /* private mode */ }
})();
