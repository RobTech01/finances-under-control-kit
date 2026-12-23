// Browser checks for the phone page. Run by hand: node web/tests/browser.mjs
// It builds the site into a temporary folder, serves it on localhost and drives Chromium.
// It needs Playwright. It is not part of pytest and not part of CI.
// Set SHOTS=<folder> to also save a screenshot of each state at 390px, light and dark.
import { createRequire } from "node:module";
import { execFileSync } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const { chromium } = createRequire(import.meta.url)("playwright");
const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const SHOTS = process.env.SHOTS;
const TYPES = {
  ".html": "text/html; charset=utf-8", ".js": "text/javascript", ".mjs": "text/javascript", ".css": "text/css",
  ".json": "application/json", ".webmanifest": "application/manifest+json", ".wasm": "application/wasm",
  ".svg": "image/svg+xml", ".png": "image/png", ".zip": "application/zip",
};
const WAIT = 100000;

const results = [];
async function check(name, fn) {
  const only = process.env.ONLY;  // for example ONLY=n,o runs two checks
  if (only && !only.split(",").includes(name.split(".")[0])) return;
  try {
    let timer;
    await Promise.race([fn(), new Promise((_, fail) => { timer = setTimeout(() => fail(new Error("timed out after 120s")), 120000); })]);
    clearTimeout(timer);
    results.push(true);
    console.log(`PASS ${name}`);
  } catch (error) {
    results.push(false);
    console.log(`FAIL ${name}: ${String(error.message || error).split("\n")[0]}`);
  }
}
function assert(condition, message) {
  if (!condition) throw new Error(message);
}

function build(out, commit, runtime) {
  const args = [path.join(ROOT, "tools", "build.py"), "--out", out, "--commit", commit];
  if (runtime) args.push("--runtime", runtime);
  execFileSync("python3", args, { stdio: "pipe" });
}

function serve(dir, port = 0) {
  const server = http.createServer((req, res) => {
    const url = new URL(req.url, "http://localhost");
    if (server.failPath && url.pathname === server.failPath) {  // a test can break one file
      res.writeHead(500).end("broken");
      return;
    }
    const file = path.join(dir, url.pathname === "/" ? "index.html" : decodeURIComponent(url.pathname));
    if (!file.startsWith(dir) || !fs.existsSync(file) || fs.statSync(file).isDirectory()) {
      res.writeHead(404).end("not found");
      return;
    }
    res.writeHead(200, { "Content-Type": TYPES[path.extname(file)] || "application/octet-stream", "Cache-Control": "no-cache" });
    fs.createReadStream(file).pipe(res);
  });
  return new Promise((done) => server.listen(port, "127.0.0.1", () => done({ server, port: server.address().port })));
}
const stop = (server) => new Promise((done) => { server.closeAllConnections(); server.close(done); });

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "fuck-web-"));
const distA = path.join(tmp, "a");
const distB = path.join(tmp, "b");
build(distA, "aaaaaaa");
build(distB, "bbbbbbb", path.join(distA, "py"));

const swText = fs.readFileSync(path.join(distA, "sw.js"), "utf8");
const PRECACHE = JSON.parse(swText.slice(swText.indexOf("const PRECACHE = ") + 17, swText.indexOf("];") + 1));

function nativeReport() {
  const out = path.join(tmp, "native.html");
  execFileSync("python3", ["-m", "fuck", "audit", "--html", out, path.join(ROOT, "tests", "fixtures")], { cwd: ROOT, stdio: "pipe" });
  return fs.readFileSync(out, "utf8");
}
const stripRun = (html) => html.replace(/<span class="run">[^<]*<\/span>/, "");

const open = (page, selector) => page.waitForSelector(`${selector}:not([hidden])`, { timeout: WAIT });
const button = (page, view, name) => page.locator(`#v-${view}`).getByRole("button", { name });

const FIXTURES = path.join(ROOT, "tests", "fixtures");
const fixture = (name) => path.join(FIXTURES, name);

// The report sits in a shadow root. Playwright selectors look inside it.
async function reportShown(pg) {
  await open(pg, "#v-report");
  await pg.locator("#r-report .win").waitFor({ timeout: WAIT });
  return pg.locator("#r-report");
}
const reportHtml = async (pg) => stripRun(await pg.evaluate(() => document.querySelector("#r-report").shadowRoot.querySelector(".win").outerHTML));
async function sample(pg) {
  await pg.getByRole("button", { name: "Try sample data" }).click();
  return reportShown(pg);
}
async function pick(pg, ...names) {
  await pg.setInputFiles("#picker", (names.length ? names : fs.readdirSync(FIXTURES)).map(fixture));
  return reportShown(pg);
}

