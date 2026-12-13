// KSA Support Workspace UI. All text from the server is set with textContent / text nodes only,
// because case text is untrusted customer input. The server checks every permission; the UI only hides links.
"use strict";

const root = document.getElementById("app");
let me = null;

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") node.className = v;
    else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
    else node.setAttribute(k, v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    node.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return node;
}

async function api(path, options = {}) {
  const res = await fetch(path, {
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-Requested-With": "workspace" },
    ...options,
  });
  const body = await res.json().catch(() => ({}));
  if (res.status === 401) { me = null; renderSignIn(); throw new Error("signed out"); }
  return { ok: res.ok, status: res.status, body };
}

const LABEL = {
  new: "New", in_progress: "In progress", waiting_on_customer: "Waiting on customer", resolved: "Resolved",
  closed: "Closed", cancelled: "Cancelled", delivery_issue: "Delivery issue", refund_return: "Refund / Return",
  breached: "Breached", at_risk: "At risk", on_track: "On track", paused: "Paused", met: "Met",
  agent: "Agent", team_lead: "Team lead", manager: "Manager", admin: "Admin",
  email: "Email", chat: "Chat", web_form: "Web form",
};
const label = (k) => LABEL[k] || k || "—";
const when = (iso) => iso ? new Date(iso).toLocaleString("en-MY", { timeZone: "Asia/Kuala_Lumpur", dateStyle: "medium", timeStyle: "short" }) : "—";
const slaBadge = (state) => el("span", { class: `badge b-${state}` }, label(state));
const prBadge = (p) => el("span", { class: `badge p-${p}` }, p);

// ---------- sign-in ----------
async function renderSignIn() {
  root.replaceChildren(el("div", { class: "signin" }, el("p", {}, "Loading users…")));
  const res = await fetch("/auth/users");
  const users = res.ok ? await res.json() : [];
  root.replaceChildren(el("div", { class: "signin" },
    el("h1", {}, "KSA Support Workspace"),
    el("p", {}, "Development sign-in with fictional users. In production, users sign in with Microsoft Entra ID."),
    users.map((u) => el("button", {
      class: "user-btn", "data-user": u.id,
      onclick: async () => {
        await fetch("/auth/dev-signin", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-Requested-With": "workspace" },
          body: JSON.stringify({ user_id: u.id }) });
        location.hash = "";
        start();
      },
    }, el("span", {}, u.name), el("span", { class: "role" }, label(u.role)))),
  ));
}

// ---------- shell ----------
function shell(active, content) {
  const pages = { cases: ["#/cases", "Cases"], sync: ["#/sync", "Sync status"], audit: ["#/audit", "Audit log"] };
  root.replaceChildren(el("div", { class: "shell" },
    el("nav", { class: "side" },
      el("div", { class: "brand" }, "KSA Support", el("small", {}, "orders-support queue · fictional")),
      el("div", { class: "nav" }, me.pages.map((p) =>
        el("a", { href: pages[p][0], class: p === active ? "active" : null }, pages[p][1]))),
      el("div", { class: "me" }, el("strong", {}, me.name), label(me.role),
        el("br"), el("button", { onclick: signOut }, "Sign out")),
    ),
    el("main", { class: "main" }, content),
  ));
}

async function signOut() {
  await fetch("/auth/signout", { method: "POST", credentials: "same-origin" });
  me = null;
  location.hash = "";
  renderSignIn();
}

function banner(sync) {
  const state = sync.last_error ? "error" : sync.state;
  const text = {
    fresh: `Data is fresh. Last sync from Dynamics 365 ${when(sync.last_success_at)}.`,
    stale: `Data may be out of date: last good sync ${when(sync.last_success_at)} (${Math.round(sync.minutes_since_success)} min ago).`,
    never: "No successful sync yet. Cases may be missing.",
    error: `Last sync failed: ${sync.last_error}. Showing data from ${when(sync.last_success_at)}.`,
  }[state];
  return el("div", { class: `banner ${state}`, role: "status" }, el("strong", {}, label(state) === state ? state.toUpperCase() : label(state)), text);
}

// ---------- cases ----------
const filters = { q: "", status: "", priority: "", category: "", sla: "", owner: "" };

function select(name, options) {
  return el("select", { "aria-label": name, onchange: (e) => { filters[name] = e.target.value; loadCases(); } },
    options.map(([v, t]) => { const o = el("option", { value: v }, t); if (filters[name] === v) o.selected = true; return o; }));
}

