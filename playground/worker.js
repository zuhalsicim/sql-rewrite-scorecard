// Copyright 2026 Zuhal Karadavut
// SPDX-License-Identifier: Apache-2.0

// Runs the Python package away from the page's own thread, so typing never waits for a check.

import { loadPyodide } from "https://cdn.jsdelivr.net/pyodide/v314.0.8/full/pyodide.mjs";

async function start() {
  const [pyodide, archive] = await Promise.all([
    loadPyodide(),
    fetch(new URL("package.zip", import.meta.url)).then((answer) => {
      if (!answer.ok) throw new Error(`package.zip: ${answer.status}`);
      return answer.arrayBuffer();
    }),
  ]);
  pyodide.unpackArchive(archive, "zip");
  return pyodide.pyimport("check").check;
}

const ready = start();
ready.then(
  () => postMessage({ kind: "ready" }),
  (error) => postMessage({ kind: "failed", text: String(error) }),
);

addEventListener("message", async ({ data }) => {
  const check = await ready;
  let report;
  try {
    report = JSON.parse(check(data.schema, data.dialect, data.queries));
  } catch (error) {
    // The last line of a Python traceback names the error.
    const reason = String(error).trim().split("\n").at(-1);
    report = { error: `The check itself failed (${reason}). Please report it, so that it can be fixed.` };
  }
  postMessage({ kind: "report", id: data.id, report });
});
