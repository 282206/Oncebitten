"use strict";
const $ = s => document.querySelector(s);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;

let session = null, S = null, lesson = null, plan = null, planSeq = 0, polling = false;
const selected = new Set(), flags = new Map();
let seen = null;

const store = {
  get() { try { return localStorage.getItem("oncebitten"); } catch { return null; } },
  set(v) { try { localStorage.setItem("oncebitten", v); } catch { /* private mode */ } },
};

async function api(path, body, method) {
  const r = await fetch("/api" + path, {
    method: method || (body === undefined ? "GET" : "POST"),
    headers: {"Content-Type": "application/json", "X-Session": session || ""},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : "That didn't work. Try again.");
  return data;
}

let toastTimer;
function toast(msg, bad) {
  const t = $("#toast");
  t.textContent = msg; t.className = "on" + (bad ? " bad" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.className = "", 5000);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };

async function refresh() {
  S = await api("/state");
  const live = new Set(S.steps.filter(undoable).map(s => s.id));
  for (const id of selected) if (!live.has(id)) selected.delete(id);
  render();
}
async function poll() {
  if (polling) return;
  polling = true;
  try { do { await new Promise(r => setTimeout(r, 300)); await refresh(); } while (S.running); }
  catch (e) { toast("Lost contact with the server. Reload the page to carry on.", true); }
  finally { polling = false; }
}

const undoable = s => s.actor === "agent" && (s.status === "committed" || s.status === "held");

/* ---------- journal ---------- */
const STATUS = {committed: "Done", held: "Needs you", undone: "Undone", withdrawn: "Withdrawn", rejected: "Turned down",
  aborted: "Didn't run", in_doubt: "Check by hand", intent: "Running"};

function stepRow(s) {
  const pulled = plan?.pulled_in.includes(s.id);
  const cls = [s.status, selected.has(s.id) ? "sel" : "", pulled ? "pull" : ""].join(" ");
  const box = undoable(s) ? `<input type="checkbox" data-pick="${s.id}" ${selected.has(s.id) || pulled ? "checked" : ""} ${pulled || S.running ? "disabled" : ""} aria-label="Select step ${s.id}: ${esc(s.title)}">` : "<span></span>";
  const why = s.status === "held" ? s.hold_reason : s.error || s.why;
  const ask = s.status === "held" && !S.running ? `<span class="ask"><button data-decide="${s.id}" data-ok="1">Approve</button><button data-decide="${s.id}">Turn down</button></span>` : "";
  return `<div class="step ${cls}" data-step="${s.id}">${box}<span class="n">${s.id}</span>
    <span class="t"><span>${esc(s.title)}</span>${why ? `<span class="w">${esc(why)}</span>` : ""}
    ${flags.has(s.id) && undoable(s) ? `<span class="flag">${esc(flags.get(s.id))}</span>` : ""}${ask}</span>
    <span class="st">${pulled ? "Goes too" : STATUS[s.status] || s.status}</span></div>`;
}

function runBlock(run) {
  const all = S.steps.filter(s => s.run === run.id), steps = all.filter(s => s.status !== "read");
  const looks = all.length - steps.length, open = steps.some(undoable), busy = S.running;
  const state = run.status === "running" ? "Working…" : run.summary;
  return `<article class="run" data-run="${run.id}"><div class="runhead"><h3>${esc(run.goal)}</h3>
    <p>${run.mode === "live" ? "Live agent" : "Scripted run"}. ${looks ? `Looked things up ${plural(looks, "time")}. ` : ""}${esc(state)}</p>
    ${open && !busy ? `<div class="acts"><button data-review="${run.id}">Find mistakes</button><button data-all="${run.id}">Select every step</button></div>` : ""}
    </div><div class="steps"><svg class="threads" aria-hidden="true"></svg>${steps.map(stepRow).join("")}</div></article>`;
}

function soloBlock(s) {
  const n = s.id, canRedo = s.tool === "undo" && s.status === "committed" && !S.running &&
    [...s.undoes, ...s.withdraws].every(i => S.steps.find(x => x.id === i)?.undone_by === n);
  return `<div class="solo"><div><b>${esc(s.title)}</b><span>By a person, step ${n}${s.status === "committed" ? "" : ". " + (STATUS[s.status] || "")}</span></div>
    ${canRedo ? `<button data-redo="${n}">Put it back</button>` : ""}</div>`;
}

function renderJournal() {
  const items = [...S.runs.map(r => ({ts: r.ts, html: () => runBlock(r)})),
    ...S.steps.filter(s => !s.run).map(s => ({ts: s.ts, html: () => soloBlock(s)}))].sort((a, b) => b.ts - a.ts);
  $("#entries").innerHTML = items.length ? items.map(i => i.html()).join("") :
    `<p class="empty">Nothing has happened yet. Start with “Clean up inactive customers” and watch the records on the right change.</p>`;
  $("#rules").innerHTML = S.rules.map(r => `<label class="${r.enabled ? "" : "off"}"><input type="checkbox" data-rule="${r.id}" ${r.enabled ? "checked" : ""}>${esc(r.text)}</label>`).join("");
  $("#lesson").innerHTML = lesson ? lessonBlock(lesson) : "";
  drawThreads();
}

function lessonBlock(l) {
  if (!l.rule) return `<div class="lesson"><h3>Undone</h3><p>There's no rule to learn here: every similar step was undone, so there's nothing correct to compare with.</p><button data-dismiss>OK</button></div>`;
  const t = l.rule.test;
  return `<div class="lesson"><h3>Here's a rule that would have prevented this</h3><p class="rule">${esc(l.rule.text)}</p>
    <p>Tested on what the agent has already done here, it would have stopped ${t.caught} of the ${plural(t.mistakes, "step")} you undid, and ${t.false_alarms} of the ${t.kept} similar steps you kept.</p>
    <button data-learn="${l.id}">Add this rule</button><button class="ghost" data-dismiss>Not now</button></div>`;
}

function drawThreads() {
  document.querySelectorAll(".run").forEach(run => {
    const svg = run.querySelector(".threads"), top = svg.getBoundingClientRect().top;
    if (!plan) { svg.innerHTML = ""; return; }
    const inPlan = new Set([...plan.targets, ...plan.pulled_in]);
    const y = id => { const r = run.querySelector(`[data-step="${id}"]`)?.getBoundingClientRect(); return r ? r.top - top + 19 : null; };
    let d = "";
    for (const s of S.steps) if (inPlan.has(s.id)) {
      const near = s.parents.filter(p => inPlan.has(p)).pop(), a = near && y(near), b = y(s.id);
      if (a != null && a && b != null) d += `<path d="M32 ${a}H20Q12 ${a} 12 ${a + 8}V${b - 8}Q12 ${b} 20 ${b}H32"/>`;
    }
    svg.innerHTML = d;
  });
}

/* ---------- shop records ---------- */
const VIEW = {
  customers: ["Customers", {name: "Name", city: "City", last_login: "Last login"}],
  orders: ["Orders", {id: "Order", customer_id: "Customer", item: "Item", amount: "₹", status: "Status", placed_on: "Placed", channel: "Via"}],
  refunds: ["Refunds", {id: "Refund", order_id: "Order", amount: "₹", status: "Status"}],
  products: ["Products", {name: "Tea", category: "Type", price: "₹", stock: "Stock"}],
  outbox: ["Emails sent", {recipient: "To", subject: "Subject"}],
};
const EDIT = {customers: ["city"], products: ["price", "stock"]}, NUM = ["amount", "price", "stock"];

function renderShop() {
  const first = {}, names = {};
  for (const s of S.steps) if (s.actor === "agent" && s.status === "committed")
    for (const c of s.changes) (first[c.table] ??= {})[c.pk] ??= {before: c.before};
  const next = {}, order = S.steps.some(s => s.tool === "update_price" || s.args?.category) && !S.steps.some(s => s.tool === "delete_customer")
    ? ["products", "customers", "orders", "refunds", "outbox"] : Object.keys(VIEW);
  for (const c of S.world.customers) names[c.id] = c.name;
  for (const s of S.steps) for (const c of s.changes || []) if (c.table === "customers" && c.before) names[c.pk] ??= c.before.name;
  $("#tables").innerHTML = order.map(t => {
    const [title, cols] = VIEW[t], now = S.world[t], ids = new Set(now.map(r => r.id));
    const gone = Object.entries(first[t] || {}).filter(([k, v]) => v.before && !ids.has(k)).map(([, v]) => ({...v.before, _gone: true}));
    const list = [...now, ...gone].sort((a, b) => a.id < b.id ? -1 : 1);
    if (!list.length) return "";
    const body = list.map(r => {
      const was = first[t]?.[r.id];
      const cells = Object.keys(cols).map(k => {
        const show = v => k === "customer_id" ? names[v] || v : NUM.includes(k) ? Number(v).toLocaleString("en-IN") : v;
        let h = esc(show(r[k]));
        if (EDIT[t]?.includes(k) && !r._gone) h = `<button class="ed" data-edit="${t}|${r.id}|${k}" ${S.running ? "disabled" : ""} aria-label="Change ${k} for ${esc(r.name)}, now ${h}">${h}</button>`;
        if (!r._gone && was?.before && was.before[k] !== r[k]) h = `<del>${esc(show(was.before[k]))}</del>` + h;
        return `<td class="${NUM.includes(k) ? "num" : ""}">${h}</td>`;
      }).join("");
      const key = t + r.id, sig = JSON.stringify(r);
      next[key] = sig;
      return `<tr class="${r._gone ? "gone" : was && !was.before ? "new" : ""} ${seen && seen[key] !== sig ? "fresh" : ""}">${cells}</tr>`;
    }).join("");
    return `<div class="tw" tabindex="0" role="group" aria-label="${title}"><table><caption>${title}</caption><thead><tr>${Object.entries(cols).map(([k, v]) => `<th class="${NUM.includes(k) ? "num" : ""}">${v}</th>`).join("")}</tr></thead><tbody>${body}</tbody></table></div>`;
  }).join("");
  seen = next;
}

/* ---------- undo bar ---------- */
function renderBar() {
  const bar = $("#bar");
  bar.hidden = !plan || !selected.size;
  document.body.style.paddingBottom = "140px";
  if (bar.hidden) return;
  const n = plan.undo.length + plan.withdraw.length, bits = [];
  if (plan.pulled_in.length) bits.push(`${plural(plan.pulled_in.length, "more step")} will go too, because ${plan.pulled_in.length === 1 ? "it depends" : "they depend"} on your selection.`);
  if (plan.withdraw.length) bits.push(`${plural(plan.withdraw.length, "waiting request")} will be withdrawn.`);
  const warn = plan.conflicts.map(c => `Step ${c.id} will stay: ${c.why}.`).concat(plan.permanent.map(i => `Step ${i} can't be taken back. You may want to follow up yourself.`));
  bar.innerHTML = `<div><p>${bits.join(" ") || "Nothing else depends on this."}</p>${warn.map(w => `<p class="warn">${esc(w)}</p>`).join("")}</div>
    <div><button class="plain" id="clear">Clear selection</button><button class="go" id="undo" ${n ? "" : "disabled"}>Undo ${plural(n, "step")}</button></div>`;
  document.body.style.paddingBottom = bar.offsetHeight + 40 + "px";
}

async function replan() {
  const my = ++planSeq;
  const p = selected.size ? await api("/undo/preview", {steps: [...selected]}) : null;
  if (my !== planSeq) return;
  plan = p; render();
}

function render() {
  const focus = document.activeElement?.dataset?.pick;
  document.querySelectorAll(".job,#live button").forEach(b => b.disabled = S.running);
  $("#reset").disabled = S.running;
  $("#live button").disabled = $("#goal").disabled = S.running || !S.live;
  $("#livenote").textContent = S.live ? "" : "The live agent needs a Groq API key on the server. The scripted runs work without one.";
  renderJournal(); renderShop(); renderBar();
  if (focus) $(`[data-pick="${focus}"]`)?.focus({preventScroll: true});
}

/* ---------- actions ---------- */
async function start(body) {
  selected.clear(); plan = null; planSeq++; lesson = null; flags.clear();
  await api("/run", body); await refresh(); poll();
}

document.addEventListener("click", guard(async e => {
  const b = e.target.closest("button");
  if (!b) return;
  const d = b.dataset;
  if (d.replay) return start({replay: d.replay});
  if (d.review) {
    b.disabled = true; b.textContent = "Checking…";
    let r;
    try { r = await api(`/run/${d.review}/review`, {}); } catch (err) { render(); throw err; }
    flags.clear(); selected.clear();
    r.steps.forEach(s => { flags.set(s.id, s.why); selected.add(s.id); });
    toast(`${r.by === "model" ? "AI reviewer" : "Built-in check"}: ${r.summary}`);
    return replan();
  }
  if (d.all) { S.steps.filter(s => s.run === d.all && undoable(s)).forEach(s => selected.add(s.id)); return replan(); }
  if (d.redo) { await api(`/undo/${d.redo}/redo`, {}); lesson = null; return refresh(); }
  if (d.decide) { await api(`/step/${d.decide}/decide`, {approve: !!d.ok}); await refresh(); return replan(); }
  if (d.learn) { await api(`/undo/${d.learn}/rule`, {}); lesson = null; await refresh(); return toast("Rule added. Run the same task again to see it work."); }
  if ("dismiss" in d) { lesson = null; return render(); }
  if (d.edit) return editCell(b);
  if (b.id === "clear") { selected.clear(); return replan(); }
  if (b.id === "undo") {
    b.disabled = true;
    const r = await api("/undo", {steps: [...selected]});
    selected.clear(); plan = null; planSeq++; flags.clear();
    lesson = r.undo.length ? {id: r.id, rule: r.rule} : null;
    await refresh();
    return $("#journal").scrollIntoView({block: "start"});
  }
  if (b.id === "verify") {
    const r = await api("/verify");
    return toast(r.ok ? `All ${r.events} journal entries are intact.` : `Entry ${r.first_bad} was altered after it was written.`, !r.ok);
  }
  if (b.id === "reset") {
    await api("/reset", {}); selected.clear(); plan = null; planSeq++; lesson = null; flags.clear(); seen = null;
    return refresh();
  }
}));

document.addEventListener("change", guard(async e => {
  const d = e.target.dataset;
  if (d.pick) { const id = +d.pick; e.target.checked ? selected.add(id) : selected.delete(id); return replan(); }
  if (d.rule) { await api(`/rule/${d.rule}`, {enabled: e.target.checked}); return refresh(); }
}));

$("#live").addEventListener("submit", guard(async e => { e.preventDefault(); await start({goal: $("#goal").value}); }));

function editCell(b) {
  const [table, id, column] = b.dataset.edit.split("|"), row = S.world[table].find(r => r.id === id);
  const input = document.createElement("input");
  input.value = row[column]; input.setAttribute("aria-label", b.getAttribute("aria-label"));
  b.replaceWith(input); input.focus(); input.select();
  let over = false;
  const finish = guard(async save => {
    if (over) return;
    over = true;
    try { if (save && input.value.trim() && input.value !== String(row[column])) await api("/edit", {table, id, column, value: input.value.trim()}); }
    finally { await refresh(); if (selected.size) await replan(); }
  });
  input.addEventListener("keydown", e => { if (e.key === "Enter") finish(true); if (e.key === "Escape") finish(false); });
  input.addEventListener("blur", () => finish(true));
}
addEventListener("resize", drawThreads);
document.fonts?.ready.then(() => S && drawThreads());

guard(async () => {
  session = store.get();
  if (!/^[0-9a-f]{32}$/.test(session || "")) { session = (await api("/session", {})).session; store.set(session); }
  await refresh();
  if (S.running) poll();
})();
