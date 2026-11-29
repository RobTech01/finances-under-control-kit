"use strict";
// Cache-first worker. The build writes the cache name and the file list.
// All sites of one account share this origin, so the worker touches only caches with its own prefix.
// One cache holds every file of one build. A new build uses a new name.
// A new worker waits until every tab of the old build is closed.
// So one tab never mixes files of two builds.
const PREFIX = "fuck-pwa-";
const BUILD = "__BUILD__";
const CACHE = PREFIX + BUILD;
const PRECACHE = [/*PRECACHE*/];

// build.txt holds the commit and the sha256 of app.zip. A stale pair from a cache or a CDN fails the install.
async function verifyPair(cache) {
  const stamp = await cache.match("build.txt").then((r) => r.text());
  const bundle = await cache.match("app.zip").then((r) => r.arrayBuffer());
  const digest = [...new Uint8Array(await crypto.subtle.digest("SHA-256", bundle))]
    .map((b) => b.toString(16).padStart(2, "0")).join("");
  if (stamp.trim() !== `${BUILD} ${digest}`) throw new Error("The cached files are not of one build.");
}

self.addEventListener("install", (event) => {
  // "no-cache" asks the server whether a file changed. An unchanged file costs no download.
  const requests = PRECACHE.map((url) => new Request(url, { cache: "no-cache" }));
  event.waitUntil(caches.open(CACHE).then(async (cache) => {
    try {
      await cache.addAll(requests);
      await verifyPair(cache);
    } catch (error) {
      await caches.delete(CACHE);  // Never keep a half cache under this name.
      throw error;
    }
  }));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((key) => key.startsWith(PREFIX) && key !== CACHE).map((key) => caches.delete(key)))));
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") return;
  // Ask the current cache only. Another site's cache must never answer.
  event.respondWith(
    caches.open(CACHE).then((cache) => cache.match(event.request)).then((hit) => hit || fetch(event.request)));
});
