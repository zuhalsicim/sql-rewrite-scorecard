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
  const report = JSON.parse(check(data.schema, data.dialect, data.queries));
  postMessage({ kind: "report", id: data.id, report });
});
