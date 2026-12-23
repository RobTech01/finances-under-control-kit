"use strict";
// The page shell. It runs the fuck package in the browser through Pyodide.
// It fetches nothing from another origin and stores nothing.
(() => {
  const $ = (selector) => document.querySelector(selector);
  const RUNTIME_BYTES = Number(document.body.dataset.runtimeBytes) || 0;

  // Build one element. Text always goes in as text, never as markup.
  function el(tag, props = {}, ...kids) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props)) {
      if (key === "class") node.className = value;
      else if (key === "text") node.textContent = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else if (value !== false && value !== null) node.setAttribute(key, value === true ? "" : value);
    }
    node.append(...kids);
    return node;
  }

  const state = {
    view: "first",
    ticked: new Set(),
    implied: new Set(),  // The ticks that came from a file and not from the person.
    open: new Set(),
    entries: [],
    seq: 0,
    sources: [],
    engine: null,
    enginePromise: null,
    percent: 0,  // How much of the runtime has loaded.
    sample: false,  // The entries are the sample files.
    reportText: "",  // Empty when no report fits the entries.
    hintDismissed: false,
    used: false,  // The person has started something, so the page must not reload by itself.
  };

  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  const paint = () => new Promise((done) => requestAnimationFrame(() => setTimeout(done, 0)));

  // ---- views ----
  // Each view is a step in the browser history. So Back goes to the view before and does not leave the page.
  function show(view, { focus = true, step = true } = {}) {
    state.view = view;
    if (step && view !== "working" && view !== history.state?.view) history.pushState({ view }, "");
    $("#fail").replaceChildren();
    for (const section of document.querySelectorAll("[data-view]")) section.hidden = section.dataset.view !== view;
    render();
    window.scrollTo(0, 0);
    const heading = $(`#v-${view} h1`);
    if (focus && heading) heading.focus({ preventScroll: true });
  }

  window.addEventListener("popstate", (event) => {
    const view = event.state?.view ?? "first";
    if (view === "report" && !state.reportText && good().length) return createReport({ step: false });  // The files changed.
    const empty = view === "report" ? !state.reportText : view === "files" && !state.entries.length;
    show(empty ? "first" : view, { step: false });
  });

  function working(title, note, percent) {
    $("#t-working").textContent = title;
    $("#w-note").textContent = note;
    const bar = $("#w-bar");
    bar.hidden = percent === undefined;
    if (!bar.hidden) bar.value = percent;
    if (state.view !== "working") show("working");
  }

  // ---- the report engine ----
  function loadScript(src) {
    return new Promise((done, fail) => {
      const tag = el("script", { src });
      tag.onload = done;
      tag.onerror = () => fail(new Error(`Cannot load ${src}.`));
      document.head.append(tag);
    });
  }

  // Count the bytes of the runtime files while Pyodide fetches them. Nothing is fetched twice.
  function countRuntimeBytes(onBytes) {
    const real = window.fetch;
    let got = 0;
    window.fetch = async (input, init) => {
      const response = await real.call(window, input, init);
      const url = typeof input === "string" ? input : input.url || String(input);
      if (!response.body || !url.includes("/py/")) return response;
      const counter = new TransformStream({
        transform(chunk, controller) {
          got += chunk.byteLength;
          onBytes(got);
          controller.enqueue(chunk);
        },
      });
      return new Response(response.body.pipeThrough(counter), {
        status: response.status, statusText: response.statusText, headers: response.headers });
    };
    return () => { window.fetch = real; };
  }

  // With a worker in control the runtime comes from the cache, so it needs no progress bar and costs no data.
  const cached = () => !RUNTIME_BYTES || Boolean(navigator.serviceWorker && navigator.serviceWorker.controller);

  async function startEngine() {
    const stop = cached() ? () => {} : countRuntimeBytes((got) => {
      state.percent = Math.min(99, Math.round((got / RUNTIME_BYTES) * 100));
      if (state.view === "working") $("#w-bar").value = state.percent;
    });
    let py;
    try {
      await loadScript("py/pyodide.js");
      py = await window.loadPyodide({ indexURL: new URL("py/", location.href).href });
    } finally {
      stop();
    }
    const bundle = await (await fetch("app.zip", { cache: "no-cache" })).arrayBuffer();
    py.unpackArchive(bundle, "zip", { extractDir: "/app" });
    // A page of one build must not run the files of another. After a deploy, load the new page once.
    // A second mismatch on the same build means the files are still being published.
    const build = document.body.dataset.build;
    if (py.FS.readFile("/app/BUILD", { encoding: "utf8" }) !== build) {
      if (new URLSearchParams(location.search).get("b") === build) {
        $("#net-status").textContent = "A newer version is being published. Try again in a few minutes.";
        throw Object.assign(new Error("stale"), { stale: true });
      }
      location.replace(`${location.pathname}?b=${encodeURIComponent(build)}`);
      await new Promise(() => {});
    }
    py.FS.mkdirTree("/in");
    py.runPython([
      "import sys, json",
      "sys.path.insert(0, '/app')",
      "import glue",
      "def call(name, args):",
      "    return json.dumps(getattr(glue, name)(*json.loads(args)))",
    ].join("\n"));
    const callPy = py.globals.get("call");
    state.engine = {
      py,
      call: (name, ...args) => JSON.parse(callPy(name, JSON.stringify(args))),
    };
    registerWorker();
    return state.engine;
  }

  function engine() {
    if (!state.enginePromise) {
      state.enginePromise = startEngine().catch((error) => {
        state.enginePromise = null;
        throw error;
      });
    }
    return state.enginePromise;
  }

  // Load the engine while the person still picks files. A failure shows once the page needs the engine.
  const warm = () => { engine().catch(() => {}); };

  async function readyEngine() {
    if (!state.engine) {
      if (cached()) working("Loading the report engine", "");
      else working("Loading the report engine", "The first visit takes longer. After that the page works offline.", state.percent);
    }
    return engine();
  }

  // The worker caches the page files so that the page works with no network.
  // If the worker cannot install, the page says so and stays usable online.
  function registerWorker() {
    const warn = () => { $("#net-status").textContent = "This page needs a network connection. Offline use is not ready."; };
    if (!("serviceWorker" in navigator)) return warn();
    navigator.serviceWorker.register("sw.js").then((registration) => {
      const watch = (worker) => worker && worker.addEventListener("statechange", () => {
        // A failed update leaves the old worker in charge, so only a first install counts.
        if (worker.state === "redundant" && !registration.active) warn();
      });
      watch(registration.installing);
    }, warn);
  }

  // ---- files ----
  const baseName = (path) => path.split("/").pop();

  function entryFor(eng, path, from) {
    const info = eng.call("inspect", path);
    return { path, name: baseName(path), from, info };
  }

  function failed(name, message) {
    return { path: null, name, info: { ok: false, message, report: "" } };
  }

  // One job at a time. So files that arrive during a load wait for their turn.
  let turn = Promise.resolve();
  const inTurn = (job) => (...args) => {
    turn = turn.catch(() => {}).then(() => job(...args));
    return turn;
  };
  const addFiles = inTurn(readFiles);

  // Files that all read well go straight to the report. The guide waits, because it collects one file per bank.
  async function readFiles(files, sample = false) {
    if (!files.length) return;
    const from = state.view;
    let eng;
    try {
      eng = await readyEngine();
    } catch (error) {
      show(from === "working" ? "first" : from);
      if (!error.stale) showFail("The report engine did not load. Check your network, then try again.");
      return;
    }
    if (state.sample || sample) clear();
    state.sample = sample;
    state.reportText = "";
    for (const file of files) {
      // One unexpected error stops only its own file. The row never shows the error text, which can quote file values.
      try {
        const dir = `/in/${++state.seq}`;
        eng.py.FS.mkdirTree(dir);
        const path = `${dir}/${file.name.replace(/[\\/]/g, "_")}`;
        eng.py.FS.writeFile(path, new Uint8Array(await file.arrayBuffer()));
        const unpacked = eng.call("unpack", path);
        if (!unpacked.paths.length && !unpacked.skipped.length) {
          state.entries.push(failed(file.name, `${file.name} holds no CSV or XML file.`));
        }
        for (const name of unpacked.skipped) state.entries.push(failed(name, `${name} is too large and was skipped.`));
        for (const p of unpacked.paths) {
          try {
            state.entries.push(entryFor(eng, p, p === path ? undefined : file.name));
          } catch (error) {
            state.entries.push(failed(baseName(p), `${baseName(p)} cannot be read.`));
          }
        }
      } catch (error) {
        state.entries.push(failed(file.name, `${file.name} cannot be read.`));
      }
    }
    for (const { info: { key } } of sample ? [] : good()) {
      if (!state.ticked.has(key)) state.implied.add(key);
      state.ticked.add(key);
    }
    if (good().length < state.entries.length) show("files");
    else if (from === "guide") show("guide");
    else await createReport();
  }

  async function loadSamples() {
    try {
      const eng = await readyEngine();
      const samples = eng.py.FS.readdir("/app/samples").filter((name) => !name.startsWith("."));
      await readFiles(samples.map((name) => new File([eng.py.FS.readFile(`/app/samples/${name}`)], name)), true);
    } catch (error) {
      show("first");
      if (!error.stale) showFail("The sample files did not load. Check your network, then try again.");
    }
  }

  function removeEntry(entry) {
    const index = state.entries.indexOf(entry);
    state.entries = state.entries.filter((e) => e !== entry);
    state.reportText = "";
    const { key } = entry.info;
    if (!good().some((e) => e.info.key === key) && state.implied.delete(key)) state.ticked.delete(key);
    try { if (entry.path) state.engine.py.FS.unlink(entry.path); } catch (error) { /* the file is gone already */ }
    render();
    // Keep the keyboard place: the next row, else the one before, else the heading.
    const buttons = document.querySelectorAll("#f-rows .rm");
    const next = buttons[index] || buttons[index - 1];
    (next || $("#t-files")).focus();
  }

  const good = () => state.entries.filter((e) => e.info.ok);

  function warnings() {
    if (!state.engine || !state.entries.length) return [];
    return state.engine.call("check", state.entries.map((e) => e.info), state.sample ? [] : [...state.ticked]);
  }

  // ---- links to report a problem ----
  // The footer link opens the problem form with the build. An unrecognised file opens the missing-bank form.
  function reportLinks(template = "problem.yml") {
    const url = new URL($("#report-link").href);
    if (template !== "problem.yml") url.search = `?template=${template}`;
    return el("span", { class: "links" },
      el("a", { href: url.href, target: "_blank", rel: "noopener", text: "Report a problem" }),
      el("a", { href: $("#mail-link").href, text: "Report by email" }));
  }

  // ---- rendering ----
  function foundText(info) {
    // The registry label stays when sources.json did not load.
    const name = state.sources.find((s) => s.key === info.key)?.name ?? info.format;
    return info.first ? `${name}, ${info.first} to ${info.last}` : `${name}, no rows`;
  }

  async function copyOrSelect(text, select, status, done) {
    try {
      await navigator.clipboard.writeText(text);
      status.textContent = done;
    } catch (error) {
      select();
      status.textContent = "Selected. Copy it by hand.";
    }
  }

  function fileRow(entry) {
    const { info } = entry;
    const status = el("p", { class: "small", role: "status" });
    const top = el("div", { class: "top" },
      el("span", { class: "fname", text: entry.name }),
      el("button", { class: "rm", type: "button", "aria-label": `Remove ${entry.name}`, text: "Remove",
        onclick: () => removeEntry(entry) }));
    const row = el("li", { class: info.ok ? "row" : "row bad" }, top);
    if (entry.from) row.append(el("span", { class: "small", text: `From ${entry.from}` }));
    if (info.ok) {
      row.append(el("span", { class: "info", text: info.first ? `${foundText(info)}, ${plural(info.rows, "row")}` : foundText(info) }));
      if (info.skipped) row.append(el("span", { class: "note", text: `${plural(info.skipped, "row")} skipped.` }));
      if (info.notes.length) row.append(el("span", { class: "note", text: info.notes.join(" ").replace(/^./, (c) => c.toUpperCase()) }));
      return row;
    }
    row.append(el("span", { class: "err", text: info.message }));
    if (info.report) {
      const mask = el("pre", { class: "mask", text: info.report });
      row.append(el("span", { class: "small", text: "Format report. Values are masked. Read it before you share it." }), mask,
        el("button", { class: "btn", type: "button", text: "Copy format report",
          onclick: () => copyOrSelect(info.report, () => getSelection().selectAllChildren(mask), status, "Copied.") }),
        status);
    }
    row.append(reportLinks(info.report ? "missing-bank.yml" : "problem.yml"));
    return row;
  }

  function sourceCard(source) {
    const open = state.open.has(source.key);
    const mine = good().filter((e) => e.info.key === source.key);
    const id = `steps-${source.key}`;
    const head = el("button", { class: "tap", type: "button", "aria-expanded": String(open), "aria-controls": id,
      onclick: () => { open ? state.open.delete(source.key) : state.open.add(source.key); render(); } },
      el("span", { text: source.name }),
      el("span", { class: mine.length ? "ok" : "none", text: mine.length ? "File added" : "No file yet" }),
      el("span", { class: "chev", "aria-hidden": "true", text: open ? "⌃" : "⌄" }));
    const card = el("div", { class: "card" }, head);
    for (const e of mine) card.append(el("div", { class: "found", text: foundText(e.info) }));
    const body = el("div", { id, class: "rows", hidden: !open });
    if (open) {
      body.append(el("ol", {}, ...source.steps.map((step) => el("li", { text: step }))));
      for (const trap of source.traps) body.append(el("p", { class: "trap", text: trap }));
      if (!source.confirmed) body.append(el("p", { class: "note", text: "These steps are not yet confirmed on a phone." }));
      body.append(el("button", { class: "btn", type: "button", text: "Add this file", onclick: actions.pick }));
    }
    card.append(body);
    return card;
  }

  function fillList(list, items) {
    list.replaceChildren(...items.map((text) => el("li", { text })));
  }

  function render() {
    const bad = state.entries.filter((e) => !e.info.ok);
    for (const button of [$("#g-create"), $("#f-create")]) {
      button.disabled = !good().length;
      button.textContent = bad.length && good().length ? `Create report without ${plural(bad.length, "file")}` : "Create report";
    }
    for (const button of [$("#n-files"), $("#g-review"), $("#r-files")]) {
      button.hidden = !state.entries.length || state.sample;
      button.textContent = `Your files (${state.entries.length})`;
    }
    $("#n-sample").hidden = !$("#n-files").hidden;  // The sample would replace the files.
    if (state.view === "guide") {
      $("#g-ticks").replaceChildren(...state.sources.map((s) => {
        const box = el("input", { type: "checkbox", id: `tick-${s.key}`,
          onchange: (event) => {
            event.target.checked ? state.ticked.add(s.key) : state.ticked.delete(s.key);
            state.implied.delete(s.key);
            render();
          } });
        box.checked = state.ticked.has(s.key);
        return el("label", { class: "tick", for: box.id }, box, el("span", { text: s.name }));
      }));
      const shown = state.sources.filter((s) => state.ticked.has(s.key));
      $("#g-cards").replaceChildren(...(shown.length ? shown.map(sourceCard)
        : [el("p", { class: "p", text: "Tick a bank to see its steps." })]));
      fillList($("#g-warn"), warnings());
    }
    if (state.view === "files") {
      $("#f-rows").replaceChildren(...state.entries.map(fileRow));
      fillList($("#f-warn"), warnings());
    }
    if (state.view === "report") {
      fillList($("#r-warn"), [...bad.map((e) => `${e.name} is not in this report.`), ...warnings()]);
      $("#r-sample").hidden = !state.sample;
      $("#r-own").hidden = state.sample;
      const iOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      const browser = matchMedia("(display-mode: browser)").matches;
      $("#r-install").hidden = state.hintDismissed || !iOS || !browser;
    }
  }

  function showFail(...nodes) {
    $("#fail").replaceChildren(...nodes.map((n) => (typeof n === "string" ? el("p", { text: n }) : n)));
  }

  // ---- the run ----
  async function createReport({ step = true } = {}) {
    const chosen = good();
    working(`Reading ${plural(chosen.length, "file")}`, "");
    await paint();
    let out;
    try {
      out = state.engine.call("run", chosen.map((e) => e.path));
    } catch (error) {
      out = { ok: false, message: "The report engine stopped.", files: [] };
    }
    if (!out.ok) {
      show("files", { step });
      showFail(out.message, ...out.files.map((text) => el("pre", { class: "mask", text })), reportLinks());
      return;
    }
    state.reportText = out.text;
    // The package escapes every value in this markup, and the CSP of the page runs no script from it.
    const page = new DOMParser().parseFromString(out.html, "text/html");
    report.replaceChildren(page.querySelector("style"), page.querySelector(".win"));
    $("#r-status").textContent = "";
    $("#r-text").hidden = true;
    show("report");
  }

  // The report is part of this page, with no frame and no file of its own that a browser could download instead.
  // The shadow root keeps its styles and ids apart from those of the page.
  const report = $("#r-report").attachShadow({ mode: "open" });
  report.addEventListener("change", () => {  // A new tab starts at its top.
    if ($("#r-report").getBoundingClientRect().top < 0) $("#r-report").scrollIntoView();
  });

  // Drop the report, every picked file and every unpacked ZIP member from memory.
  function clear() {
    state.reportText = "";
    report.replaceChildren();
    state.entries = [];
    state.sample = false;
    state.engine.py.runPython("import os, shutil\nshutil.rmtree('/in', ignore_errors=True)\nos.makedirs('/in')");
  }

  function newReport() {
    clear();
    state.ticked = new Set();
    state.implied = new Set();
    show("first");
  }

  async function shareText() {
    const text = state.reportText;
    try {
      if (navigator.share) {
        await navigator.share({ text });
        return;
      }
    } catch (error) {
      if (error && error.name === "AbortError") return;
    }
    const box = $("#r-text");
    box.value = text;
    await copyOrSelect(text, () => {
      box.hidden = false;
      box.focus();
      box.select();
    }, $("#r-status"), "Copied the report text.");
  }

  // ---- events ----
  const actions = {
    pick: () => { $("#picker").click(); warm(); },
    guide: () => {
      if (state.sample) clear();
      warm();
      show("guide");
    },
    back: () => history.back(),
    files: () => show("files"),
    sample: inTurn(loadSamples),
    create: inTurn(createReport),
    new: newReport,
    share: shareText,
    dismiss: () => { state.hintDismissed = true; render(); },
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-act]");
    if (!button || !actions[button.dataset.act]) return;
    state.used = true;
    actions[button.dataset.act]();
  });

  // A page that nobody has used yet moves to a new build. The new worker waits, so ask it to take over, then reload.
  async function followUpdates() {
    const registration = await navigator.serviceWorker?.getRegistration();
    if (!registration || !navigator.serviceWorker.controller) return;  // The first visit has the newest build.
    navigator.serviceWorker.addEventListener("controllerchange", () => { if (!state.used) location.reload(); });
    const ask = () => { if (!state.used) registration.waiting?.postMessage("take over"); };
    registration.addEventListener("updatefound", () => registration.installing?.addEventListener("statechange", ask));
    registration.installing?.addEventListener("statechange", ask);
    ask();
  }

  $("#picker").addEventListener("change", (event) => {
    state.used = true;
    const files = Array.from(event.target.files);
    addFiles(files).finally(() => { event.target.value = ""; });
  });

  // A computer can drop files anywhere. Without this the browser would open the file and leave the page.
  document.addEventListener("dragover", (event) => event.preventDefault());
  document.addEventListener("drop", (event) => {
    event.preventDefault();
    state.used = true;
    addFiles(Array.from(event.dataTransfer.files));
  });

  async function start() {
    try {
      state.sources = await (await fetch("sources.json")).json();
    } catch (error) {
      state.sources = [];
    }
    history.replaceState({ view: "first" }, "");
    show("first", { focus: false });
    if (cached()) warm();
    followUpdates().catch(() => {});  // Without it the page stays on its build, which works.
  }
  start();
})();