// What the browser makes of the HTML: the same parser reads both sides.
async function windowOf(browser, html) {
  const page = await browser.newPage();
  await page.setContent(html);
  const out = await page.evaluate(() => document.querySelector(".win").outerHTML);
  await page.close();
  return stripRun(out);
}

const cacheState = (page) => page.evaluate(async () => {
  await navigator.serviceWorker.ready;
  const keys = await caches.keys();
  const counts = {};
  for (const key of keys) counts[key] = (await (await caches.open(key)).keys()).length;
  return counts;
});
async function waitCache(page, want) {
  const end = Date.now() + 90000;
  while (Date.now() < end) {
    if (want(await cacheState(page))) return;
    await page.waitForTimeout(300);
  }
  throw new Error(`cache not ready: ${JSON.stringify(await cacheState(page))}`);
}

// Layout rules: no sideways scroll, tap targets of 44px, text of 16px (notes 12px).
const layout = (page) => page.evaluate(() => {
  const visible = (e) => { const r = e.getBoundingClientRect(); return (r.width || r.height) && getComputedStyle(e).visibility !== "hidden"; };
  const problems = [];
  if (document.documentElement.scrollWidth > innerWidth) problems.push(`sideways scroll ${document.documentElement.scrollWidth}>${innerWidth}`);
  for (const e of document.querySelectorAll("button, a, label.tick, summary")) {
    if (visible(e) && e.getBoundingClientRect().height < 43.5) problems.push(`tap ${e.textContent.trim().slice(0, 24)} ${e.getBoundingClientRect().height}`);
  }
  const note = ".small, .note, .name, .ok, .none, .found, .mask, code";
  for (const e of document.querySelectorAll("body *")) {
    const own = [...e.childNodes].some((n) => n.nodeType === 3 && n.textContent.trim());
    if (!own || !visible(e) || e.closest("progress, noscript, script, style")) continue;
    const size = parseFloat(getComputedStyle(e).fontSize);
    if (size < (e.matches(note) ? 12 : 16)) problems.push(`text ${size}px ${e.textContent.trim().slice(0, 24)}`);
  }
  return problems;
});

const browser = await chromium.launch();

// One session: first load, parity, offline, storage.
const { server: serverA, port } = await serve(distA);
const origin = `http://127.0.0.1:${port}`;
const ctx = await browser.newContext({ viewport: { width: 390, height: 844 } });
const page = await ctx.newPage();
const requests = [];
const downloads = [];
ctx.on("request", (r) => requests.push(r.url()));
page.on("download", (d) => downloads.push(d.url()));
let firstSample = "";

await check("a. first load: every request goes to the test origin", async () => {
  await page.goto(origin);
  await sample(page);
  firstSample = await reportHtml(page);
  const foreign = requests.filter((u) => !/^(blob:|data:)/.test(u) && new URL(u).origin !== origin);
  console.log("   requests:", [...new Set(requests.map((u) => u.replace(origin, "")))].join(" "));
  assert(foreign.length === 0, `foreign requests: ${foreign.join(" ")}`);
  assert(requests.some((u) => u.endsWith("/py/pyodide.asm.wasm")), "the runtime did not load");
});

await check("b. the report equals the command line page (run date line removed)", async () => {
  await pick(page);
  assert((await reportHtml(page)) === await windowOf(browser, nativeReport()), "report differs from `fuck audit --html`");
});

await check("b2. the report shows on the page: no frame, no blob address, no download, and its tabs work", async () => {
  const shown = await reportShown(page);
  assert(page.frames().length === 1 && downloads.length === 0 && !requests.some((u) => u.startsWith("blob:")),
    `${page.frames().length} frames, downloads: ${downloads}`);
  await shown.locator(".side").getByText("Fixed", { exact: true }).click();
  await shown.locator("#fixed").waitFor({ state: "visible", timeout: 5000 });
  assert(!(await shown.locator("#numbers").isVisible()), "the numbers panel stayed open");
  await page.keyboard.press("ArrowRight");
  await shown.locator("#variable").waitFor({ state: "visible", timeout: 5000 });
  await shown.locator(".side").getByText("Numbers", { exact: true }).click();
  await shown.locator(".tile.check").click();
  await shown.locator("#logs").waitFor({ state: "visible", timeout: 5000 });
});

await check("h. nothing is stored: no localStorage, sessionStorage, IndexedDB or cookie", async () => {
  const stored = await page.evaluate(async () => ({
    local: localStorage.length, session: sessionStorage.length, cookie: document.cookie,
    idb: (await indexedDB.databases()).map((d) => d.name),
  }));
  assert(stored.local === 0 && stored.session === 0 && stored.cookie === "" && stored.idb.length === 0, JSON.stringify(stored));
  assert((await ctx.cookies()).length === 0, "the context holds cookies");
});