let caseTimer = null;
async function renderCases() {
  const search = el("input", { type: "search", placeholder: "Search case, title, text, customer…", value: filters.q,
    oninput: (e) => { filters.q = e.target.value; clearTimeout(caseTimer); caseTimer = setTimeout(loadCases, 250); } });
  shell("cases", [
    el("div", { id: "banner" }),
    el("h2", {}, "Cases"),
    el("div", { class: "filters" }, search,
      select("status", [["", "All statuses"], ...["new", "in_progress", "waiting_on_customer", "resolved", "closed", "cancelled"].map((s) => [s, label(s)])]),
      select("priority", [["", "All priorities"], ["P1", "P1"], ["P2", "P2"], ["P3", "P3"], ["P4", "P4"]]),
      select("category", [["", "All categories"], ["delivery_issue", "Delivery issue"], ["refund_return", "Refund / Return"]]),
      select("sla", [["", "Any SLA"], ...["breached", "at_risk", "on_track", "paused", "met"].map((s) => [s, label(s)])]),
      select("owner", [["", "Any owner"], ["me", "Mine"], ["unassigned", "Unassigned"]]),
    ),
    el("div", { id: "case-count", class: "count" }),
    el("div", { id: "case-table" }),
  ]);
  await loadCases();
}

async function loadCases() {
  const params = new URLSearchParams(Object.entries(filters).filter(([, v]) => v));
  const { ok, body } = await api(`/api/cases?${params}`);
  const table = document.getElementById("case-table");
  if (!table) return;
  if (!ok) { table.replaceChildren(el("p", { class: "err" }, body.error || "Could not load cases")); return; }
  document.getElementById("banner").replaceChildren(banner(body.sync));
  document.getElementById("case-count").textContent =
    `${body.count} case(s). SLA shown at ${when(me.sla_shown_at)} (demo time of the fictional data).`;
  table.replaceChildren(el("table", {},
    el("thead", {}, el("tr", {}, ["Case", "Title", "Customer", "Status", "Priority", "SLA", "Owner", "Age"].map((h, i) =>
      el("th", { class: [2, 6].includes(i) ? "hide-sm" : null }, h)))),
    el("tbody", {}, body.cases.map((c) => el("tr", { class: "click", "data-case": c.case_id, onclick: () => { location.hash = `#/case/${c.case_id}`; } },
      el("td", {}, c.case_id),
      el("td", {}, c.title, el("div", { class: "muted" }, label(c.category))),
      el("td", { class: "hide-sm" }, c.customer_name),
      el("td", {}, label(c.status)),
      el("td", {}, prBadge(c.priority)),
      el("td", {}, slaBadge(c.sla.resolution), c.sla.resolution_due ? el("div", { class: "muted" }, `due ${when(c.sla.resolution_due)}`) : null),
      el("td", { class: "hide-sm" }, c.owner || "Unassigned"),
      el("td", {}, `${c.age_hours} h`),
    ))),
  ));
}

async function renderCase(id) {
  shell("cases", el("p", { class: "loading" }, "Loading case…"));
  const { ok, body: c } = await api(`/api/cases/${encodeURIComponent(id)}`);
  const back = el("button", { class: "back", onclick: () => { location.hash = "#/cases"; } }, "← Back to cases");
  if (!ok) { shell("cases", [back, el("p", { class: "err" }, c.error || "Case not available")]); return; }
  shell("cases", [
    banner(c.sync),
    back,
    el("h2", {}, `${c.case_id} · ${c.title}`),
    el("div", { class: "detail" },
      el("div", {},
        el("div", { class: "card" }, el("h3", {}, "Customer"), el("dl", {},
          el("dt", {}, "Name"), el("dd", {}, c.customer_name),
          el("dt", {}, "Email"), el("dd", {}, c.customer_email || "—"),
          el("dt", {}, "Order"), el("dd", {}, `${c.order_id} · RM ${c.order_value_myr}`),
          el("dt", {}, "Channel"), el("dd", {}, label(c.channel)))),
        el("div", { class: "card" }, el("h3", {}, "Record"), el("dl", {},
          el("dt", {}, "Status"), el("dd", {}, label(c.status)),
          el("dt", {}, "Category"), el("dd", {}, label(c.category)),
          el("dt", {}, "Owner"), el("dd", {}, c.owner || "Unassigned"),
          el("dt", {}, "Created"), el("dd", {}, when(c.created_on)),
          el("dt", {}, "Changed in Dynamics"), el("dd", {}, when(c.source_modified_on)),
          el("dt", {}, "Synced here"), el("dd", {}, when(c.synced_at)))),
      ),
      el("div", { class: "card" }, el("h3", {}, "Conversation"),
        c.messages.map((m) => el("div", { class: `msg ${m.author}` },
          el("div", { class: "who" }, `${m.author === "agent" ? "Agent" : "Customer"} · ${when(m.at)}`), m.text)),
        el("h3", {}, "Status history"),
        el("ul", {}, c.status_history.map((h) => el("li", {}, `${when(h.at)}: ${label(h.status)}`))),
      ),
      el("div", {},
        el("div", { class: "card" }, el("h3", {}, "SLA"), el("dl", {},
          el("dt", {}, "Priority"), el("dd", {}, prBadge(c.priority), ` (${c.urgency})`),
          el("dt", {}, "First reply"), el("dd", {}, slaBadge(c.sla.first_response), el("div", { class: "muted" }, `due ${when(c.sla.first_response_due)}`)),
          el("dt", {}, "Resolution"), el("dd", {}, slaBadge(c.sla.resolution),
            el("div", { class: "muted" }, c.sla.resolution_due ? `due ${when(c.sla.resolution_due)}` : "clock paused or stopped")),
          el("dt", {}, "Clock used"), el("dd", {}, `${c.sla.resolution_hours} h`))),
        el("div", { class: "card ai" }, el("h3", {}, "AI assistant"),
          el("p", {}, "Classification, sentiment, knowledge and draft replies arrive in phases 4–6. Every draft will need your approval before sending.")),
      ),
    ),
  ]);
}

