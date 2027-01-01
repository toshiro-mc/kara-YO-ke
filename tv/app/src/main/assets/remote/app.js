"use strict";

const $ = id => document.getElementById(id);
const russian = navigator.language.startsWith("ru");
const tr = (ru, en) => russian ? ru : en;
if (!russian) {
  document.documentElement.lang = "en";
  for (const el of document.querySelectorAll("[data-en]")) el.textContent = el.dataset.en;
}
$("nickname").placeholder = tr("Можно оставить пустым", "Optional");
$("query").placeholder = tr("Песня, исполнитель или файл", "Song, artist or filename");
$("query").setAttribute("aria-label", $("query").placeholder);

const prefix = "/guest/v1/";
let invite = new URLSearchParams(location.hash.slice(1)).get("join");
if (location.hash) history.replaceState(null, "", location.pathname);

// The participant and any in-flight command live for this tab only.
const storageKey = "kyo.remote";
let session = null;
try { session = JSON.parse(sessionStorage.getItem(storageKey)); } catch {}
function save() {
  try {
    if (session) sessionStorage.setItem(storageKey, JSON.stringify(session));
    else sessionStorage.removeItem(storageKey);
  } catch {} // Some private browsers only allow in-memory use.
}

const explanations = {
  invalid_invite: tr("Код неверный или устарел. Откройте QR на ТВ ещё раз.", "Wrong or expired code. Reopen the QR code on the TV."),
  code_locked: tr("Слишком много попыток. Обновите код на ТВ.", "Too many attempts. Refresh the code on the TV."),
  guests_full: tr("Уже подключено 10 телефонов.", "10 phones are already connected."),
  queue_full: tr("В очереди уже 100 песен.", "There are already 100 songs in the queue."),
  participant_limit: tr("В очереди уже 10 ваших песен.", "You already have 10 songs waiting."),
  command_limit: tr("Лимит команд исчерпан. Подключитесь заново.", "Command limit reached. Please join again."),
  rate_limited: tr("Слишком много запросов. Попробуйте чуть позже.", "Too many requests. Try again shortly."),
  unavailable: tr("Песня сейчас недоступна.", "This song is unavailable."),
  forbidden: tr("Можно убрать только свой заказ.", "You can only remove your own requests."),
  current: tr("Эта песня уже запускается.", "This song has already started."),
  stale_catalog: tr("Библиотека изменилась. Выберите песню ещё раз.", "The library changed. Select the song again.")
};

function explain(error) {
  if (explanations[error.code]) return explanations[error.code];
  if ([404, 409].includes(error.status)) {
    return tr("Очередь изменилась. Проверьте порядок и повторите.", "The queue changed. Check the order and try again.");
  }
  return error.status ? tr("ТВ отклонил запрос.", "The TV rejected the request.")
    : tr("ТВ недоступен. Проверьте Wi-Fi.", "TV unreachable. Check your Wi-Fi.");
}

async function api(path, body) {
  const headers = { "X-KYO-Client": "web" };
  if (session) headers.Authorization = "Bearer " + session.token;
  if (body) headers["Content-Type"] = "application/json";
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), path === "songs" ? 60000 : 10000);
  try {
    const response = await fetch(prefix + path, {
      method: body ? "POST" : "GET", headers, body: JSON.stringify(body),
      signal: controller.signal, credentials: "omit", redirect: "error", cache: "no-store"
    });
    if (response.status === 204) return;
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw Object.assign(new Error(), { status: response.status, code: data.error });
    }
    return await response.json();
  } finally {
    clearTimeout(timeout);
  }
}

let toastTimer;
function notify(text) {
  $("toast").textContent = text;
  $("toast").hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $("toast").hidden = true; }, 3000);
}

let songScroll = 0;
function showQueue(open) {
  if ($("songs").hidden === open) return;
  if (open) songScroll = window.scrollY;
  $("songs").hidden = open;
  $("queue").hidden = !open;
  $("songsTab").setAttribute("aria-pressed", String(!open));
  $("queueTab").setAttribute("aria-pressed", String(open));
  window.scrollTo(0, open ? 0 : songScroll);
}
$("now").onclick = $("queueTab").onclick = () => showQueue(true);
$("songsTab").onclick = () => showQueue(false);