await check("g. the CSP blocks a fetch to another origin", async () => {
  const out = await page.evaluate(() => new Promise((done) => {
    document.addEventListener("securitypolicyviolation", (e) => done(`violation ${e.violatedDirective}`));
    fetch("https://example.com/").then(() => done("allowed"), () => setTimeout(() => done("failed with no violation"), 1500));
  }));
  assert(out === "violation connect-src", out);
});

await check("c. offline: reload and run the sample again, same report", async () => {
  await waitCache(page, (c) => Object.keys(c).length === 1 && Object.values(c)[0] === PRECACHE.length);
  await ctx.setOffline(true);
  await page.reload();
  await open(page, "#v-first");
  const seen = page.evaluate(() => new Promise((done) => {  // The page may show no loading view at all by now.
    const note = document.querySelector("#w-note");
    new MutationObserver(() => note.textContent && done(note.textContent)).observe(note, { childList: true });
    addEventListener("click", () => setTimeout(() => done(""), 3000), { once: true });
  }));
  await sample(page);
  const again = await reportHtml(page);
  assert((await seen) === "", "a later visit shows the note of the first one");
  await ctx.setOffline(false);
  assert((await page.locator("#net-status").textContent()) === "", "a notice shows although the worker works");
  assert(again === firstSample, "the offline report differs");
});
await ctx.close();

// Test hook: keep the Pyodide handle so that a check can read the in-memory file system.
const HOOK = () => {
  // A capture listener runs before the page's own load handler, so the wrapper is in place when the page calls.
  document.addEventListener("load", (event) => {
    if (event.target.tagName !== "SCRIPT" || typeof window.loadPyodide !== "function" || window.loadPyodide.wrapped) return;
    const real = window.loadPyodide;
    window.loadPyodide = Object.assign(async (...a) => { const py = await real(...a); window.__py = py; return py; }, { wrapped: true });
  }, true);
};
async function session({ dist = distA, sw = false, hook = false, ...options } = {}) {
  const { server, port: p } = await serve(dist);
  const c = await browser.newContext({ viewport: { width: 390, height: 844 }, serviceWorkers: sw ? "allow" : "block", ...options });
  if (hook) await c.addInitScript(HOOK);
  const pg = await c.newPage();
  const base = `http://127.0.0.1:${p}`;
  await pg.goto(base);
  return { pg, c, server, port: p, base, done: async () => { await c.close(); await stop(server); } };
}
const pyBuild = (pg) => pg.evaluate(() => window.__py.runPython("open('/app/BUILD').read()"));
const fuckCaches = (c) => Object.keys(c).filter((k) => k.startsWith("fuck-pwa-")).sort().join();

await check("d. a new build replaces the old cache after the old tabs close; another site's cache stays", async () => {
  await stop(serverA);
  const a = await serve(distA, 0);
  const base = `http://127.0.0.1:${a.port}`;
  const c2 = await browser.newContext();
  const p2 = await c2.newPage();
  await p2.goto(base);
  await sample(p2);
  await waitCache(p2, (c) => fuckCaches(c) === "fuck-pwa-aaaaaaa" && c["fuck-pwa-aaaaaaa"] === PRECACHE.length);
  await p2.evaluate(() => caches.open("other-site-v1").then((c) => c.put("/only-other.txt", new Response("x"))));
  await stop(a.server);
  const b = await serve(distB, a.port);
  const p3 = await c2.newPage();
  await p3.goto(base);
  await waitCache(p3, (c) => c["fuck-pwa-bbbbbbb"] === PRECACHE.length);
  assert(fuckCaches(await cacheState(p3)) === "fuck-pwa-aaaaaaa,fuck-pwa-bbbbbbb", "the old cache went while a tab was open");
  await p2.close();
  await p3.close();
  const end = Date.now() + 60000;
  let keys = "";
  while (Date.now() < end && keys !== "fuck-pwa-bbbbbbb,other-site-v1") {
    for (const w of c2.serviceWorkers()) keys = await w.evaluate(() => caches.keys()).then((k) => k.sort().join(), () => keys);
    await new Promise((r) => setTimeout(r, 300));
  }
  assert(keys === "fuck-pwa-bbbbbbb,other-site-v1", `caches after activation: ${keys}`);
  const p4 = await c2.newPage();
  await p4.goto(base);
  assert((await p4.locator("#build").textContent()) === "bbbbbbb", "the new build did not show");
  await c2.close();
  await stop(b.server);
});