// ---------- sync ----------
async function renderSync() {
  shell("sync", el("p", { class: "loading" }, "Loading…"));
  const { ok, body } = await api("/api/sync/runs");
  if (!ok) { shell("sync", el("p", { class: "err" }, body.error)); return; }
  const result = el("div", { class: "result", id: "sync-result" });
  const btn = el("button", { class: "btn", id: "sync-now", onclick: async () => {
    btn.disabled = true; result.textContent = "Syncing…";
    const r = await api("/api/sync", { method: "POST" });
    result.className = r.ok ? "result" : "result err";
    result.textContent = r.ok
      ? `Done: read ${r.body.read}, new ${r.body.inserted}, updated ${r.body.updated}, unchanged ${r.body.unchanged}${r.body.changed.length ? ` (${r.body.changed.join(", ")})` : ""}.`
      : `Sync failed: ${r.body.error}. Nothing was changed; the watermark stays.`;
    btn.disabled = false;
    setTimeout(renderSync, 1500);
  } }, "Sync now");
  shell("sync", [
    banner(body.status),
    el("h2", {}, "Sync status"),
    el("div", { class: "card" }, el("dl", {},
      el("dt", {}, "Watermark (last modifiedon)"), el("dd", {}, body.status.watermark || "—"),
      el("dt", {}, "Last good sync"), el("dd", {}, when(body.status.last_success_at)),
      el("dt", {}, "Last run"), el("dd", {}, when(body.status.last_run_at))),
      el("div", { class: "result" }, btn), result),
    el("h2", {}, "Recent runs"),
    el("table", {}, el("thead", {}, el("tr", {}, ["Started", "Result", "Read", "New", "Updated", "Unchanged", "By", "Error"].map((h) => el("th", {}, h)))),
      el("tbody", {}, body.runs.map((r) => el("tr", {},
        el("td", {}, when(r.started_at)), el("td", {}, r.ok ? "OK" : "Failed"), el("td", {}, r.read), el("td", {}, r.inserted),
        el("td", {}, r.updated), el("td", {}, r.unchanged), el("td", {}, r.actor), el("td", { class: "err" }, r.error || ""))))),
  ]);
}

// ---------- audit ----------
async function renderAudit() {
  const { ok, body } = await api("/api/audit");
  if (!ok) { shell("audit", el("p", { class: "err" }, body.error)); return; }
  shell("audit", [
    el("h2", {}, "Audit log"),
    el("p", { class: "muted" }, "Append-only: the database refuses updates and deletes. Newest first."),
    el("table", {}, el("thead", {}, el("tr", {}, ["When", "User", "Role", "Action", "Target", "Allowed"].map((h) => el("th", {}, h)))),
      el("tbody", {}, body.rows.map((r) => el("tr", {},
        el("td", {}, when(r.at)), el("td", {}, r.user), el("td", {}, label(r.role)), el("td", {}, r.action),
        el("td", {}, r.target || ""), el("td", { class: r.allowed ? null : "err" }, r.allowed ? "yes" : "DENIED"))))),
  ]);
}

// ---------- router ----------
async function route() {
  if (!me) return;
  const hash = location.hash || `#/${me.pages[0]}`;
  const caseMatch = hash.match(/^#\/case\/([\w-]+)$/);
  if (caseMatch) return renderCase(caseMatch[1]);
  if (hash === "#/sync") return renderSync();
  if (hash === "#/audit") return renderAudit();
  if (hash === "#/cases") return renderCases();
  location.hash = `#/${me.pages[0]}`;
}

async function start() {
  const res = await fetch("/api/me", { credentials: "same-origin" });
  if (res.status !== 200) { renderSignIn(); return; }
  me = await res.json();
  route();
}

window.addEventListener("hashchange", route);
start();
