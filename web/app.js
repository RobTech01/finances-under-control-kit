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
    back: "first",
    ticked: new Set(),
    open: new Set(),
    entries: [],
    seq: 0,
    sources: [],
    engine: null,
    enginePromise: null,
    reportText: "",
    reportUrl: null,
    hintDismissed: false,
  };

  const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;
  function size(bytes) {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }
  const paint = () => new Promise((done) => requestAnimationFrame(() => setTimeout(done, 0)));

  // ---- views ----
  function show(view, focus = true) {
    state.view = view;
    $("#fail").replaceChildren();
    for (const section of document.querySelectorAll("[data-view]")) section.hidden = section.dataset.view !== view;
    render();
    window.scrollTo(0, 0);
    const heading = $(`#v-${view} h1`);
    if (focus && heading) heading.focus({ preventScroll: true });
  }

  function working(title, note, percent) {
    $("#t-working").textContent = title;
    $("#w-note").textContent = note;
    const bar = $("#w-bar");
    bar.hidden = percent === undefined;
    if (typeof percent === "number") bar.value = percent;
    else bar.removeAttribute("value");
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

  async function startEngine() {
    // The progress bar is for the first load. With a worker in control the files come from the cache.
    const counted = RUNTIME_BYTES && !(navigator.serviceWorker && navigator.serviceWorker.controller);
    working("Loading the report engine", "This happens the first time only. After that the page works with no network.",
      counted ? 0 : undefined);
    const stop = counted ? countRuntimeBytes((got) => {
      if (state.view === "working") $("#w-bar").value = Math.min(99, Math.round((got / RUNTIME_BYTES) * 100));
    }) : () => {};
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
    return { path, name: baseName(path), from, size: eng.py.FS.stat(path).size, info };
  }

  function failed(name, message) {
    return { path: null, name, size: 0, info: { ok: false, message, report: "" } };
  }

  async function addFiles(files) {
    if (!files.length) return;
    const previous = state.view;
    let eng;
    try {
      eng = await engine();
    } catch (error) {
      show(previous === "working" ? "first" : previous);
      if (!error.stale) showFail("The report engine did not load. Check your network, then try again.");
      return;
    }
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
    show(previous === "first" || previous === "working" ? "files" : previous);
  }

  async function loadSamples() {
    try {
      const eng = await engine();
      const samples = eng.py.FS.readdir("/app/samples").filter((name) => !name.startsWith("."));
      const files = samples.map((name) => new File([eng.py.FS.readFile(`/app/samples/${name}`)], name));
      await addFiles(files);
      state.ticked = new Set(good().map((e) => e.info.key));
      render();
    } catch (error) {
      show("first");
      if (!error.stale) showFail("The sample files did not load. Check your network, then try again.");
    }
  }

  function removeEntry(entry) {
    const index = state.entries.indexOf(entry);
    state.entries = state.entries.filter((e) => e !== entry);
    try { if (entry.path) state.engine.py.FS.unlink(entry.path); } catch (error) { /* the file is gone already */ }
    render();
    // Keep the keyboard place: the next row, else the one before, else the heading.
    const buttons = document.querySelectorAll("#f-rows .rm");
    const next = buttons[index] || buttons[index - 1];
    (next || $("#t-files")).focus();
  }

  const good = () => state.entries.filter((e) => e.info.ok);
  const problems = () => state.entries.filter((e) => !e.info.ok);

  function warnings() {
    if (!state.engine || !state.entries.length) return [];
    return state.engine.call("check", state.entries.map((e) => e.info), [...state.ticked]);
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
  // The short name from sources.json. The registry label stays for a format with no entry.
  function shortName(info) {
    const source = state.sources.find((s) => s.key === info.key);
    return source ? source.name : info.format;
  }
  function foundText(info) {
    if (!info.first) return `${shortName(info)}, no rows`;
    return `${shortName(info)}, ${info.first} to ${info.last}`;
  }

  function clipboardOrSelect(text, node, status) {
    const select = () => {
      const range = document.createRange();
      range.selectNodeContents(node);
      const selection = getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      status("Selected. Copy it by hand.");
    };
    try {
      navigator.clipboard.writeText(text).then(() => status("Copied."), select);
    } catch (error) {
      select();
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
    if (entry.size) row.append(el("span", { class: "small", text: [entry.from ? `From ${entry.from}` : "", size(entry.size)].filter(Boolean).join(", ") }));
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
          onclick: () => clipboardOrSelect(info.report, mask, (message) => { status.textContent = message; }) }),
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
      body.append(el("p", { class: "small", text: `Choose this format: ${source.format}` }),
        el("ol", {}, ...source.steps.map((step) => el("li", { text: step }))));
      for (const trap of source.traps) body.append(el("p", { class: "trap", text: trap }));
      if (!source.confirmed) body.append(el("p", { class: "note", text: "These steps are not yet confirmed on a phone." }));
      body.append(el("button", { class: "btn", type: "button", text: "Add this file", onclick: () => $("#picker").click() }));
    }
    card.append(body);
    return card;
  }

  function fillList(list, items) {
    list.replaceChildren(...items.map((text) => el("li", { text })));
  }

  function render() {
    const ready = good().length > 0 && problems().length === 0;
    if (state.view === "guide") {
      $("#g-ticks").replaceChildren(...state.sources.map((s) => {
        const box = el("input", { type: "checkbox", id: `tick-${s.key}`,
          onchange: (event) => {
            event.target.checked ? state.ticked.add(s.key) : state.ticked.delete(s.key);
            render();
          } });
        box.checked = state.ticked.has(s.key);
        return el("label", { class: "tick", for: box.id }, box, el("span", { text: s.name }));
      }));
      const shown = state.sources.filter((s) => state.ticked.has(s.key));
      $("#g-cards").replaceChildren(...(shown.length ? shown.map(sourceCard)
        : [el("p", { class: "p", text: "Tick a bank to see its steps." })]));
      fillList($("#g-warn"), warnings());
      $("#g-create").disabled = !ready;
      $("#g-review").hidden = state.entries.length === 0;
      $("#g-review").textContent = `Review your files (${state.entries.length})`;
    }
    if (state.view === "files") {
      $("#f-rows").replaceChildren(...state.entries.map(fileRow));
      fillList($("#f-warn"), warnings());
      $("#f-create").disabled = !ready;
    }
    if (state.view === "report") {
      const iOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
      const browser = matchMedia("(display-mode: browser)").matches;
      $("#r-install").hidden = state.hintDismissed || !iOS || !browser;
    }
  }

  function showFail(...nodes) {
    $("#fail").replaceChildren(...nodes.map((n) => (typeof n === "string" ? el("p", { text: n }) : n)));
  }

  // ---- the run ----
  async function createReport() {
    const chosen = good();
    working(`Reading ${plural(chosen.length, "file")}`, "Nothing leaves this device.");
    await paint();
    let out;
    try {
      out = state.engine.call("run", chosen.map((e) => e.path));
    } catch (error) {
      out = { ok: false, message: "The report engine stopped.", files: [] };
    }
    if (!out.ok) {
      show("files");
      showFail(out.message, ...out.files.map((text) => el("pre", { class: "mask", text })), reportLinks());
      return;
    }
    state.reportText = out.text;
    if (state.reportUrl) URL.revokeObjectURL(state.reportUrl);
    state.reportUrl = URL.createObjectURL(new Blob([out.html], { type: "text/html" }));
    $("#r-frame").src = state.reportUrl;
    $("#r-status").textContent = "";
    $("#r-text").hidden = true;
    show("report");
  }

  // The frame takes the height of its report, so the page scrolls and not the frame.
  const frame = $("#r-frame");
  const fit = () => {
    const doc = frame.contentDocument;
    if (doc && doc.body) frame.style.height = `${Math.max(320, Math.ceil(doc.body.getBoundingClientRect().height))}px`;
  };
  frame.addEventListener("load", () => {
    fit();
    frame.contentWindow.addEventListener("hashchange", fit);  // a tab change inside the report
    frame.contentWindow.addEventListener("resize", fit);
  });

  function newReport() {
    if (state.reportUrl) URL.revokeObjectURL(state.reportUrl);
    state.reportUrl = null;
    state.reportText = "";
    frame.removeAttribute("src");
    // Drop every picked file and every unpacked ZIP member from the in-memory file system.
    state.engine.py.runPython("import os, shutil\nshutil.rmtree('/in', ignore_errors=True)\nos.makedirs('/in')");
    state.entries = [];
    state.ticked = new Set();
    show("first");
  }

  async function shareText() {
    const text = state.reportText;
    const status = (message) => { $("#r-status").textContent = message; };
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
    try {
      await navigator.clipboard.writeText(text);
      status("Copied the report text.");
    } catch (error) {
      box.hidden = false;
      box.focus();
      box.select();
      status("Selected. Copy it by hand.");
    }
  }

  // ---- events ----
  const actions = {
    pick: () => $("#picker").click(),
    guide: () => { state.back = state.view; show("guide"); },
    back: () => show(state.back === "guide" ? "first" : state.back),
    files: () => show("files"),
    sample: loadSamples,
    create: createReport,
    new: newReport,
    share: shareText,
    dismiss: () => { state.hintDismissed = true; render(); },
  };

  document.addEventListener("click", (event) => {
    const button = event.target.closest("[data-act]");
    if (button && actions[button.dataset.act]) actions[button.dataset.act]();
  });

  $("#picker").addEventListener("change", (event) => {
    const files = Array.from(event.target.files);
    addFiles(files).finally(() => { event.target.value = ""; });
  });

  async function start() {
    try {
      state.sources = await (await fetch("sources.json")).json();
    } catch (error) {
      state.sources = [];
    }
    show("first", false);
  }
  start();
})();