// Layout and states at two widths.
async function walk(width, scheme) {
  const { pg, c, base, done } = await session({ viewport: { width, height: 760 }, colorScheme: scheme });
  await c.route("**/pyodide.asm.wasm", async (route) => { await new Promise((r) => setTimeout(r, 2500)); await route.continue(); });
  const found = {};
  const shot = (name) => SHOTS && width === 390 ? pg.screenshot({ path: path.join(SHOTS, `${name}-${scheme}.png`), fullPage: true }) : null;
  const here = async (state) => { found[state] = await layout(pg); await shot(state); };
  await here("first");
  await pg.getByRole("button", { name: "How do I get my exports?" }).click();
  await open(pg, "#v-guide");
  for (const box of await pg.locator("#g-ticks input").all()) await box.check();
  await pg.locator("#g-cards .tap").nth(3).click();
  await here("guide");
  await button(pg, "guide", "Back").click();
  await pg.getByRole("button", { name: "Try sample data" }).click();
  await open(pg, "#v-working");
  assert((await pg.locator("#t-working").textContent()) === "Loading the report engine", "no loading label");
  assert((await pg.locator("#w-note").textContent()).startsWith("The first visit takes longer."), "no note on the first load");
  await here("working");
  await reportShown(pg);
  await here("sample");
  await pick(pg);
  await here("report");
  await button(pg, "report", "Your files (7)").click();
  await here("files");
  await button(pg, "files", "How do I get my exports?").click();
  await open(pg, "#v-guide");
  await pg.locator("#g-cards .tap").nth(0).click();
  await here("guide-with-files");
  await pg.goto(`${base}/impressum.html`);
  await here("legal");
  await done();
  return found;
}
for (const width of [320, 390]) {
  await check(`e. ${width}px: five states reachable, no sideways scroll, 44px taps, readable text`, async () => {
    const found = await walk(width, "light");
    const bad = Object.entries(found).flatMap(([state, list]) => list.map((p) => `${state}: ${p}`));
    assert(bad.length === 0, bad.slice(0, 6).join(" | "));
  });
}
if (SHOTS) await walk(390, "dark");  // Check e took the light ones.

await check("f. an unrecognised file shows its message and a masked format report", async () => {
  const { pg, c, base, done } = await session();
  await c.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  const file = path.join(tmp, "mystery.csv");
  fs.writeFileSync(file, "Foo,Bar,Baz\nsecretvalue,12345,anothersecret\n");
  await pg.setInputFiles("#picker", file);
  await open(pg, "#v-files");
  await pg.waitForSelector(".row.bad");
  const row = pg.locator(".row.bad");
  assert((await row.textContent()).includes("mystery.csv has no known export format."), "the message is missing");
  const mask = await row.locator("pre.mask").textContent();
  assert(!/secretvalue|12345|anothersecret/.test(mask), `the report shows a value: ${mask}`);
  assert(/^[a9,]+$/.test(mask.split("\n")[1]), `the data line is not masked: ${mask}`);
  assert((await row.textContent()).includes("Read it before you share it."), "the row text is not the new text");
  assert((await row.getByRole("link", { name: "Report by email" }).getAttribute("href")).match(/^mailto:[^?]+@[^?]+\?subject=/), "no mail link");
  assert(await button(pg, "files", "Create report").isDisabled(), "Create report is enabled with a bad file");
  await row.getByRole("button", { name: "Copy format report" }).click();
  await pg.waitForFunction(() => document.querySelector(".row.bad [role=status]").textContent === "Copied.");
  assert((await pg.evaluate(() => navigator.clipboard.readText())) === mask, "the clipboard text differs");
  const href = await row.getByRole("link", { name: "Report a problem" }).getAttribute("href");
  assert(href.includes("/issues/new?template=missing-bank.yml") && !/secret|12345/.test(href), href);
  assert((await row.getByRole("link", { name: "Report a problem" }).getAttribute("rel")) === "noopener", "rel is not noopener");
  await row.getByRole("button", { name: /^Remove/ }).click();
  assert((await pg.locator(".row").count()) === 0, "the row stayed after Remove");
  await done();
});

await check("i. the install hint shows once on iOS after a report and one dismissal ends it", async () => {
  const { pg, done } = await session({ hasTouch: true, isMobile: true,
    userAgent: "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1" });
  await sample(pg);
  const hint = pg.locator("#r-install");
  await hint.waitFor({ state: "visible" });
  assert((await hint.textContent()).includes("To keep this page: tap Share, then Add to Home Screen."), "hint text");
  await hint.getByRole("button", { name: "Dismiss" }).click();
  assert(!(await hint.isVisible()), "the hint stayed");
  await button(pg, "report", "New report").click();
  await sample(pg);
  assert(!(await hint.isVisible()), "the hint came back");
  await done();
});

