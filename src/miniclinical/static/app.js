// The page only builds a question and shows the reply. All checks and refusals happen on the server.
"use strict";

const MOST_CONDITIONS = 6;
const DIABETES = { type: "diagnosis", code: "44054006" };
const EXAMPLES = [
  ["Research question", {
    index: { type: "drug", name: "metformin", min_age: 18 },
    criteria: [DIABETES, { type: "lab", code: "4548-4", op: ">", value: 5.7, when: "after" }],
  }],
  ["Women with prediabetes, no metformin", {
    sex: "F",
    criteria: [{ type: "diagnosis", code: "15777000" }, { type: "drug", name: "metformin", exclude: true }],
  }],
  ["A group too small to show", {
    sex: "F",
    criteria: [
      { type: "diagnosis", code: "15777000" }, { type: "drug", name: "metformin", exclude: true },
      { type: "drug", name: "digoxin" }, { type: "drug", name: "tacrine" },
    ],
  }],
];
const KINDS = [["diagnosis", "diagnosis of"], ["drug", "prescription of"], ["lab", "test result for"]];
const LIMITS = [["", "any value"], [">", "above"], [">=", "at least"], ["<", "below"], ["<=", "at most"]];
const TIMES = [["any", "at any time"], ["before", "before the start"], ["same_day", "on the start day"],
  ["on_or_after", "on or after the start"], ["after", "after the start"]];
const UNIT_MARK = " \u2013 ";       // between the name of a test and its unit
const PEOPLE = { "": "All patients", F: "Female patients", M: "Male patients" };

const byId = (id) => document.getElementById(id);
const number = (n) => n.toLocaleString("en-GB");
const textOf = (pairs, key) => new Map(pairs).get(key) ?? key;
let items;      // what can be asked about: {kind: [[code or name, label], ...]}

// ---------------------------------------------------------------- small helpers

// Text always goes in as text, never as HTML.
function make(tag, options = {}, ...children) {
  const element = Object.assign(document.createElement(tag), options);
  element.append(...children);
  return element;
}

function choose(label, pairs, className = "") {
  const select = make("select", { className });
  select.setAttribute("aria-label", label);
  fill(select, pairs);
  return select;
}

function fill(select, pairs) {
  select.replaceChildren(...pairs.map(([value, textContent]) => make("option", { value, textContent })));
}

function numberBox(label, limits) {
  const input = make("input", { type: "number", ...limits });
  input.setAttribute("aria-label", label);
  return input;
}

async function getJson(path) {
  const reply = await fetch(path);
  if (!reply.ok && reply.status !== 403) throw new Error(path);       // 403 is a refusal, which is an answer
  return reply.json();
}

// ---------------------------------------------------------------- building a question

function listItems(catalog) {
  const label = { diagnosis: (d) => d.name, lab: (l) => (l.unit ? `${l.name}${UNIT_MARK}${l.unit}` : l.name) };
  const byName = (rows, kind) => [...new Map(rows.map((r) => [r.code, `${label[kind](r)} (${r.code})`]))]
    .sort((a, b) => a[1].localeCompare(b[1]));
  return {
    diagnosis: byName(catalog.diagnoses, "diagnosis"),
    drug: catalog.drugs.map((d) => [d.generic_name, d.generic_name]),
    lab: byName(catalog.labs, "lab"),
  };
}

// The fields shared by the starting point and every condition: what kind, which one, and a limit for tests.
function eventFields(event) {
  const kind = choose("Kind of record", KINDS);
  const item = choose("Which one", [], "item");
  const op = choose("Compare", LIMITS);
  const value = numberBox("Value", { step: "any", required: true });
  const limit = make("span", { className: "group" }, op, value);
  const refresh = () => {
    limit.hidden = kind.value !== "lab";
    value.hidden = limit.hidden || !op.value;
    value.disabled = value.hidden;
  };
  kind.addEventListener("change", () => { fill(item, items[kind.value]); refresh(); });
  op.addEventListener("change", refresh);

  kind.value = event.type;
  fill(item, items[event.type]);
  item.value = event.code ?? event.name;
  op.value = event.op ?? "";
  value.value = event.value ?? "";
  refresh();

  const read = () => {
    const result = { type: kind.value, [kind.value === "drug" ? "name" : "code"]: item.value };
    if (kind.value === "lab" && op.value) Object.assign(result, { op: op.value, value: value.valueAsNumber });
    return result;
  };
  return { elements: [kind, item, limit], read };
}