let queue = null;
let catalog = null;
let mine = new Set();
const statuses = {
  idle: tr("ТВ готов", "TV ready"),
  loading: tr("Загружается", "Loading"),
  playing: tr("Сейчас на ТВ", "Now playing"),
  paused: tr("Пауза", "Paused"),
  waiting_source: tr("Ожидание источника", "Waiting for source"),
  interrupted: tr("Остановлено на ТВ", "Stopped on TV"),
  busy: tr("Плеер занят", "Player busy")
};

function songRow(song, index) {
  const item = $("row").content.firstElementChild.cloneNode(true);
  item.querySelector(".title").textContent = song.title;
  item.querySelector(".by").textContent = song.artist;
  const action = item.querySelector(".action");
  const tags = [];
  if (index !== undefined) {
    const position = item.querySelector(".position");
    position.hidden = false;
    position.textContent = index + 1;
    tags.push(song.name);
    if (song.mine) {
      item.classList.add("mine");
      tags.push(tr("Ваш заказ", "Yours"));
      action.querySelector("use").setAttribute("href", "#remove");
      action.setAttribute("aria-label", tr("Убрать ", "Remove ") + song.title);
      action.onclick = () => request({ action: "remove", entryId: song.entryId, expectedVersion: queue.queueVersion });
    } else action.hidden = true;
  } else {
    item.dataset.songId = song.songId;
    tags.push(song.format.toUpperCase());
    const sec = Math.floor(song.durationMs / 1000);
    if (sec > 0) tags.push(Math.floor(sec / 60) + ":" + String(sec % 60).padStart(2, "0"));
    if (song.hasVocals) tags.push(tr("С вокалом", "Vocals"));
    action.hidden = !song.available;
    action.setAttribute("aria-label", tr("Заказать ", "Request ") + song.title);
    action.onclick = () => {
      const repeated = [queue.current, ...queue.waiting].some(entry => entry && entry.songId === song.songId);
      if (repeated && !confirm(tr("Песня уже заказана. Добавить ещё раз?", "Already requested. Add again?"))) return;
      request({ action: "append", songId: song.songId, catalogRevision: catalog.revision });
    };
  }
  if (!song.available) tags.push(tr("Недоступно", "Unavailable"));
  else if (song.waitingForSource) tags.push(statuses.waiting_source);
  item.querySelector(".meta").textContent = tags.join(" · ");
  return item;
}

function renderQueue(snapshot) {
  const newInvite = queue && queue.inviteRevision !== snapshot.inviteRevision;
  queue = snapshot;
  if (newInvite && invitation.open) share();
  const { current, waiting, status } = snapshot;
  $("count").textContent = waiting.length;
  $("status").textContent = statuses[status];
  $("track").textContent = current ? current.title : status === "idle"
    ? tr("Выберите первую песню", "Pick the first song")
    : tr("Новые заказы будут ждать", "New requests will wait");
  $("artist").textContent = current ? [current.artist, current.name].filter(Boolean).join(" · ") : "";
  $("empty").hidden = waiting.length > 0;
  $("waiting").replaceChildren(...waiting.map(songRow));

  mine = new Set([current, ...waiting].filter(s => s && s.mine).map(s => s.songId));
  markMine();
}

function markMine() {
  for (const item of $("results").children) {
    const selected = mine.has(item.dataset.songId);
    item.classList.toggle("mine", selected);
    item.querySelector("use").setAttribute("href", selected ? "#check" : "#plus");
  }
}

// Match the TV's normalization on the public fields. No queries or filters leave the phone.
function key(text) {
  return text.normalize("NFC").toLowerCase().replace(/ё/g, "е").replace(/[\p{P}\s]+/gu, " ").trim();
}

function indexSongs({ catalogRevision, items }) {
  const rows = items.map(song => {
    const artist = key(song.artist);
    const title = key(song.title);
    // The TV supplies only extra normalized search terms. They stay out of the visible row.
    return { song, artist, title, text: artist + " " + title + " " + (song.searchHints || "") };
  });
  const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
  rows.sort((a, b) => compare(a.artist, b.artist) || compare(a.title, b.title) || compare(a.song.songId, b.song.songId));
  catalog = { revision: catalogRevision, rows };
  search();
}

const pageSize = 30;
let matches = [], format = "", vocals = false, searchTimer;
function search() {
  if (!catalog) return;
  songScroll = 0;
  const words = key($("query").value).split(" ");
  matches = catalog.rows.filter(({ song, text }) =>
    (!format || song.format === format) && (!vocals || song.hasVocals) && words.every(word => text.includes(word)));
  $("summary").textContent = matches.length
    ? tr("Найдено ", "Matches ") + matches.length
    : tr("Ничего не найдено. Измените запрос или фильтры.", "No songs found. Change your search or filters.");
  $("results").replaceChildren();
  more();
}

