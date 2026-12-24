import { $, action, api as call, busy, el, say, showUser } from "/static/common.js";

const api = (path, ...rest) => call("/prompt-diff" + path, ...rest);
const POLL_MS = 1500, PAGE = 50, SHOWN = 20000;
const TITLES = { regressed: "Regressed", less_reliable: "Less reliable", undecided: "Undecided", fixed: "Fixed", more_reliable: "More reliable", same_fail: "Still failing", same_pass: "Still passing" };
const form = $("new-form"), fields = form.elements;
let current = null, timer = 0, oldest = null, prefill = null;
const fail = (e) => say(e.message, true);

// New comparison
function showKind() {
  const kind = fields.kind.value;
  $("recorded").hidden = kind !== "recorded"; $("repeat").hidden = kind !== "generated";
  for (const name of ["old_prompt", "new_prompt"]) fields[name].required = kind !== "recorded";
  fields.cases.required = kind !== "text";
}
form.addEventListener("change", showKind);
function parseCases(text) {
  if (!text.trim()) return { cases: [], default_assertions: [] };
  let data;
  try { data = JSON.parse(text); } catch (e) { throw new Error(`The cases are not valid JSON. ${e.message}`); }
  const { cases = [], default_assertions = [], ...rest } = Array.isArray(data) ? { cases: data } : data ?? {};
  if (Object.keys(rest).length) throw new Error(`The cases have an unknown field “${Object.keys(rest)[0]}”. Use “cases” and “default_assertions”.`);
  return { cases, default_assertions };
}
function parseOutputs(text, which) {
  return text.split("\n").map((line, i) => [line, i + 1]).filter(([line]) => line.trim()).map(([line, n]) => {
    let row;
    try { row = JSON.parse(line); } catch { throw new Error(`Line ${n} of the ${which} outputs is not valid JSON.`); }
    return row?.error ? { case: row.case, error: String(row.error) } : { case: row?.case, output: row?.output };
  });
}
form.onsubmit = (e) => {
  e.preventDefault();
  busy(e.submitter, "Starting…", async () => {
    const kind = fields.kind.value, body = { name: fields.name.value, kind, ...parseCases(fields.cases.value) };
    for (const name of ["old_prompt", "new_prompt"]) if (fields[name].value.trim()) body[name] = fields[name].value;
    if (kind === "generated") body.repeat = Number(fields.repeat.value);
    if (kind === "recorded") Object.assign(body, { old_outputs: parseOutputs(fields.old_outputs.value, "old"), new_outputs: parseOutputs(fields.new_outputs.value, "new"), judge: fields.judge.checked });
    location.hash = `#one/${(await api("/comparisons", "POST", body)).id}`;
  });
};
function fill(data) {
  form.reset();
  fields.name.value = data.name; fields.kind.value = data.kind;
  fields.old_prompt.value = data.old_prompt ?? ""; fields.new_prompt.value = data.new_prompt ?? "";
  const { cases, default_assertions } = data;
  fields.cases.value = cases.length ? JSON.stringify({ default_assertions, cases }, null, 2) : "";
  for (const name of ["old_outputs", "new_outputs"]) fields[name].value = (data[name] ?? []).map((row) => JSON.stringify(row)).join("\n");
  showKind();
}
$("example").onclick = (e) => busy(e.target, "Loading…", async () => { fill(await api("/example")); return "These prompts, tickets and outputs are made up."; });

// List
const verdict = (c) => c.status === "working" ? "Working" : c.status === "failed" ? "Not finished" : c.kind === "text" ? "Texts compared" : `${c.regressed} regressed, ${c.fixed} fixed, ${c.undecided} undecided of ${c.cases}`;
async function loadList(older = false) {
  const list = await api(`/comparisons?limit=${PAGE}` + (older && oldest ? `&before=${oldest}` : ""));
  oldest = list.at(-1)?.id ?? oldest;
  $("older").hidden = list.length < PAGE;
  if (!older) $("comparisons").replaceChildren();
  $("comparisons").append(...list.map((c) => el("tr", {}, el("td", {}, el("a", { href: `#one/${c.id}`, textContent: c.name })), el("td", { className: c.regressed ? "regressed" : "", textContent: verdict(c) }), el("td", { textContent: `${new Date(c.created_at).toLocaleString()}, ${c.created_by}` }))));
  if (!older && !list.length) $("comparisons").append(el("tr", {}, el("td", { colSpan: 3 }, "No comparisons yet. ", el("a", { href: "#new", textContent: "Start your first one." }))));
}
$("older").onclick = (e) => busy(e.target, "Loading…", () => loadList(true));