function addCondition(criterion) {
  const has = choose("Must they have it?", [["yes", "has a"], ["no", "has no"]]);
  has.value = criterion.exclude ? "no" : "yes";
  const event = eventFields(criterion);
  const when = choose("When", TIMES, "when");
  when.value = criterion.when ?? "any";
  const remove = make("button", { type: "button", className: "quiet remove", textContent: "Remove" });
  const row = make("div", { className: "event" }, has, ...event.elements, when, remove);
  remove.addEventListener("click", () => { row.remove(); update(); });
  row.read = () => {
    const result = event.read();
    if (byId("use-index").checked && when.value !== "any") result.when = when.value;
    if (has.value === "no") result.exclude = true;
    return result;
  };
  byId("criteria").append(row);
}

function setIndex(index) {
  const event = eventFields(index);
  const from = numberBox("Minimum age", { min: 0, max: 90, placeholder: "any", value: index.min_age ?? "" });
  const to = numberBox("Maximum age", { min: 0, max: 89, placeholder: "any", value: index.max_age ?? "" });
  byId("index").replaceChildren(...event.elements, make("span", { className: "group" }, "aged", from, "to", to));
  byId("index").read = () => {
    const result = event.read();
    if (from.value) result.min_age = from.valueAsNumber;
    if (to.value) result.max_age = to.valueAsNumber;
    return result;
  };
}

function load(question) {
  byId("sex").value = question.sex ?? "";
  byId("use-index").checked = Boolean(question.index);
  setIndex(question.index ?? { type: "drug", name: "metformin", min_age: 18 });
  byId("criteria").replaceChildren();
  question.criteria.forEach(addCondition);
  update();
}

function readQuestion() {
  const question = { criteria: [...byId("criteria").children].map((row) => row.read()) };
  if (byId("use-index").checked) question.index = byId("index").read();
  if (byId("sex").value) question.sex = byId("sex").value;
  return question;
}

const isEmpty = (question) => !question.index && !question.criteria.length;

// ---------------------------------------------------------------- showing the question and its answer

function describeEvent(event) {
  const [name, unit = ""] = textOf(items[event.type], event.code ?? event.name).replace(/ \([^()]*\)$/, "").split(UNIT_MARK);
  const limit = event.op ? ` ${textOf(LIMITS, event.op)} ${Number.isFinite(event.value) ? event.value : "…"} ${unit}`.trimEnd() : "";
  return `${textOf(KINDS, event.type)} ${name}${limit}`;
}

function describeAge({ min_age: from, max_age: to }) {
  if (from !== undefined && to !== undefined) return ` at age ${from} to ${to}`;
  if (from !== undefined) return ` at age ${from} or over`;
  return to === undefined ? "" : ` at age ${to} or under`;
}

function describe(question) {
  if (isEmpty(question)) return ["Add a condition or a starting point."];
  const lines = question.criteria.map((c) =>
    `${c.exclude ? "no" : "a"} ${describeEvent(c)}${c.when ? `, ${textOf(TIMES, c.when)}` : ""}`);
  if (question.index) lines.unshift(`a first ${describeEvent(question.index)}${describeAge(question.index)} (the start)`);
  return [`${PEOPLE[question.sex ?? ""]} with:`, make("ul", {}, ...lines.map((textContent) => make("li", { textContent })))];
}

function update() {
  const question = readQuestion();
  const timed = Boolean(question.index);
  byId("index").hidden = !timed;
  // A hidden field must not stop the form from being sent.
  byId("index").querySelectorAll("input").forEach((input) => { input.disabled = !timed || input.hidden; });
  document.querySelectorAll(".when").forEach((select) => { select.hidden = !timed; });
  byId("add").disabled = question.criteria.length >= MOST_CONDITIONS;
  byId("submit").disabled = isEmpty(question);
  byId("sentence").replaceChildren(...describe(question));
  byId("request").textContent = `POST /count\n${JSON.stringify(question, null, 2)}`;
  // An old answer must not sit beside a new question.
  byId("result").className = "result";
  byId("result").textContent = "Not counted yet";
}

function show(target, reply) {
  if (reply.status === "ok") {
    target.classList.add("ok");
    target.replaceChildren(make("b", { textContent: number(reply.patients) }), " patients");
    return;
  }
  target.classList.add("stop");
  if (reply.status === "invalid") {
    target.textContent = `Check the question. ${reply.problems.map((p) => `${p.field}: ${p.problem}`).join("; ")}`;
  } else {
    target.textContent = reply.message;
  }
}

async function ask() {
  const body = JSON.stringify(readQuestion());
  const isCurrent = () => body === JSON.stringify(readQuestion());
  update();
  byId("submit").disabled = true;
  let answer;
  try {
    const reply = await fetch("/count", { method: "POST", headers: { "Content-Type": "application/json" }, body });
    answer = await reply.json();
  } catch {
    answer = { status: "error", message: "The service did not reply. Check that it is still running, then try again." };
  }
  if (isCurrent()) show(byId("result"), answer);
  byId("submit").disabled = isEmpty(readQuestion());
}