await check("j. Share as text falls back to the clipboard", async () => {
  const { pg, c, base, done } = await session();
  await c.grantPermissions(["clipboard-read", "clipboard-write"], { origin: base });
  await pg.evaluate(() => { Object.defineProperty(navigator, "share", { value: undefined }); });
  await pick(pg);
  await button(pg, "report", "Share as text").click();
  await pg.waitForFunction(() => document.querySelector("#r-status").textContent.startsWith("Copied"));
  assert((await pg.evaluate(() => navigator.clipboard.readText())).includes("audit one-pager"), "the clipboard lacks the report text");
  await done();
});

await check("k. picked files tick only their own banks and cards use short names", async () => {
  const t = await session();
  await pick(t.pg);
  await button(t.pg, "report", "Your files (7)").click();
  await button(t.pg, "files", "How do I get my exports?").click();
  await open(t.pg, "#v-guide");
  const ticks = await t.pg.locator("#g-ticks input").evaluateAll((boxes) => boxes.map((b) => `${b.id}:${b.checked}`));
  assert(ticks.join() === "tick-revolut:true,tick-camt:true,tick-tr:true,tick-paypal:true,tick-dkb:false,tick-n26:false", ticks.join());
  const warn = await t.pg.locator("#g-warn").textContent();
  assert(!/DKB|N26/.test(warn), `warning: ${warn}`);
  const found = await t.pg.locator("#g-cards .found").allTextContents();
  assert(found.some((f) => f.startsWith("Your bank (camt XML), 2026-01-05")) && !found.some((f) => f.includes("ISO 20022")), found.join(" | "));
  await t.done();
});

await check("l. a failed worker install shows the notice and the page works online", async () => {
  const t = await session({ sw: true });
  t.server.failPath = "/icon-512.png";
  assert((await t.pg.locator("#net-status").textContent()) === "", "a notice showed too early");
  await sample(t.pg);
  await t.pg.waitForFunction(() => document.querySelector("#net-status").textContent.length > 0, null, { timeout: 30000 });
  assert((await t.pg.locator("#net-status").textContent()) === "This page needs a network connection. Offline use is not ready.", "wrong notice");
  await t.done();
});

await check("m. the worker answers from its own cache only", async () => {
  const t = await session({ sw: true });
  await sample(t.pg);
  await waitCache(t.pg, (c) => Object.values(c).includes(PRECACHE.length));
  await t.pg.evaluate(() => caches.open("other-site-v1").then((c) => c.put("/only-other.txt", new Response("from another site"))));
  await t.pg.reload();
  await t.pg.waitForFunction(() => navigator.serviceWorker.controller);
  const got = await t.pg.evaluate(() => fetch("/only-other.txt").then((r) => `${r.status} ${r.ok}`));
  assert(got === "404 false", `the worker served another site's cache: ${got}`);
  await t.done();
});

await check("n. a tab on build 1 never mixes builds after build 2 is deployed (worker in control)", async () => {
  const a = await serve(distA);
  const base = `http://127.0.0.1:${a.port}`;
  const c = await browser.newContext({ serviceWorkers: "allow" });
  await c.addInitScript(HOOK);
  const first = await c.newPage();
  await first.goto(base);
  await sample(first);
  await waitCache(first, (k) => k["fuck-pwa-aaaaaaa"] === PRECACHE.length);
  await first.close();
  const tab = await c.newPage();
  await tab.goto(base);
  await tab.waitForFunction(() => navigator.serviceWorker.controller);
  let navigations = 0;
  tab.on("domcontentloaded", () => { navigations += 1; });
  await stop(a.server);
  const b = await serve(distB, a.port);
  const other = await c.newPage();
  await other.goto(base);
  await waitCache(other, (k) => k["fuck-pwa-bbbbbbb"] === PRECACHE.length);
  await sample(tab);
  assert((await pyBuild(tab)) === "aaaaaaa", "the tab runs files of another build");
  assert((await tab.locator("#build").textContent()) === "aaaaaaa", "the page changed build");
  assert(navigations === 0, "the tab reloaded");
  assert(Object.keys(await cacheState(tab)).includes("fuck-pwa-aaaaaaa"), "the old cache went while the tab was open");
  await c.close();
  await stop(b.server);
});

await check("o. a tab with no worker that meets a new build loads the new page", async () => {
  const t = await session({ hook: true });
  await stop(t.server);
  const b = await serve(distB, t.port);
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await t.pg.waitForFunction(() => document.body.dataset.build === "bbbbbbb", null, { timeout: WAIT });
  await open(t.pg, "#v-first");
  await sample(t.pg);
  assert((await pyBuild(t.pg)) === "bbbbbbb", "the files are not of build 2");
  await t.c.close();
  await stop(b.server);
});

