// The page only builds a question and shows the reply. All checks and refusals happen on the server.
"use strict";

const MOST_CONDITIONS = 6;
const byId = (id) => document.getElementById(id);
const number = (n) => n.toLocaleString("en-GB");
let catalog;

// Text always goes in as text, never as HTML.
function make(tag, options = {}, ...children) {
  const element = Object.assign(document.createElement(tag), options);
  element.append(...children);
  return element;
}

function choose(label, options, className = "") {
  const select = make("select", { className }, ...options.map(([value, text]) => make("option", { value, textContent: text })));
  select.setAttribute("aria-label", label);
  return select;
}

function numberBox(label, step, limits = {}) {
  const input = make("input", { type: "number", step, placeholder: label, ...limits });
  input.setAttribute("aria-label", label);
  return input;
}

const ITEMS = {
  diagnosis: () => unique(catalog.diagnoses.map((d) => [d.code, `${d.name} (${d.code})`])),
  drug: () => catalog.drugs.map((d) => [d.generic_name, d.generic_name]),
  lab: () => unique(catalog.labs.map((l) => [l.code, `${l.name}${l.unit ? `, ${l.unit}` : ""} (${l.code})`])),
};

function unique(pairs) {
  return [...new Map(pairs.reverse())].sort((a, b) => a[1].localeCompare(b[1]));
}

// The part shared by the starting point and every condition: what kind, which one, and a limit for labs.
function eventFields(row) {
  const type = choose("Kind of record", [["diagnosis", "diagnosis of"], ["drug", "prescription of"], ["lab", "test result for"]]);
  const item = choose("Which one", [], "item");
  const op = choose("Compare", [["", "any value"], [">", "above"], [">=", "at least"], ["<", "below"], ["<=", "at most"]]);
  const value = numberBox("Value", "any");
  const limit = make("span", { className: "line" }, op, value);
  const refresh = () => {
    limit.hidden = type.value !== "lab";
    value.hidden = value.disabled = limit.hidden || !op.value;
    value.required = !value.disabled;
  };
  type.addEventListener("change", () => {
    item.replaceChildren(...ITEMS[type.value]().map(([v, text]) => make("option", { value: v, textContent: text })));
    refresh();
  });
  op.addEventListener("change", refresh);
  type.dispatchEvent(new Event("change"));
  row.append(type, item, limit);
  row.set = (kind, id, sign = "", amount = "") => {
    type.value = kind;
    type.dispatchEvent(new Event("change"));
    item.value = id;
    op.value = sign;
    value.value = amount;
    refresh();
  };
  row.read = () => {
    const event = { type: type.value, [type.value === "drug" ? "name" : "code"]: item.value };
    if (type.value === "lab" && op.value) Object.assign(event, { op: op.value, value: value.valueAsNumber });
    return event;
  };
}

function addCondition(kind = "diagnosis", id = "44054006", sign, amount, timing = "any") {
  const row = make("div", { className: "row" });
  const has = choose("Must they have it?", [["yes", "has a"], ["no", "has no"]]);
  row.append(has);
  eventFields(row);
  const when = choose("When", [["any", "at any time"], ["before", "before the start"], ["same_day", "on the start day"],
    ["on_or_after", "on or after the start"], ["after", "after the start"]]);
  when.className = "when";
  when.value = timing;
  const remove = make("button", { type: "button", className: "plain", textContent: "Remove" });
  remove.addEventListener("click", () => { row.remove(); update(); });
  row.append(when, remove);
  row.set(kind, id, sign, amount);
  row.question = () => {
    const criterion = row.read();
    if (byId("use-index").checked && when.value !== "any") criterion.when = when.value;
    if (has.value === "no") criterion.exclude = true;
    return criterion;
  };
  byId("criteria").append(row);
  update();
}

function buildIndex() {
  const row = byId("index");
  eventFields(row);
  const ages = [numberBox("Min age", 1, { min: 0, max: 90, placeholder: "any" }), numberBox("Max age", 1, { min: 0, max: 89, placeholder: "any" })];
  row.append(make("span", { className: "line" }, "aged", ages[0], "to", ages[1]));
  row.set("drug", "metformin");
  ages[0].value = 18;
  row.question = () => {
    const index = row.read();
    ["min_age", "max_age"].forEach((key, i) => { if (ages[i].value) index[key] = ages[i].valueAsNumber; });
    return index;
  };
}