function more() {
  const list = $("results");
  for (const row of matches.slice(list.childElementCount, list.childElementCount + pageSize)) {
    list.append(songRow(row.song));
  }
  $("more").hidden = list.childElementCount === matches.length;
  markMine();
  availability();
}

$("more").onclick = more;
$("query").oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(search, 200);
};
$("query").onkeydown = event => {
  if (event.key === "Enter" && !event.isComposing) $("query").blur();
};

function filter(nextFormat, withVocals) {
  format = nextFormat;
  vocals = withVocals;
  for (const button of document.querySelectorAll("[data-format]")) {
    button.setAttribute("aria-pressed", String(button.dataset.format === format));
  }
  $("vocals").setAttribute("aria-pressed", String(vocals));
  search();
}
for (const button of document.querySelectorAll("[data-format]")) {
  button.onclick = () => filter(button.dataset.format, vocals);
}
$("vocals").onclick = () => filter(format, !vocals);

let channel = null, retryTimer, retryDelay;
const invitation = $("invitation");
let inviteTimer, shareSequence = 0;

function clearQR() {
  clearTimeout(inviteTimer);
  shareSequence++;
  $("image").removeAttribute("src");
  $("pin").textContent = $("address").textContent = "";
  $("details").hidden = true;
}

async function share() {
  clearQR();
  const sequence = shareSequence;
  const unavailable = tr("Приглашения выключены. Покажите QR на ТВ и попробуйте снова.", "Invites are off. Show the QR on the TV and try again.");
  if (queue.inviteRevision === 0) {
    $("shareInfo").textContent = unavailable;
    return;
  }
  $("shareInfo").textContent = tr("Получаем код…", "Loading code…");
  try {
    const { qr, url, code, expiresIn } = await api("invite");
    if (sequence !== shareSequence || !invitation.open) return;
    $("shareInfo").textContent = tr("Подключитесь к той же сети Wi-Fi и отсканируйте код.", "Join the same Wi-Fi and scan this code.");
    $("image").src = qr;
    $("address").textContent = url.split("#")[0];
    $("pin").textContent = code;
    $("details").hidden = false;
    inviteTimer = setTimeout(share, Math.max(1000, expiresIn * 1000));
  } catch (error) {
    if (sequence !== shareSequence) return;
    if (error.status === 401) return expired();
    $("shareInfo").textContent = error.status === 403 ? unavailable : explain(error);
  }
}
$("share").onclick = () => {
  invitation.showModal();
  share();
};
invitation.onclose = clearQR;

function availability() {
  const connected = Boolean(channel && channel.ready);
  $("reconnecting").hidden = connected;
  $("sourceOffline").hidden = !connected || queue.sourceOnline !== false;
  $("share").disabled = !connected;
  for (const action of document.querySelectorAll(".action")) {
    action.disabled = !connected || Boolean(session.pending);
  }
}

function request(command) {
  if (!channel || !channel.ready || session.pending) return;
  // randomUUID requires HTTPS, getRandomValues is available on a local HTTP origin.
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  const requestId = Array.from(bytes, n => n.toString(16).padStart(2, "0")).join("");
  session.pending = { requestId, ...command };
  save();
  availability();
  sync(channel);
}

// Serialize snapshots and writes. A reconnect always reads a fresh queue before
// replaying the exact in-flight command. Only snapshots can change the visible order.
async function sync(link) {
  if (link.running) return;
  link.running = true;
  try {
    while (link === channel) {
      if (link.dirty && !(link.ready && session.pending)) {
        link.dirty = false;
        const next = await api("queue");
        if (link !== channel) return;
        renderQueue(next);
        if (!catalog || catalog.revision !== next.catalogRevision) {
          const data = await api("songs");
          if (link !== channel) return;
          indexSongs(data);
          if (catalog.revision !== next.catalogRevision) link.dirty = true;
        }
        link.ready = true;
        retryDelay = 0;
        availability();
      } else if (session.pending) {
        const command = session.pending;
        try {
          const result = await api("commands", command);
          if (link !== channel) return;
          if (command.action === "remove") notify(tr("Заказ снят", "Request removed"));
          else if (result.queueVersion < queue.queueVersion) notify(tr("Заказ принят", "Request received"));
          else if (result.position != null) notify(tr("Место в очереди ", "Queue position ") + result.position);
          else notify(result.waitingForSource ? statuses.waiting_source : tr("Запускаем на ТВ", "Starting on TV"));
        } catch (error) {
          if (link !== channel) return;
          if (!error.status || error.status >= 500 || error.status === 401) throw error;
          notify(explain(error));
        }
        session.pending = null;
        save();
        link.dirty = true;
      } else break;
    }
  } catch (error) {
    if (link !== channel) return;
    if (error.status === 401) expired();
    else retry(link);
  } finally {
    link.running = false;
  }
}

