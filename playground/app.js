// Copyright 2026 Zuhal Karadavut
// SPDX-License-Identifier: Apache-2.0

import { EXAMPLES } from "./examples.js";

const REPOSITORY = "https://github.com/zuhalsicim/sql-rewrite-scorecard";
// GitHub answers "URI too long" a little above this.
const LONGEST_ADDRESS = 7500;
const PAUSE_AFTER_TYPING = 350;
const PROOFS = `${REPOSITORY}/blob/main/SqlScorecard/Rules.lean`;

const TITLES = {
  rule01: "NOT IN as NOT EXISTS",
  rule02: "COUNT(*) as COUNT(column)",
  rule04: "x = c OR x <> c as TRUE",
  rule05: "WHERE condition moved into the LEFT JOIN",
  rule07: "NOT IN (a, NULL) as <> a",
  rule10: "x = x as TRUE",
  rule11: "EXCEPT / INTERSECT as NOT EXISTS / EXISTS",
  rule14: "SUM(a + b) as SUM(a) + SUM(b)",
};

const byId = (id) => document.getElementById(id);
const schema = byId("schema");
const queries = byId("queries");
const dialect = byId("dialect");
const examples = byId("examples");
const status = byId("status");
const verdicts = byId("verdicts");
const share = byId("share");
const issue = byId("issue");

const worker = new Worker("worker.js", { type: "module" });
let ready = false;
let failed = false;
let asked = 0;
let timer = 0;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function verdict(finding) {
  const item = element("li", finding.allowed ? "verdict allowed" : "verdict blocked");
  const head = element("p", "head");
  head.append(
    element("strong", "", finding.allowed ? "Safe" : "Not safe"),
    ` ${TITLES[finding.rule] ?? finding.rule}, line ${finding.line}`,
  );
  item.append(head, element("p", "reason", finding.reason.replace(/^(Blocked|Allowed): /, "")));
  if (finding.lean_theorem) {
    const proof = element("p", "proof", "Proof: ");
    const link = element("a", "", finding.lean_theorem);
    link.href = PROOFS;
    proof.append(link);
    item.append(proof);
  }
  return item;
}

function summary(checked, unsafe) {
  if (checked === 1) {
    return unsafe ? "This rewrite can change the rows you get." : "This rewrite is safe with this schema.";
  }
  return unsafe
    ? `${unsafe} of ${checked} rewrites can change the rows you get.`
    : `All ${checked} rewrites are safe with this schema.`;
}

function show(report) {
  verdicts.replaceChildren(...(report.findings ?? []).map(verdict));
  if (report.error) {
    status.textContent = report.error;
  } else if (report.checked_count === 0) {
    status.textContent =
      "No rewrite to check here. The tool looks for NOT IN, COUNT(column), WHERE after an outer join, and conditions like x = x.";
  } else {
    status.textContent = summary(report.checked_count, report.blocked_count);
  }
  const answer = [status.textContent, ...(report.findings ?? []).map((f) => `${f.rule} line ${f.line}: ${f.reason}`)];
  issue.href = issueAddress(answer.join("\n"));
}

function issueAddress(answer) {
  const address = new URL(`${REPOSITORY}/issues/new`);
  address.searchParams.set("template", "wrong-answer.yml");
  address.searchParams.set("version", `playground, ${dialect.value}`);
  const short = address.href;
  address.searchParams.set("schema", schema.value);
  address.searchParams.set("query", queries.value);
  address.searchParams.set("output", `The gate says:\n${answer}\n\nI think this is wrong because `);
  return address.href.length > LONGEST_ADDRESS ? short : address.href;
}

function ask() {
  if (!ready) return;
  asked += 1;
  worker.postMessage({ id: asked, schema: schema.value, dialect: dialect.value, queries: queries.value });
}

function askSoon() {
  clearTimeout(timer);
  timer = setTimeout(ask, PAUSE_AFTER_TYPING);
}

function fail() {
  failed = true;
  status.textContent =
    "Python did not start. The page loads it from cdn.jsdelivr.net, which a network or a blocker may refuse. The tool also runs on your computer, see below.";
}

worker.addEventListener("error", () => ready || fail());
worker.addEventListener("message", ({ data }) => {
  if (data.kind === "ready") {
    ready = true;
    ask();
  } else if (data.kind === "failed") {
    if (!failed) fail();
  } else if (data.id === asked) {
    show(data.report);
  }
});

// The link holds both texts after the "#", a part of the address that browsers do not send to a server.
function toFragment() {
  const text = JSON.stringify([dialect.value, schema.value, queries.value]);
  const bytes = new TextEncoder().encode(text);
  const base64 = btoa(Array.from(bytes, (byte) => String.fromCharCode(byte)).join(""));
  return base64.replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
}

function fromFragment(fragment) {
  try {
    const binary = atob(fragment.replaceAll("-", "+").replaceAll("_", "/"));
    const bytes = Uint8Array.from(binary, (letter) => letter.charCodeAt(0));
    const parts = JSON.parse(new TextDecoder().decode(bytes));
    if (!Array.isArray(parts) || parts.length !== 3 || !parts.every((part) => typeof part === "string")) return null;
    return { dialect: parts[0] === "postgres" ? "postgres" : "sqlite", schema: parts[1], queries: parts[2] };
  } catch {
    return null;
  }
}

function fill(example) {
  dialect.value = example.dialect;
  schema.value = example.schema;
  queries.value = example.queries;
  ask();
}

EXAMPLES.forEach(({ name }, index) => examples.append(new Option(name, String(index))));
examples.addEventListener("change", () => {
  history.replaceState(null, "", location.pathname);
  fill(EXAMPLES[Number(examples.value)]);
});
schema.addEventListener("input", askSoon);
queries.addEventListener("input", askSoon);
dialect.addEventListener("change", ask);

share.addEventListener("click", async () => {
  history.replaceState(null, "", `#${toFragment()}`);
  try {
    await navigator.clipboard.writeText(location.href);
    share.textContent = "Link copied";
  } catch {
    share.textContent = "Link is in the address bar";
  }
  setTimeout(() => (share.textContent = "Copy link"), 2500);
});

function open() {
  const shared = location.hash.length > 1 ? fromFragment(location.hash.slice(1)) : null;
  if (shared) examples.selectedIndex = -1;
  fill(shared ?? EXAMPLES[0]);
}
addEventListener("hashchange", open);
open();
