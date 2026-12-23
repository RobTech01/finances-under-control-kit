"use strict";
// Cache-first worker. The build writes the cache name and the file list.
// All sites of one account share this origin, so the worker touches only caches with its own prefix.
// One cache holds every file of one build. A new build uses a new name.
// A new worker waits until a page that nobody has used yet asks it to take over. That page then reloads.
// So a page in use keeps the files of its build, and a returning visitor gets the new build at once.
const PREFIX = "fuck-page-";
const OLD_PREFIX = "fuck-pwa-";  // Pages with these caches (before 2026-12-23) cannot ask, so the worker takes over at once.
const BUILD = "__BUILD__";
const CACHE = PREFIX + BUILD;
const PRECACHE = [/*PRECACHE*/];

// build.txt holds the commit and the sha256 of app.zip. A stale file from a cache or a CDN fails the install.
async function verifyBuild(cache) {
  const stamp = await cache.match("build.txt").then((r) => r.text());
  const bundle = await cache.match("app.zip").then((r) => r.arrayBuffer());
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bundle))]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
  const page = await cache.match("./").then((r) => r.text());
  if (stamp.trim() !== `${BUILD} ${digest}` || !page.includes(`data-build="${BUILD}"`)) throw new Error("The cached files are not of one build.");
}

self.addEventListener("install", (event) => {
  // "no-cache" asks the server whether a file changed. An unchanged file costs no download.
  const requests = PRECACHE.map((url) => new Request(url, { cache: "no-cache" }));
  event.waitUntil(caches.open(CACHE).then(async (cache) => {
    try {
      await cache.addAll(requests);
      await verifyBuild(cache);
      if ((await caches.keys()).some((key) => key.startsWith(OLD_PREFIX))) await self.skipWaiting();
    } catch (error) {
      await caches.delete(CACHE);  // Never keep a half cache under this name.
      throw error;
    }
  }));
});

self.addEventListener("message", (event) => {
  if (event.data === "take over") self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  const old = (key) => (key.startsWith(PREFIX) && key !== CACHE) || key.startsWith(OLD_PREFIX);
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter(old).map((key) => caches.delete(key)))));
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  // Ask the current cache only. Another site's cache must never answer.
  // A page address may carry ?b=, which names no other file.
  const options = { ignoreSearch: event.request.mode === "navigate" };
  event.respondWith(
    caches.open(CACHE).then((cache) => cache.match(event.request, options)).then((hit) => hit || fetch(event.request)));
});