function question() {
  const body = { criteria: [...byId("criteria").children].map((row) => row.question()) };
  if (byId("use-index").checked) body.index = byId("index").question();
  if (byId("sex").value) body.sex = byId("sex").value;
  return body;
}

function update() {
  const timed = byId("use-index").checked;
  byId("index").hidden = !timed;
  // A hidden field must not stop the form from being sent.
  byId("index").querySelectorAll("input").forEach((input) => { input.disabled = !timed || input.hidden; });
  document.querySelectorAll(".when").forEach((select) => { select.hidden = !timed; });
  const count = byId("criteria").children.length;
  byId("add").disabled = count >= MOST_CONDITIONS;
  byId("submit").disabled = !count && !timed;
  byId("request").textContent = `POST /count\n${JSON.stringify(question(), null, 2)}`;
  byId("result").hidden = true;       // an old answer must not sit under a new question
}

function show(target, reply) {
  target.hidden = false;
  target.classList.toggle("stop", reply.status !== "ok");
  if (reply.status === "ok") target.replaceChildren(make("b", { textContent: number(reply.patients) }), " patients");
  else if (reply.status === "invalid") target.textContent = `Check the question. ${reply.problems.map((p) => `${p.field}: ${p.problem}`).join("; ")}`;
  else target.textContent = reply.message;
}

async function ask(event) {
  event.preventDefault();
  byId("submit").disabled = true;
  const body = JSON.stringify(question());
  try {
    const reply = await fetch("/count", { method: "POST", headers: { "Content-Type": "application/json" }, body });
    const answer = await reply.json();
    if (body === JSON.stringify(question())) show(byId("result"), answer);
  } catch {
    show(byId("result"), { status: "error", message: "The service did not reply. Check that it is still running, then try again." });
  } finally {
    byId("submit").disabled = !byId("criteria").children.length && !byId("use-index").checked;
  }
}

function table(target, headings, rows) {
  const cell = (tag, value, i) => make(tag, { textContent: typeof value === "number" ? number(value) : value,
    className: typeof rows[0]?.[i] === "number" ? "number" : "" });
  target.replaceChildren(make("thead", {}, make("tr", {}, ...headings.map((h, i) => cell("th", h, i)))),
    make("tbody", {}, ...rows.map((row) => make("tr", {}, ...row.map((value, i) => cell("td", value, i))))));
}

async function getJson(path) {
  const reply = await fetch(path);
  if (!reply.ok && reply.status !== 403) throw new Error(path);
  return reply.json();
}

async function loadQuality() {
  const report = await getJson("/data-quality");
  const files = Object.entries(report.files);
  byId("audit").textContent = `Every row is accounted for. The self-audit searched the output for ${number(report.self_audit.identifiers)} original identifiers and names, and found none.`;
  table(byId("files"), ["File", "Rows in", "Kept", "Removed"], files.map(([name, f]) => [`${name}.csv`, f.rows.in, f.rows.kept, f.rows.removed]));
  const used = files.flatMap(([name, f]) => Object.entries({ ...f.removed, ...f.changed_or_flagged })
    .filter(([, rows]) => rows).map(([rule, rows]) => [`${name}.csv`, rows, report.rules[rule]]));
  table(byId("rules"), ["File", "Rows", "What happened"], used);
}

async function start() {
  getJson("/research-question").then((reply) => show(byId("research"), reply))
    .catch(() => { byId("research").textContent = "The answer could not be loaded. Reload the page to try again."; });
  loadQuality().catch(() => { byId("audit").textContent = "The pipeline report could not be loaded. Use the run command to create it."; });
  try {
    catalog = await getJson("/catalog");
  } catch {
    show(byId("result"), { status: "error", message: "The list of diagnoses, drugs and tests could not be loaded. Reload the page to try again." });
    return;
  }
  buildIndex();
  byId("use-index").checked = true;
  addCondition("diagnosis", "44054006");
  addCondition("lab", "4548-4", ">", 5.7, "after");
  byId("add").addEventListener("click", () => addCondition());
  byId("form").addEventListener("input", update);
  byId("form").addEventListener("change", update);
  byId("form").addEventListener("submit", ask);
}

start();