function disconnect() {
  clearTimeout(retryTimer);
  if (channel) {
    const old = channel;
    channel = null;
    clearTimeout(old.timeout);
    if (old.socket) old.socket.close();
  }
  if (invitation.open) invitation.close();
  availability();
}

function retry(link) {
  if (link !== channel) return;
  disconnect();
  retryDelay = Math.min(15000, retryDelay ? retryDelay * 2 : 800);
  retryTimer = setTimeout(connect, retryDelay + Math.random() * 400);
}

async function connect() {
  if (!session || channel || document.hidden) return;
  const link = channel = { ready: false };
  try {
    // A disconnected socket alone cannot tell us whether access was revoked.
    if (retryDelay) {
      await api("queue");
      if (link !== channel) return;
    }
    const socket = link.socket = new WebSocket("ws://" + location.host + prefix + "events");
    link.timeout = setTimeout(() => retry(link), 10000);
    socket.onopen = () => { if (link === channel) socket.send(session.token); };
    socket.onmessage = event => {
      if (link !== channel || event.data !== "changed") return;
      clearTimeout(link.timeout);
      link.dirty = true;
      sync(link);
    };
    socket.onclose = () => retry(link);
  } catch (error) {
    if (link !== channel) return;
    if (error.status === 401) expired();
    else retry(link);
  }
}

function login(message = "") {
  disconnect();
  session = queue = catalog = null;
  matches = [];
  mine.clear();
  save();
  $("room").hidden = $("leave").hidden = $("toast").hidden = true;
  $("guest").textContent = $("track").textContent = $("artist").textContent = "";
  $("results").replaceChildren();
  $("waiting").replaceChildren();
  $("query").value = "";
  filter("", false);
  $("join").hidden = false;
  $("manual").hidden = $("code").disabled = Boolean(invite);
  $("issue").textContent = message;
}
function expired() {
  login(invite ? "" : tr("Доступ закрыт. Подключитесь по новому коду.", "Access ended. Join using a new code."));
}

function enter() {
  $("nickname").blur();
  $("code").blur();
  $("join").hidden = true;
  $("room").hidden = $("leave").hidden = false;
  $("guest").textContent = session.name;
  $("leave").setAttribute("aria-label", tr("Отключиться от ТВ, ", "Disconnect from TV, ") + session.name);
  $("summary").textContent = tr("Получаем библиотеку…", "Loading songs…");
  $("status").textContent = tr("Караоке", "Karaoke");
  $("count").textContent = "…";
  $("join").reset();
  songScroll = 0;
  showQueue(false);
  window.scrollTo(0, 0);
  retryDelay = 0;
  availability();
  connect();
}

$("join").onsubmit = async event => {
  event.preventDefault();
  if ($("connect").disabled) return;
  $("connect").disabled = true;
  $("issue").textContent = "";
  try {
    const body = invite ? { invite } : { code: $("code").value };
    const name = $("nickname").value.trim();
    if (name) body.name = name;
    const user = await api("join", body);
    session = { token: user.token, name: user.name };
    invite = null;
    save();
    enter();
  } catch (error) {
    if (error.status === 401 || error.code === "code_locked") invite = null;
    login(explain(error));
  } finally {
    $("connect").disabled = false;
  }
};
$("leave").onclick = () => {
  if (!confirm(tr("Отключиться от ТВ? Заказанные песни останутся в очереди.", "Disconnect from TV? Your requests will stay in the queue."))) return;
  api("leave", {}).catch(() => {});
  invite = null;
  login();
};

document.addEventListener("visibilitychange", () => document.hidden ? disconnect() : connect());
window.addEventListener("pagehide", disconnect);
window.addEventListener("pageshow", connect);
window.addEventListener("offline", disconnect);
window.addEventListener("online", connect);
if (session && session.token) enter();
else login();
