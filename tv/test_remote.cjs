// Run with Node 20+ and Playwright installed: node --test tv/test_remote.cjs
// All requests and events are intercepted in a temporary browser context.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright");

const origin = "http://tv.test:8090";
const headers = {
  "Referrer-Policy": "no-referrer",
  "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self' ws://tv.test:8090; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
};
const song = { songId: "s1", title: "Тёмно-синее", artist: "Группа", format: "kyo", durationMs: 155000, available: true, hasVocals: true };

async function setup(t, locale = "ru", width = 390) {
  const browser = await chromium.launch({ channel: process.env.BROWSER_CHANNEL || "chrome" });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width, height: 820 }, isMobile: true, hasTouch: true, locale });
  page.setDefaultTimeout(5000);
  const items = [song, ...Array.from({ length: 60 }, (_, i) =>
    ({ ...song, title: "Трек " + i, songId: "mp" + i, format: "mp4", hasVocals: false }))];
  const state = {
    requests: [], commands: [], errors: [], items,
    queue: { catalogRevision: "r1", inviteRevision: 1, queueVersion: 0, current: null, status: "idle", waiting: [], sourceOnline: true }
  };
  page.on("pageerror", e => state.errors.push(e.message));
  page.on("console", msg => {
    if (msg.type() !== "error" || msg.text().includes("status of")) return;
    if (state.lose && msg.text().includes("net::ERR_FAILED")) return; // Simulated lost response.
    state.errors.push(msg.text());
  });
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    assert.equal(url.origin, origin);
    assert.equal(url.search + url.hash, "");
    if (["/", "/app.js", "/app.css"].includes(url.pathname)) {
      return route.fulfill({ path: path.join(__dirname, "app/src/main/assets/remote", url.pathname === "/" ? "index.html" : url.pathname), headers });
    }
    const api = url.pathname.slice("/guest/v1/".length);
    state.requests.push(api);
    const head = await req.allHeaders();
    if (req.method() === "POST") {
      assert.equal(head.origin, origin);
      assert.equal(head["content-type"], "application/json");
      assert.equal(head["x-kyo-client"], "web");
    }
    if (api === "join") {
      const body = req.postDataJSON();
      state.join = body;
      if (body.invite !== "test" && body.code !== "012345") return route.fulfill({ status: 401, json: { error: "invalid_invite" } });
      return route.fulfill({ json: { name: (body.name || "Гость") + " · 1", token: "secret" } });
    }
    assert.equal(head.authorization, "Bearer secret");
    if (state.revoked) return route.fulfill({ status: 401, json: { error: "unauthorized" } });
    if (api === "queue") return route.fulfill({ json: state.queue });
    if (api === "songs") return route.fulfill({ json: { items, catalogRevision: state.queue.catalogRevision } });
    if (api === "invite") {
      assert.equal(head["x-kyo-language"], undefined);
      if (state.closed) return route.fulfill({ status: 403, json: { error: "forbidden" } });
      return route.fulfill({ json: {
        url: origin + "/#join=test", code: "012345", expiresIn: 1,
        qr: "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
      } });
    }
    if (api === "commands") {
      const body = req.postDataJSON();
      state.commands.push(body);
      if (body.action === "append") {
        const waitingForSource = !state.queue.sourceOnline;
        const entry = { ...items.find(s => s.songId === body.songId), entryId: "e1", name: "Гость", mine: true, waitingForSource };
        Object.assign(state.queue, { status: waitingForSource ? "waiting_source" : "playing", queueVersion: 1, current: entry });
        if (state.lose && state.commands.length === 1) return route.abort();
        return route.fulfill({ json: { requestId: body.requestId, queueVersion: 1, entryId: "e1", position: null, waitingForSource } });
      }
      state.queue.waiting.shift();
      state.queue.queueVersion++;
      return route.fulfill({ json: { queueVersion: state.queue.queueVersion } });
    }
    assert.equal(api, "leave");
    return route.fulfill({ json: {} });
  });
  await page.routeWebSocket("ws://tv.test:8090/guest/v1/events", socket => {
    state.socket = socket;
    socket.onMessage(token => { assert.equal(token, "secret"); socket.send("changed"); });
  });
  const show = selector => page.locator(selector).waitFor();
  const fill = (selector, text) => page.locator(selector).fill(text);
  const tap = selector => page.locator(selector).click();
  return { page, state, show, fill, tap };
}