await check("y. a page with a bundle of another build reloads once, then says so", async () => {
  const mixed = path.join(tmp, "mixed");
  fs.cpSync(distB, mixed, { recursive: true });
  fs.copyFileSync(path.join(distA, "app.zip"), path.join(mixed, "app.zip"));
  const t = await session({ dist: mixed });
  let navigations = 0;
  t.pg.on("domcontentloaded", () => { navigations += 1; });
  const again = t.pg.getByRole("button", { name: "Try sample data" });
  await again.click();
  await t.pg.waitForURL(/\?b=bbbbbbb$/, { timeout: 60000 });
  await open(t.pg, "#v-first");
  await again.click();
  await t.pg.waitForFunction(() => document.querySelector("#net-status").textContent.startsWith("A newer version is being published."), null, { timeout: 60000 });
  await t.pg.waitForTimeout(1500);
  assert(navigations === 1, `${navigations} navigations after the first load`);
  assert((await t.pg.locator("#net-status").textContent()) === "A newer version is being published. Try again in a few minutes.", "wrong message");
  await t.done();
});

await check("z. the worker refuses a cached bundle that does not match its build stamp", async () => {
  const bad = path.join(tmp, "badpair");
  fs.cpSync(distA, bad, { recursive: true });
  fs.copyFileSync(path.join(distB, "app.zip"), path.join(bad, "app.zip"));
  const t = await session({ dist: bad, sw: true });
  await t.pg.evaluate(() => navigator.serviceWorker.register("sw.js"));
  await t.pg.waitForTimeout(4000);
  const keys = await t.pg.evaluate(() => caches.keys());
  assert(!keys.some((k) => k.startsWith("fuck-pwa-")), `a cache stayed: ${keys}`);
  await t.done();
});

function makeZip(file, script) {
  execFileSync("python3", ["-c", script, file, path.join(ROOT, "tests", "fixtures", "paypal_activity.csv")], { stdio: "pipe" });
  return file;
}