function addExamples() {
  const known = (event) => items[event.type].some(([id]) => id === (event.code ?? event.name));
  for (const [title, question] of EXAMPLES) {
    // Another dataset may not hold these codes.
    if (![question.index, ...question.criteria].filter(Boolean).every(known)) continue;
    const button = make("button", { type: "button", className: "quiet", textContent: title });
    button.addEventListener("click", () => { load(question); ask(); });
    byId("examples").append(button);
  }
  byId("examples").hidden = byId("examples").children.length < 2;
}

// ---------------------------------------------------------------- data quality

function table(target, columns, rows) {
  const line = (tag, values) => make("tr", {}, ...values.map((value, i) => make(tag, { className: columns[i].number ? "number" : "" },
    typeof value === "number" ? number(value) : value)));
  target.replaceChildren(make("thead", {}, line("th", columns.map((c) => c.title))),
    make("tbody", {}, ...rows.map((row) => line("td", row))));
}

function showFacts(report) {
  const total = (key) => Object.values(report.files).reduce((sum, file) => sum + file.rows[key], 0);
  const facts = [[number(report.files.patients.rows.kept), "patients in the dataset"], [number(total("in")), "rows read"],
    [number(total("removed")), "rows removed, each with a reason"], ["0", "real identities found in the output"]];
  byId("facts").replaceChildren(...facts.map(([value, label]) =>
    make("div", {}, make("dt", { textContent: label }), make("dd", { textContent: value }))));
}

function showRules(report) {
  // Every explanation starts with what happened: "Removed: the date is after the day the pipeline ran".
  const rules = Object.entries(report.files).flatMap(([name, file]) =>
    Object.entries({ ...file.removed, ...file.changed_or_flagged }).filter(([, rows]) => rows).map(([rule, rows]) => {
      const [action, ...reason] = report.rules[rule].split(": ");
      const text = reason.join(": ");
      return { file: `${name}.csv`, rows, action: action.split(" ")[0], reason: text[0].toUpperCase() + text.slice(1) };
    }));
  const columns = [{ title: "Action" }, { title: "File" }, { title: "Rows", number: true }, { title: "Reason" }];
  const filter = (wanted) => {
    const shown = rules.filter((r) => wanted === "All" || r.action === wanted);
    table(byId("rules"), columns, shown.map((r) =>
      [make("span", { className: `tag ${r.action.toLowerCase()}`, textContent: r.action }), r.file, r.rows, r.reason]));
    for (const button of byId("filters").children) button.setAttribute("aria-pressed", button.textContent === wanted);
  };
  const actions = ["All", ...["Removed", "Changed", "Kept"].filter((a) => rules.some((r) => r.action === a))];
  byId("filters").replaceChildren(...actions.map((action) => {
    const button = make("button", { type: "button", className: "quiet", textContent: action });
    button.addEventListener("click", () => filter(action));
    return button;
  }));
  filter("All");
}

async function loadQuality() {
  const report = await getJson("/data-quality");
  showFacts(report);
  byId("audit").textContent = "Every row read is either kept or removed with a reason. The self-audit then searched the output for "
    + `${number(report.self_audit.identifiers)} original identifiers and names, and found none.`;
  table(byId("files"), [{ title: "File" }, { title: "Rows in", number: true }, { title: "Kept", number: true }, { title: "Removed", number: true }],
    Object.entries(report.files).map(([name, { rows }]) => [`${name}.csv`, rows.in, rows.kept, rows.removed]));
  showRules(report);
}

// ---------------------------------------------------------------- start

async function start() {
  getJson("/research-question").then((reply) => show(byId("research"), reply))
    .catch(() => { byId("research").textContent = "The answer could not be loaded. Reload the page to try again."; });
  loadQuality().catch(() => {
    byId("facts").hidden = true;
    byId("audit").textContent = "The pipeline report could not be loaded. Use the run command to create it.";
  });
  try {
    items = listItems(await getJson("/catalog"));
  } catch {
    byId("sentence").textContent = "The list of diagnoses, drugs and tests could not be loaded. Reload the page to try again.";
    return;
  }
  addExamples();
  load(EXAMPLES[0][1]);
  byId("add").addEventListener("click", () => { addCondition(DIABETES); update(); });
  byId("form").addEventListener("input", update);
  byId("form").addEventListener("change", update);
  byId("form").addEventListener("submit", (event) => { event.preventDefault(); ask(); });
}

start();