test("QR login, local search and filters, live queue, own removal and session restoration", async t => {
  const { page, state, show, fill, tap } = await setup(t);
  await page.goto(origin + "/#join=test");
  await show("#join");
  assert.equal(await page.innerText("#connect"), "Подключиться");
  assert.equal(page.url(), origin + "/");
  assert.equal(await page.isVisible("#manual"), false);
  await fill("#nickname", "<img src=x>");
  await tap("#connect");
  await show("#results li:first-child");
  assert.deepEqual(state.join, { invite: "test", name: "<img src=x>" });
  assert.equal(await page.locator("#guest").innerText(), "<img src=x> · 1");
  assert.equal(await page.locator("#results li").count(), 30);
  await tap("#more");
  assert.equal(await page.locator("#results li").count(), 60);
  await fill("#query", "СИНЕЕ, темно групп");
  await show("#results li:only-child");
  await tap('[data-format="mp4"]');
  assert.equal(await page.locator("#results li").count(), 0);
  await tap('[data-format=""]');
  await tap("#vocals");
  await show("#results li:only-child");
  assert.deepEqual(state.requests, ["join", "queue", "songs"]);
  await tap("#results .action");
  await show("#results .mine");
  assert.equal(state.commands[0].songId, "s1");
  assert.equal(state.commands[0].catalogRevision, "r1");
  page.once("dialog", dialog => dialog.dismiss());
  await tap("#results .action");
  assert.equal(state.commands.length, 1);

  await page.locator("#query").focus();
  state.queue.catalogRevision = "r2";
  state.queue.queueVersion = 2;
  state.queue.waiting = [true, false].map((mine, i) => ({ ...song, name: "Guest", mine, entryId: "w" + i }));
  state.socket.send("changed");
  await page.waitForFunction(() => document.getElementById("count").textContent === "2");
  assert.equal(await page.evaluate(() => document.activeElement.id), "query");
  assert.equal(await page.inputValue("#query"), "СИНЕЕ, темно групп");
  assert.equal(await page.locator("#vocals").getAttribute("aria-pressed"), "true");
  await tap("#queueTab");
  assert.equal(await page.locator("#waiting .action:visible").count(), 1);
  await tap("#waiting .mine .action");
  await show("#waiting li:only-child");
  const { requestId, ...remove } = state.commands[1];
  assert.deepEqual(remove, { action: "remove", entryId: "w0", expectedVersion: 2 });
  await page.reload();
  await show("#results li:first-child");
  assert.equal(state.requests.filter(r => r === "join").length, 1);
  state.revoked = true;
  await state.socket.close();
  await show("#manual");
  assert.deepEqual(state.errors, []);
});

test("Manual login, invite sharing, closed invitations, reconnect and exact command retry", async t => {
  const { page, state, show, fill, tap } = await setup(t, "en", 320);
  await page.goto(origin);
  await fill("#code", "999999");
  await tap("#connect");
  await show("#issue:not(:empty)");
  await fill("#code", "012345");
  await tap("#connect");
  await show("#results li:first-child");
  assert.deepEqual(state.join, { code: "012345" });
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await tap("#share");
  await show("#pin");
  assert.equal(await page.innerText("#address"), origin + "/");
  assert.equal(await page.innerText("#pin"), "012345");
  state.closed = true;
  await page.getByText("Invites are off.", { exact: false }).waitFor();
  assert.equal(state.requests.filter(r => r === "invite").length, 2);
  state.closed = false;
  state.queue.inviteRevision = 2;
  state.socket.send("changed");
  await show("#pin");
  state.queue.inviteRevision = 0;
  state.socket.send("changed");
  await page.getByText("Invites are off.", { exact: false }).waitFor();
  assert.equal(await page.locator("#image").getAttribute("src"), null);
  await tap("#invitation button");
  assert.equal(await page.isVisible("#invitation"), false);

  state.lose = true;
  await tap("#results li:first-child .action");
  await show("#reconnecting");
  await page.locator("#results .mine .action:enabled").waitFor();
  assert.equal(state.commands.length, 2);
  assert.deepEqual(state.commands[0], state.commands[1]);
  page.once("dialog", dialog => dialog.accept());
  await tap("#leave");
  await show("#manual");
  assert.deepEqual(state.errors, []);
});