// One comparison
async function openOne(id) { $("one-view").replaceChildren(); const fresh = await api(`/comparisons/${id}`); if (location.hash === `#one/${id}`) show(fresh); }
const progressText = (c) => (c.kind === "generated" ? `Running the prompts: ${c.done} of ${c.samples} outputs are ready.` : "Comparing. This takes a few seconds.");
// Only the progress is redrawn while it runs, so that a button keeps the keyboard focus.
function follow(id) {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    try {
      const fresh = await api(`/comparisons/${id}`);
      if (current?.id !== id) return;
      say("");
      if (fresh.status !== "working") return show(fresh);
      $("progress-text").textContent = progressText(fresh); $("progress-bar").value = fresh.done;
    } catch (e) { if (current?.id !== id) return; fail(e); }
    follow(id);
  }, POLL_MS);
}
function show(c) {
  current = c;
  const parts = [el("h1", { textContent: c.name }), el("small", { textContent: `Added ${new Date(c.created_at).toLocaleString()} by ${c.created_by}` })];
  if (c.redacted) parts.push(el("p", { className: "note", textContent: `${c.redacted} likely key(s) were removed before saving. Assertions that look for them compare the replacement text.` }));
  if (c.status === "working") parts.push(el("p", { id: "progress-text", role: "status", textContent: progressText(c) }), el("progress", { id: "progress-bar", max: c.samples || 1, value: c.done, ariaLabel: "Progress" }));
  if (c.status === "failed") parts.push(el("p", { className: "note", textContent: `This comparison did not finish: ${c.error}` }));
  if (c.result) parts.push(...(c.kind === "text" ? [] : caseList(c)), ...textDiff(c.result.text));
  const again = action("Start from this one", (e) => busy(e.target, "Loading…", async () => { prefill = { name: c.name, kind: c.kind, ...(await api(`/comparisons/${c.id}/inputs`)) }; location.hash = "#new"; }));
  const remove = action("Delete", (e) => { if (confirm(`Delete “${c.name}”?`)) busy(e.target, "Deleting…", async () => { await api(`/comparisons/${c.id}`, "DELETE"); location.hash = "#list"; }); });
  parts.push(el("div", { className: "row" }, again, c.result && el("a", { className: "button", href: `/api/v1/prompt-diff/comparisons/${c.id}/report.md`, textContent: "Download Markdown report" }), remove));
  $("one-view").replaceChildren(...parts);
  clearTimeout(timer);
  if (c.status === "working") follow(c.id);
}
function caseList({ id, result }) {
  const order = Object.keys(TITLES), count = (s) => result.cases.filter((c) => c.status === s).length, p = result.p_value;
  const rows = result.cases.map((c, position) => ({ ...c, position })).sort((a, b) => order.indexOf(a.status) - order.indexOf(b.status));
  return [el("ul", { className: "counts" }, ...order.filter(count).map((s) => el("li", { className: s }, el("strong", { textContent: count(s) }), TITLES[s]))),
    p !== null && el("p", { textContent: `Overall shift: exact McNemar p = ${p.toFixed(3)}. ${p < 0.05 ? "This is unlikely to be chance." : "This could be chance. Add cases to be sure."}` }),
    ...rows.map((c) => caseRow(id, c))].filter(Boolean);
}
const share = (s) => `${s.passed} of ${s.passed + s.failed + s.undecided}`;
function caseRow(id, c) {
  const worse = ["regressed", "less_reliable", "same_fail"].includes(c.status), failures = c.new_failures.length || !worse ? c.new_failures : c.new.failures, notes = c.status === "undecided" ? [...new Set([...c.old.notes, ...c.new.notes])] : [];
  const outputs = el("div"), row = el("details", { className: "case" }, el("summary", {}, el("span", { className: `tag ${c.status}`, textContent: TITLES[c.status] }), el("strong", { textContent: c.id }), ` Passing samples: ${share(c.old)} before, ${share(c.new)} after`,
    ...failures.map((f) => el("p", { className: "regressed", textContent: `Fails: ${f.label}. ${f.detail}` })), ...notes.map((textContent) => el("p", { className: "undecided", textContent }))), outputs);
  row.ontoggle = async () => {
    if (!row.open || outputs.childElementCount) return;
    try { outputs.replaceChildren(...caseDetail(await api(`/comparisons/${id}/cases/${c.position}`))); } catch (e) { fail(e); }
  };
  return row;
}
function caseDetail(detail) {
  const side = (which, title) => el("div", {}, el("h3", { textContent: title }), ...detail.outputs.filter((o) => o.side === which).flatMap((o) => [el("pre", { textContent: o.output ?? `No output: ${o.error}` }), o.output?.length >= SHOWN && el("small", { textContent: "Only the start is shown." })]), !detail.outputs.some((o) => o.side === which) && el("p", { textContent: "No output recorded." }));
  return [...Object.entries(detail.vars).map(([k, v]) => el("p", { textContent: `${k}: ${v}` })), el("div", { className: "pair" }, side("old", "Old prompt"), side("new", "New prompt"))];
}
function textDiff(text) {
  if (!text) return [];
  const missing = Object.entries(text.missing_variables), kind = (l) => (l.startsWith("@@") || l.startsWith("---") || l.startsWith("+++") ? "at" : l.startsWith("+") ? "plus" : l.startsWith("-") ? "minus" : "");
  return [el("section", { className: "block" }, el("h2", { textContent: "Prompt text" }),
    text.removed_rules.length > 0 && el("div", { className: "note" }, "Rules changed or removed. Check that this was intended:", el("ul", {}, ...text.removed_rules.map((textContent) => el("li", { textContent })))),
    missing.length > 0 && el("div", { className: "note" }, "Cases without a value for a variable:", el("ul", {}, ...missing.map(([id, names]) => el("li", { textContent: `${id}: ${names.join(", ")}` })))),
    text.diff.length ? el("pre", { className: "lines" }, ...text.diff.map((line) => el("span", { className: kind(line), textContent: line }))) : el("p", { textContent: "The prompts are identical." }))];
}

const VIEWS = { new: () => { if (prefill) fill(prefill); prefill = null; showKind(); }, list: () => loadList(), one: openOne };
async function route() {
  const [name, id] = location.hash.slice(1).split("/"), view = VIEWS[name] && (name !== "one" || id) ? name : "new";
  clearTimeout(timer); current = null;
  for (const v of Object.keys(VIEWS)) $(`${v}-view`).hidden = v !== view;
  document.querySelectorAll("nav a").forEach((a) => (a.hash === `#${view === "one" ? "list" : view}` ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  say("Loading…");
  try { await VIEWS[view](id); say(""); } catch (e) { fail(e); }
}
addEventListener("hashchange", route);
showUser().then(route, fail);