await check("p. one unreadable file stops only itself and shows no Python text", async () => {
  const bad = makeZip(path.join(tmp, "bad.zip"), `
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED)
z.writestr("a.csv", "x,y\\n" * 4000)
z.close()
data = bytearray(open(sys.argv[1], "rb").read())
for i in range(40, 60):
    data[i] ^= 0xFF
open(sys.argv[1], "wb").write(data)
`);
  const t = await session();
  await t.pg.setInputFiles("#picker", [bad, path.join(ROOT, "tests", "fixtures", "paypal_activity.csv")]);
  await open(t.pg, "#v-files");
  await t.pg.waitForSelector(".row.bad");
  const rows = await t.pg.locator("#f-rows .row").allTextContents();
  assert(rows.length === 2, `${rows.length} rows`);
  assert(rows.some((r) => r.includes("bad.zip cannot be read.")) && rows.some((r) => r.includes("PayPal")), rows.join(" | "));
  assert(!/Traceback|Error|zlib|File "/.test(await t.pg.locator("main").textContent()), "Python text on the page");
  assert(await t.pg.locator(".row.bad").getByRole("link", { name: "Report a problem" }).isVisible(), "no report link");
  await t.done();
});

await check("q. an oversize ZIP member is skipped without unpacking and named", async () => {
  const zip = makeZip(path.join(tmp, "big.zip"), `
import sys, zipfile
z = zipfile.ZipFile(sys.argv[1], "w", zipfile.ZIP_DEFLATED)
z.writestr("big.csv", b"0" * (64 * 1024 * 1024 + 1))
z.write(sys.argv[2], "paypal.csv")
z.close()
`);
  const t = await session();
  await t.pg.setInputFiles("#picker", zip);
  await open(t.pg, "#v-files");
  const rows = (await t.pg.locator("#f-rows .row").allTextContents()).join(" | ");
  assert(rows.includes("big.csv is too large and was skipped.") && rows.includes("PayPal"), rows);
  await t.done();
});

await check("r. on a phone the tabs stay in reach on a long tab, and a new tab starts at its top", async () => {
  const t = await session();
  const shown = await pick(t.pg);
  await shown.locator(".side").getByText("Logs", { exact: true }).click();
  await shown.locator("#logs").waitFor({ state: "visible" });
  await t.pg.evaluate(() => window.scrollTo(0, 700));
  const side = await shown.locator(".side").boundingBox();
  assert(Math.abs(side.y) < 1, `the tabs sit at ${side.y}px`);
  await shown.locator(".side").getByText("Fixed", { exact: true }).click();
  const top = (await shown.boundingBox()).y;
  assert(top > -1, `the new tab starts at ${top}px`);
  await t.done();
});

await check("aa. Back goes to the view before, and a changed file set gets a new report", async () => {
  const t = await session();
  await sample(t.pg);
  await t.pg.goBack();
  await open(t.pg, "#v-first");
  await t.pg.goForward();
  await reportShown(t.pg);
  await pick(t.pg, "paypal_activity.csv", "tr_transaktionsexport.csv");
  assert(!(await t.pg.getByText("This is sample data.").isVisible()), "the sample banner stayed");
  const both = await reportHtml(t.pg);
  assert(both.includes("2 files "), "the sample files stayed in the report");
  await button(t.pg, "report", "Your files (2)").click();
  await t.pg.locator("#f-rows .rm").first().click();
  await t.pg.goBack();
  await reportShown(t.pg);
  assert((await reportHtml(t.pg)).includes("1 file "), "Back shows the old report");
  await button(t.pg, "report", "New report").click();
  await t.pg.goBack();
  await open(t.pg, "#v-first");
  await t.done();
});

await check("bb. one unreadable file does not block the others, and the report names it", async () => {
  const bad = path.join(tmp, "notes.csv");
  fs.writeFileSync(bad, "Foo,Bar\n1,2\n");
  const t = await session();
  await t.pg.setInputFiles("#picker", [bad, fixture("paypal_activity.csv")]);
  await open(t.pg, "#v-files");
  await button(t.pg, "files", "Create report without 1 file").click();
  await reportShown(t.pg);
  assert((await t.pg.locator("#r-warn").textContent()).includes("notes.csv is not in this report."), "the report does not name the file");
  await t.done();
});

await check("cc. a file dropped on the page makes a report", async () => {
  const t = await session();
  const data = await t.pg.evaluateHandle((text) => {
    const d = new DataTransfer();
    d.items.add(new File([text], "paypal.csv"));
    return d;
  }, fs.readFileSync(fixture("paypal_activity.csv"), "utf8"));
  await t.pg.dispatchEvent("main", "drop", { dataTransfer: data });
  await reportShown(t.pg);
  assert((await reportHtml(t.pg)).includes("1 file "), "no report of the dropped file");
  await t.done();
});

await check("ee. a file dropped while the sample loads waits its turn and replaces the sample", async () => {
  const t = await session();
  await t.pg.getByRole("button", { name: "Try sample data" }).click();
  await open(t.pg, "#v-working");
  await t.pg.evaluate((text) => {
    const d = new DataTransfer();
    d.items.add(new File([text], "paypal.csv"));
    document.dispatchEvent(new DragEvent("drop", { dataTransfer: d, cancelable: true }));
  }, fs.readFileSync(fixture("paypal_activity.csv"), "utf8"));
  await button(t.pg, "report", "Your files (1)").waitFor({ timeout: WAIT });
  assert((await reportHtml(t.pg)).includes("1 file "), "the sample is still in the report");
  await t.done();
});

await check("ff. the ticks of the guide warn about own files only, and a removed file keeps the tick", async () => {
  const t = await session();
  const tick = async (name) => {
    await t.pg.getByRole("button", { name: "How do I get my exports?" }).click();
    await t.pg.getByLabel(name, { exact: true }).check();
  };
  await tick("PayPal");
  await button(t.pg, "guide", "Back").click();
  await sample(t.pg);
  await t.pg.goBack();
  await tick("N26");
  await button(t.pg, "guide", "Back").click();
  await sample(t.pg);
  assert((await t.pg.locator("#r-warn").textContent()) === "", "the sample shows a warning about own banks");
  await pick(t.pg, "paypal_activity.csv", "tr_transaktionsexport.csv");
  await button(t.pg, "report", "Your files (2)").click();
  for (let n = 0; n < 2; n++) await t.pg.locator("#f-rows .rm").first().click();
  await t.pg.locator("#v-files").getByRole("button", { name: "How do I get my exports?" }).click();
  const ticks = await t.pg.locator("#g-ticks input:checked").evaluateAll((boxes) => boxes.map((b) => b.id).join());
  assert(ticks === "tick-paypal,tick-n26", `ticks after Remove: ${ticks}`);
  await t.done();
});

await check("gg. Back leaves the file list when the changed files make no report", async () => {
  const empty = path.join(tmp, "header-only.csv");
  fs.writeFileSync(empty, fs.readFileSync(fixture("revolut_eur.csv"), "utf8").split("\n")[0] + "\n");
  const t = await session();
  await t.pg.setInputFiles("#picker", [fixture("paypal_activity.csv"), empty]);
  await reportShown(t.pg);
  await button(t.pg, "report", "Your files (2)").click();
  await t.pg.getByRole("button", { name: "Remove paypal_activity.csv" }).click();
  await t.pg.goBack();
  await t.pg.locator("#fail").getByText("No transactions found").waitFor();
  await t.pg.goBack();
  await open(t.pg, "#v-first");
  await t.done();
});

await check("dd. the engine starts to load while the person picks files", async () => {
  const t = await session();
  const loads = t.pg.waitForRequest((r) => r.url().endsWith("/py/pyodide.asm.wasm"), { timeout: 20000 });
  const chooser = t.pg.waitForEvent("filechooser");
  await t.pg.getByRole("button", { name: "Choose files" }).click();
  await chooser;
  await loads;
  assert(await t.pg.locator("#v-first").isVisible(), "the page left the first view before a file was picked");
  await t.done();
});

await check("s. the footer holds a mail link with the contact address, the build and the warning", async () => {
  const t = await session();
  const href = await t.pg.locator("#mail-link").getAttribute("href");
  assert(/^mailto:[^?]+@[^?]+\?subject=/.test(href) && href.includes("aaaaaaa") && href.includes("Never%20send%20real%20bank%20data.%20Use%20the%20format%20report."), href);
  const issue = await t.pg.locator("#report-link").getAttribute("href");
  assert(issue.endsWith("/issues/new?template=problem.yml&build=aaaaaaa"), issue);
  await t.done();
});

await check("t. Remove moves focus to the next row, then to the heading", async () => {
  const t = await session();
  await pick(t.pg, "paypal_activity.csv", "tr_transaktionsexport.csv");
  await button(t.pg, "report", "Your files (2)").click();
  await t.pg.locator("#f-rows .rm").first().click();
  assert((await t.pg.evaluate(() => document.activeElement.closest("li").textContent)).includes("Trade Republic"), "focus is not on the next row");
  await t.pg.locator("#f-rows .rm").first().click();
  assert((await t.pg.evaluate(() => document.activeElement.id)) === "t-files", "focus is not on the heading");
  await t.done();
});

await check("u. New report drops the picked files from the in-memory file system", async () => {
  const t = await session({ hook: true });
  await pick(t.pg);
  const list = () => t.pg.evaluate(() => window.__py.FS.readdir("/in").filter((n) => n !== "." && n !== ".."));
  assert((await list()).length > 0, "no file was in memory before");
  await button(t.pg, "report", "New report").click();
  assert((await list()).length === 0, "files stayed in memory");
  await t.done();
});

await check("v. a file with no rows says so once", async () => {
  const empty = path.join(tmp, "empty.csv");
  fs.writeFileSync(empty, fs.readFileSync(path.join(ROOT, "tests", "fixtures", "revolut_eur.csv"), "utf8").split("\n")[0] + "\n");
  const t = await session();
  await t.pg.setInputFiles("#picker", empty);
  await open(t.pg, "#v-files");
  const text = await t.pg.locator("#f-rows .row").first().textContent();
  assert(text.includes("Revolut, no rows") && !text.includes("0 rows"), text);
  await t.done();
});

await check("w. the German pages say Zurück zur Seite and make no claim for the owner", async () => {
  const t = await session();
  for (const page of ["impressum.html", "datenschutz.html"]) {
    await t.pg.goto(`${t.base}/${page}`);
    const text = await t.pg.locator("main").textContent();
    if (page === "datenschutz.html") {
      const heads = await t.pg.locator("main h2").allTextContents();
      assert(heads.join("|").includes("6. Kontakt per E-Mail und GitHub Issues|7. Ihre Rechte|8. Beschwerde"), heads.join("|"));
    }
    assert(text.includes("Zurück zur Seite") && !text.includes("[NAME]") && !text.includes("[ANSCHRIFT]") && !/nicht-kommerzielle|non-commercial/.test(text), `${page}: ${text.slice(0, 80)}`);
  }
  await t.done();
});

await check("x. the File added text reaches 4.5:1 in light and dark", async () => {
  const t = await session();
  await pick(t.pg);
  await button(t.pg, "report", "Your files (7)").click();
  await button(t.pg, "files", "How do I get my exports?").click();
  await open(t.pg, "#v-guide");
  const lum = (rgb) => {
    const [r, g, b] = rgb.match(/[\d.]+/g).slice(0, 3).map((v) => { const x = v / 255; return x <= 0.03928 ? x / 12.92 : ((x + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  for (const scheme of ["light", "dark"]) {
    await t.pg.emulateMedia({ colorScheme: scheme });
    const [fg, bg] = await t.pg.evaluate(() => [getComputedStyle(document.querySelector(".ok")).color, getComputedStyle(document.querySelector(".shell")).backgroundColor]);
    const [hi, lo] = [lum(fg), lum(bg)].sort((x, y) => y - x);
    assert((hi + 0.05) / (lo + 0.05) >= 4.5, `${scheme} contrast ${((hi + 0.05) / (lo + 0.05)).toFixed(2)}`);
  }
  await t.done();
});

await browser.close();
fs.rmSync(tmp, { recursive: true, force: true });
const failed = results.filter((ok) => !ok).length;
console.log(`${results.length - failed} passed, ${failed} failed`);
process.exit(failed ? 1 : 0);