test("The same invitation follows the recipient's primary browser language", async t => {
  const { page, show } = await setup(t, "en-US");
  await page.addInitScript(() => Object.defineProperty(navigator, "languages", { value: ["en-US", "ru-RU"] }));
  await page.goto(origin + "/#join=test");
  await show("#join");
  assert.equal(await page.innerText("#connect"), "Join karaoke");
  assert.equal(await page.locator("html").getAttribute("lang"), "en");
});

test("Local search includes extra filename terms without displaying or sending them", async t => {
  const { page, state, show, fill, tap } = await setup(t);
  state.items[0] = { ...song, searchHints: "диск ежик" };
  state.items[1].searchHints = "диск ежик";
  await page.goto(origin + "/#join=test");
  await tap("#connect");
  await show("#results li:first-child");
  await fill("#query", "ДИСК_Ёж");
  await show("#results li:nth-child(2):last-child");
  assert.doesNotMatch(await page.innerText("#results"), /диск|ежик/i);
  await tap("#vocals");
  await show("#results li:only-child");
  assert.equal(await page.innerText("#results .title"), song.title);
  await tap("#vocals");
  await tap('[data-format="mp4"]');
  assert.equal(await page.innerText("#results .title"), "Трек 0");
  await tap('[data-format=""]');
  await fill("#query", "ГРУ, ТЕМНО-е\u0308ЖИ");
  await show("#results li:only-child");
  assert.equal(await page.innerText("#results .title"), song.title);
  assert.deepEqual(state.requests, ["join", "queue", "songs"]);
  await tap("#results .action");
  await show("#results .mine");
  const { requestId, ...body } = state.commands[0];
  assert.deepEqual(body, { action: "append", songId: song.songId, catalogRevision: "r1" });
  assert.deepEqual(state.errors, []);
});

test("PC outage keeps local search and requests available while the TV stays connected", async t => {
  const { page, state, show, fill, tap } = await setup(t, "ru-RU", 320);
  state.queue.sourceOnline = false;
  await page.goto(origin + "/#join=test");
  await tap("#connect");
  await show("#sourceOffline");
  assert.equal(await page.isVisible("#reconnecting"), false);
  await fill("#query", "темно");
  await show("#results li:only-child");
  await tap("#results .action");
  await show("#results .mine");
  assert.equal(await page.textContent("#status"), "Ожидание источника");
  assert.equal(await page.textContent("#toast"), "Ожидание источника");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 320);
  await tap("#queueTab");
  state.queue.status = "playing";
  state.queue.current.waitingForSource = false;
  state.queue.waiting = [true, false].map((mine, i) => ({
    ...state.items[i + 1], name: "Гость", mine, entryId: "w" + i, waitingForSource: true
  }));
  state.queue.queueVersion++;
  state.socket.send("changed");
  await show("#waiting li:nth-child(2)");
  assert.equal(await page.textContent("#status"), "Сейчас на ТВ");
  assert.equal(await page.locator("#waiting li").filter({ hasText: "Ожидание источника" }).count(), 2);
  await tap("#waiting .mine .action");
  await show("#waiting li:only-child");
  assert.equal(state.commands[1].action, "remove");
  state.queue.sourceOnline = true;
  state.queue.waiting[0].waitingForSource = false;
  state.queue.queueVersion++;
  state.socket.send("changed");
  await page.locator("#sourceOffline").waitFor({ state: "hidden" });
  assert.doesNotMatch(await page.innerText("#waiting"), /Ожидание источника/);
  await tap("#songsTab");
  assert.equal(await page.inputValue("#query"), "темно");
  assert.equal(state.requests.filter(r => r === "songs").length, 1);
  assert.equal(state.commands.length, 2);
  assert.deepEqual(state.errors, []);
});
