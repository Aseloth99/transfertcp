import test from "node:test";
import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { lib, read, sentEvents, shared } from "./load.mjs";

const { dict, isKey, fill, t } = await lib("i18n");
const { errorIn } = await lib("errors");
const { notice } = await lib("notice");
const backend = await lib("backend");
const fmt = await lib("format");
const speed = await lib("speed");
const cards = await lib("cards");
const prefs = await lib("prefs");
const mock = await lib("mock");

const rustFiles = (dir) =>
  readdirSync(new URL(`../${dir}`, import.meta.url))
    .filter((f) => f.endsWith(".rs"))
    .map((f) => [`${dir}/${f}`, read(`${dir}/${f}`)]);
const app = rustFiles("src-tauri/src");
const core = [...rustFiles("crates/tt-core/src"), ...rustFiles("crates/tt-net/src")];
const code = (src) => src.split("#[cfg(test)]")[0];

// ---------------------------------------------------------------- the two sides of the bridge

test("the page offers exactly the commands lib.rs registers", () => {
  const src = read("src-tauri/src/lib.rs");
  const from = src.indexOf("generate_handler![");
  const block = src.slice(from, src.indexOf("])", from));
  const registered = [...block.matchAll(/(?:commands::)?(\w+),?\s*$/gm)].map((m) => m[1]).filter((n) => n !== "generate_handler");
  assert.deepEqual([...backend.COMMANDS].sort(), registered.sort());
});

test("the arguments the page passes are the ones the commands take", () => {
  // cli.rs has commands of its own with the same names
  const rust = [...app.filter(([f]) => !f.endsWith("/cli.rs")).map(([, s]) => s), shared("app-shell/src/tray.rs"), shared("app-shell/src/window.rs"), shared("app-shell/src/update.rs")].join("\n");
  const calls = [];
  const dir = (d) => readdirSync(new URL(`../${d}`, import.meta.url)).filter((f) => /\.(svelte|ts)$/.test(f) && f !== "mock.ts").map((f) => `${d}/${f}`);
  for (const file of [...dir("src/lib"), "src/routes/+page.svelte", "src/routes/toast/+page.svelte", "src/routes/menu/+page.svelte"]) {
    for (const m of read(file).matchAll(/(?:call|run)(?:<[^(]*>)?\("(\w+)", \{ ?([^{}]*?) ?\}\)/g)) calls.push([file, m[1], m[2].split(",").map((a) => a.trim().split(":")[0]).filter(Boolean)]);
  }
  assert.ok(calls.length > 25, `found ${calls.length}`);
  for (const [file, cmd, args] of calls) {
    const sig = rust.match(new RegExp(`fn ${cmd}(?:<[^(]*>)?\\(([^)]*)\\)`));
    assert.ok(sig, `${cmd} exists`);
    const takes = [...sig[1].matchAll(/(\w+): /g)].map((m) => m[1]).filter((n) => !["app", "state", "window"].includes(n));
    assert.deepEqual([...args].sort(), takes.sort(), `${file}: ${cmd}`);
  }
});

test("the events the page listens to are the ones Rust sends", () => {
  const sent = sentEvents("tt");
  for (const name of ["STATE_EVENT", "PULSE_EVENT", "OUTBOX_EVENT", "UPDATE_EVENT", "OPEN_UPDATE_EVENT", "OPEN_SETTINGS_EVENT", "NOTIFY_EVENT", "TOAST_EVENT", "MENU_STATE_EVENT", "MENU_SHOWN_EVENT"]) {
    assert.ok(sent.has(backend[name]), `${name} = ${backend[name]} is sent by Rust`);
  }
});

/** Field names of a TypeScript interface. */
function tsFields(name) {
  const m = read("src/lib/api.ts").match(new RegExp(`export interface ${name} \\{([\\s\\S]*?)\\n\\}`));
  assert.ok(m, `api.ts: interface ${name}`);
  return [...m[1].matchAll(/^ {2}(\w+)\??:/gm)].map((x) => x[1]).sort();
}
const camel = (s) => s.replace(/_(\w)/g, (_, c) => c.toUpperCase());
function rustFields(rel, name, asIs = false) {
  const m = read(rel).match(new RegExp(`pub struct ${name} \\{([\\s\\S]*?)\\n\\}`));
  assert.ok(m, `${rel}: struct ${name}`);
  return [...m[1].matchAll(/^\s*(?:pub )?(\w+):/gm)].map((x) => (asIs ? x[1] : camel(x[1]))).sort();
}

test("cards, files and settings have the same fields on both sides", () => {
  assert.deepEqual(tsFields("Transfer"), rustFields("src-tauri/src/groups.rs", "Group"));
  assert.deepEqual(tsFields("FileRow"), rustFields("src-tauri/src/groups.rs", "FileRow"));
  const state = read("src-tauri/src/appstate.rs");
  const keys = [...state.slice(state.indexOf("const KEYS"), state.indexOf("];", state.indexOf("const KEYS"))).matchAll(/\("(\w+)", "\w+", "\w+"\)/g)].map((m) => m[1]);
  assert.deepEqual(tsFields("SettingsView"), [...keys, "autostart", "shellMenu"].sort());
  // the ten colours, in the same order as Rust checks them
  const accents = [...state.match(/ACCENTS: \[&str; \d+\] = \[([^\]]*)\]/)[1].matchAll(/"(\w+)"/g)].map((m) => m[1]);
  assert.deepEqual([...prefs.ACCENT_ORDER], accents);
});

test("the mock answers with the shapes the app sends", async () => {
  const m = mock.createMock("?lang=tr&ask=offer&still=1");
  const s = await m.call("get_state");
  assert.deepEqual(Object.keys(s).sort(), tsFields("AppView"));
  assert.deepEqual(Object.keys(s.settings).sort(), tsFields("SettingsView"));
  assert.deepEqual(Object.keys(s.transfers[0]).sort(), tsFields("Transfer"));
  assert.deepEqual(Object.keys(s.devices[0]).sort(), tsFields("DeviceView"));
  assert.deepEqual(Object.keys(s.syncs[0]).sort(), tsFields("SyncView"));
  assert.deepEqual(Object.keys(s.trusted[0]).sort(), tsFields("TrustedView"));
  assert.deepEqual(Object.keys((await m.call("history", { search: "", offset: 0 })).rows[0]).sort(), tsFields("HistoryRow"));
  assert.deepEqual(Object.keys((await m.call("transfer_files", { id: "a" })).rows[0]).sort(), tsFields("FileRow"));
});

// ---------------------------------------------------------------- the dictionary

test("English and Turkish have the same keys, none empty, and the same {placeholders}", () => {
  assert.deepEqual(Object.keys(dict.tr).sort(), Object.keys(dict.en).sort());
  const holes = (s) => [...s.matchAll(/\{(\w+)\}/g)].map((m) => m[1]).sort();
  for (const k of Object.keys(dict.en)) {
    assert.ok(dict.en[k].trim() && dict.tr[k].trim(), `${k} has text`);
    assert.deepEqual(holes(dict.tr[k]), holes(dict.en[k]), `${k}: same placeholders`);
  }
});

test("every key the app sends to the page has a sentence in both languages", () => {
  const sent = new Set();
  for (const [file, src] of app) {
    if (/updater|updatestate|cli|tektik/.test(file)) continue;
    const body = code(src);
    for (const re of [/\bErr\("([a-z_]+)"(?:\.into\(\)|\.to_string\(\)|\))/g, /\bok_or(?:_else)?\((?:\|\| ?)?"([a-z_]+)"\)/g, /\bmap_err\(\|_\| "([a-z_]+)"(?:\.into\(\)|\.to_string\(\))?\)/g, /\bnotify(?:_path)?\([^,]+, "\w+", "([a-z_]+)"/g]) {
      for (const m of body.matchAll(re)) sent.add(`${m[1]}\t${file}`);
    }
  }
  assert.deepEqual([...sent].filter((s) => !isKey(s.split("\t")[0])), []);
  assert.ok(sent.size > 20, `found ${sent.size}`);
});

test("every key the page itself uses exists (a dynamic one too)", () => {
  for (const a of prefs.ACCENT_ORDER) assert.ok(isKey(`accent_${a}`), a);
  const dir = (d) => readdirSync(new URL(`../${d}`, import.meta.url)).filter((f) => /\.(svelte|ts)$/.test(f)).map((f) => `${d}/${f}`);
  const used = new Set();
  for (const file of [...dir("src/lib"), ...dir("src/routes"), "src/routes/toast/+page.svelte", "src/routes/menu/+page.svelte"]) {
    for (const m of read(file).matchAll(/"([a-zA-Z_]\w+)"/g)) used.add(m[1]);
    for (const m of read(file).matchAll(/say\("(?:info|success|warn|error)", "(\w+)"/g)) assert.ok(isKey(m[1]), `${file}: ${m[1]}`);
  }
  // and no sentence is there for nothing
  const remote = read("crates/tt-net/src/remote.rs");
  const words = [...remote.matchAll(/"((?:remote|relay)_(?!devices|enabled|key"\))[a-z_]+)"/g)].map((m) => m[1]);
  assert.ok(words.length > 12);
  assert.deepEqual(words.filter((k) => !isKey(k)), []);
  const fromRust = app.map(([, s]) => s).join("\n") + remote;
  const idle = Object.keys(dict.en).filter((k) => !used.has(k) && !k.startsWith("accent_") && !fromRust.includes(`"${k}"`) && !fromRust.includes(`"${k}|`));
  assert.deepEqual(idle, []);
});

test("the texts follow the family's rules: no angle brackets, no stray spaces, no other program's name", () => {
  for (const lang of ["en", "tr"]) {
    for (const [k, v] of Object.entries(dict[lang])) {
      assert.doesNotMatch(v, /[<>]/, `${lang}.${k} has no angle brackets`);
      assert.doesNotMatch(v, / {2}|\s$|^\s/, `${lang}.${k} has no stray spaces`);
      assert.doesNotMatch(v, /FlexiKey|PulseTray|Lumina|MediaCompressor|DuoScreen/, `${lang}.${k}`);
    }
  }
  assert.equal(fill(t("tr", "menuUpdate"), { v: "2.0.1" }), "Güncelle · v2.0.1");
});

// ---------------------------------------------------------------- the core's own sentences

test("the sentences of the transfer core are translated for the English page", () => {
  const missing = [];
  let seen = 0;
  const looksTurkish = /[çğışöüÇĞİŞÖÜ]|\b(Dosya|Metin|Transfer|Klasör|Alıcı|Bu|Port)\b/;
  for (const [file, src] of core) {
    // sentences only: not log lines, not what is written to files
    const body = code(src)
      .replace(/^\s*\/\/.*$/gm, "")
      .replace(/\b(?:info|warn|debug|error|log)!\([^;]*;/g, "");
    for (const m of body.matchAll(/"((?:[^"\\]|\\.)*)"/g)) {
      const s = m[1];
      if (s.includes("\n")) continue; // the code between two strings, or a query of several lines
      if (!looksTurkish.test(s) || !/ /.test(s) || s.length < 8) continue;
      seen++;
      // a format! string: fill the holes with something
      const sample = s.replace(/\{[^}]*\}/g, "7");
      if (errorIn("en", sample) === sample) missing.push(`${file}: ${s}`);
    }
  }
  assert.ok(seen > 40, `found ${seen}`);
  assert.deepEqual(missing, []);
});

test("a sentence keeps its changing part, and Windows' own words stay as they are", () => {
  assert.equal(errorIn("tr", "Bağlantı kesildi"), "Bağlantı kesildi");
  assert.equal(errorIn("en", "Erişim engellendi. (os error 5)"), "Erişim engellendi. (os error 5)");
  assert.equal(errorIn("en", null), "");
  // the other device sends the sizes with a point; only the Turkish sentence on the screen has the comma
  const full = "Diskte yeterli boş alan yok (gerekli: 1.20 GB, boş: 512.00 MB).";
  assert.equal(errorIn("tr", full), "Diskte yeterli boş alan yok (gerekli: 1,20 GB, boş: 512,00 MB).");
  assert.equal(errorIn("tr", `Alıcı cihaz hatası: ${full}`), "Alıcı cihaz hatası: Diskte yeterli boş alan yok (gerekli: 1,20 GB, boş: 512,00 MB).");
  assert.equal(errorIn("en", full), "Not enough free disk space (needed: 1.20 GB, free: 512.00 MB).");
  assert.equal(errorIn("tr", "Disk 1.5"), "Disk 1.5");
});

test("a notice about files: the title, how many more, the device", () => {
  assert.equal(notice("tr", "received", "rapor.pdf|2\u0001Ofis"), "rapor.pdf ve 2 dosya daha alındı · Ofis");
  assert.equal(notice("en", "sent", "rapor.pdf|0\u0001Ofis"), "rapor.pdf sent to Ofis");
  assert.equal(notice("tr", "port_changed", "38523"), fill(t("tr", "port_changed"), { arg: "38523" }));
  assert.equal(notice("tr", "web_start_failed|port dolu"), "Paylaşım başlatılamadı: port dolu", "a command's error with its reason");
  assert.match(read("src-tauri/src/lib.rs"), /\\u\{1\}/, "Rust joins them the same way");
});

// ---------------------------------------------------------------- numbers and times

test("a pairing code stands in groups while it is typed, an old long one as well", () => {
  assert.deepEqual(["", "k7", "k7qf", "k7q-f29", "K7Q F29", "k7qf2"].map(fmt.grouped), ["", "K7", "K7Q-F", "K7Q-F29", "K7Q-F29", "K7Q-F2"]);
  assert.equal(fmt.grouped("k7qf29mxrt4b8hwd99"), "K7QF-29MX-RT4B-8HWD");
  assert.equal(fmt.grouped("ıi-İ"), "III", "the backend takes them for 1");
});

test("sizes, speeds and times in both languages", () => {
  assert.equal(fmt.size(800, "tr"), "800 B");
  assert.equal(fmt.size(512 * 1024, "tr"), "512 KB");
  assert.equal(fmt.size(1023.8 * 1024, "tr"), "1,00 MB", "never 1024 KB");
  assert.equal(fmt.size(10.4 * 1024 * 1024, "tr"), "10,4 MB");
  assert.equal(fmt.size(1.25 * 1024 ** 3, "en"), "1.25 GB");
  assert.equal(fmt.size(-1, "en"), "—");
  assert.equal(fmt.rate(86 * 1024 * 1024, "tr"), "86,0 MB/sn");
  assert.equal(fmt.duration(8, "tr"), "8 sn");
  assert.equal(fmt.duration(135, "tr"), "2 dk 15 sn");
  assert.equal(fmt.duration(1500, "en"), "25 min");
  assert.equal(fmt.duration(3780, "tr"), "1 sa 3 dk");
  assert.equal(fmt.percent(999, 1000), 99, "100 only when it is all there");
  assert.equal(fmt.percent(1000, 1000), 100);
  assert.equal(fmt.percent(0, 0), 0);
});

test("when something was: milliseconds and the database's local text", () => {
  const now = new Date(2026, 11, 21, 12, 0, 0).getTime();
  assert.equal(fmt.toMs("2026-12-21T11:55:00.123456"), new Date(2026, 11, 21, 11, 55, 0, 123).getTime());
  assert.equal(fmt.ago("2026-12-21T11:55:00.123456", now, "tr"), "4 dk önce");
  assert.equal(fmt.ago(now - 20_000, now, "tr"), "az önce");
  assert.equal(fmt.ago(now - 3 * 3600_000, now, "en"), "3 h ago");
  assert.equal(fmt.ago(now - 30 * 3600_000, now, "en"), "yesterday");
  assert.equal(fmt.ago(now - 3 * 86_400_000, now, "tr"), "3 gün önce");
  assert.equal(fmt.ago(null, now, "tr"), "");
  assert.equal(fmt.dayOf("2026-12-21T00:01:00", now, "tr"), "Bugün");
  assert.equal(fmt.dayOf("2026-12-20T23:59:00", now, "tr"), "Dün");
  assert.equal(fmt.dayOf("2026-12-01T10:00:00", now, "tr"), "1 Aralık 2026");
  assert.equal(fmt.dayOf("garbage", now, "tr"), "—");
});

test("devices' tiles: letters and a colour that stays with the name; the drawing of a file", () => {
  assert.equal(fmt.initials("MUSTAFA-PC"), "MP");
  assert.equal(fmt.initials("ofis"), "O");
  assert.equal(fmt.initials("ışık odası"), "IO");
  assert.equal(fmt.initials("--"), "?");
  assert.equal(fmt.nameHue("Ofis"), fmt.nameHue(" ofis "));
  assert.notEqual(fmt.nameHue("Ofis") % 10, fmt.nameHue("Laptop") % 10);
  assert.equal(fmt.fileKind("a.JPG"), "image");
  assert.equal(fmt.fileKind("a.tar.gz"), "archive");
  assert.equal(fmt.fileKind("noext"), "file");
  const icon = read("src/lib/Icon.svelte");
  for (const k of ["image", "video", "music", "archive", "app", "file", "folder", "squares"]) assert.match(icon, new RegExp(`\\b${k}: '`), k);
});

test("every icon a page names exists", () => {
  const icon = read("src/lib/Icon.svelte");
  const dir = (d) => readdirSync(new URL(`../${d}`, import.meta.url)).filter((f) => f.endsWith(".svelte")).map((f) => `${d}/${f}`);
  for (const file of [...dir("src/lib"), "src/routes/+page.svelte", "src/routes/toast/+page.svelte", "src/routes/menu/+page.svelte"]) {
    const src = read(file);
    for (const tag of src.matchAll(/<Icon name=(?:"(\w+)"|\{((?:[^{}]|\{[^{}]*\})*)\})/g)) {
      const names = tag[1] ? [tag[1]] : [...tag[2].matchAll(/[?:] ?"(\w+)"/g)].map((m) => m[1]);
      for (const n of names) assert.match(icon, new RegExp(`^ {4}${n}: '`, "m"), `${file}: ${n}`);
    }
  }
});

// ---------------------------------------------------------------- the speed graph

test("the graph: one round scale for both lines, the newest point at the right end", () => {
  const MB = 1024 * 1024;
  assert.equal(speed.niceMax(0), MB, "never an empty scale");
  assert.equal(speed.niceMax(1.2 * MB), 2 * MB);
  assert.equal(speed.niceMax(86 * MB), 100 * MB);
  assert.equal(speed.niceMax(512 * MB), 1000 * MB);
  assert.equal(speed.niceMax(1.4 * 1024 * MB), 2 * 1024 * MB);
  const g = speed.graph({ sent: [0, 50 * MB, 100 * MB], received: [0] }, 200, 80);
  assert.equal(g.max, 100 * MB);
  assert.equal(g.sent, "M0.0 79.0L100.0 45.5L200.0 12.0");
  assert.equal(g.received, "M200.0 79.0", "a short series is the right end");
  assert.equal(speed.graph({ sent: [], received: [] }, 200, 80).sent, "");
  assert.ok(!speed.graph({ sent: [NaN], received: [] }, 200, 80).sent.includes("Infinity"));
});

test("time left counts what is on its way only", () => {
  const x = (o) => ({ size: 100 * 1024 * 1024, done: 0, speed: 0, status: "transferring", ...o });
  const MB = 1024 * 1024;
  assert.deepEqual(speed.remaining([]), { bytes: 0, eta: null });
  assert.deepEqual(speed.remaining([x({ speed: 10 * MB }), x({ status: "pending" }), x({ status: "paused" }), x({ status: "waiting" })]), { bytes: 200 * MB, eta: 20 });
  assert.equal(speed.remaining([x({ speed: 0 })]).eta, null, "standing still has no end");
});

test("a device's card shows only what moves", () => {
  const x = (o) => ({ ip: "10.0.0.5", direction: "send", status: "transferring", queued: false, awaiting: false, size: 100, done: 40, speed: 7, ...o });
  assert.deepEqual(cards.moving("10.0.0.5", [x(), x({ direction: "receive", done: 10, speed: 3 }), x({ ip: "10.0.0.6" })]), { done: 50, size: 200, speed: 10, send: true });
  assert.deepEqual(cards.moving("10.0.0.5", [x({ status: "paused", speed: 0 })]), { done: 40, size: 100, speed: 0, send: true }, "a paused one keeps its bar");
  for (const o of [{ status: "pending" }, { status: "pending", queued: true }, { status: "connecting", queued: true }, { status: "waiting" }, { status: "connecting", awaiting: true }, { status: "completed" }, { status: "failed" }])
    assert.equal(cards.moving("10.0.0.5", [x(o)]), null, JSON.stringify(o));
  assert.equal(cards.moving("10.0.0.5", []), null);
});

// ---------------------------------------------------------------- what the cards say

test("a card's state in words", () => {
  const x = (o) => ({ direction: "send", device: "Ofis", status: "pending", queued: false, awaiting: false, verified: false, failed: 0, size: 100, done: 0, started: null, ended: null, ...o });
  const say = (o, lang = "tr") => cards.stateText(x(o), lang, true);
  assert.equal(say({ status: "transferring", done: 38 }), "%38");
  assert.equal(say({ status: "transferring", done: 38 }, "en"), "38%");
  assert.equal(say({ queued: true }), "Sırada");
  assert.equal(say({ awaiting: true }), "Ofis cihazında yanıt bekleniyor");
  assert.equal(say({ status: "waiting" }), "Yarım kaldı: cihaz gelince sürer");
  assert.equal(cards.stateText(x({ status: "waiting" }), "tr", false), "Yarım kaldı", "without auto resume nothing is promised");
  assert.equal(say({ status: "completed", verified: true, started: 1000, ended: 9000 }), "Tamamlandı · doğrulandı · 8 sn sürdü");
  assert.equal(say({ status: "completed", direction: "receive" }), "Alındı");
  assert.equal(say({ status: "completed", failed: 3 }), "3 dosya başarısız");
  assert.equal(say({ status: "cancelled" }), "İptal edildi");
});

test("who asks: a stranger under a known name is a warning, every state Rust sends has its line", () => {
  const names = [...read("crates/tt-core/src/admission.rs").matchAll(/PeerState::\w+ => "(\w+)"/g)].map((m) => m[1]);
  assert.equal(names.length, 7);
  for (const state of names) {
    const p = cards.peerLine({ state, known: "Ofis", name: "X", warns: false }, "tr");
    assert.ok(p.text.length > 10, state);
    assert.equal(p.tone === "bad", ["mismatch", "cert_changed", "unverified"].includes(state), state);
  }
  assert.equal(cards.peerLine({ state: "unknown", known: null, name: "X", warns: true }, "tr").tone, "warn");
});

test("encryption on here, off there: both questions say so, and the careful answer is the main button", async () => {
  const { answersOf, askTitle, receiverText } = await lib("cards");
  const base = { id: "1", name: "Ofis", ip: "10.0.0.2" };
  const out = { ...base, kind: "plain" };
  const inc = { ...base, kind: "offer", state: "unverified", warns: true, plain: true, sync: false };
  assert.deepEqual(answersOf(out), { yes: "plainAccept", no: "certDecline", careful: true });
  assert.deepEqual(answersOf(inc), { yes: "askPlainAccept", no: "askDecline", careful: true });
  assert.deepEqual(answersOf({ ...inc, plain: false }), { yes: "askAccept", no: "askDecline", careful: false });
  assert.equal(cards.peerLine({ ...inc, state: "unverified", known: "Ev", offersAlways: true }, "tr").tone, "warn");
  assert.match(cards.peerLine({ ...inc, state: "legacy", known: "Ev", offersAlways: true }, "tr").text, /Ev.*şifresiz/);
  assert.equal(cards.peerLine({ ...inc, state: "unverified", known: "Ev", offersAlways: false }, "tr").tone, "bad"); // from another address
  assert.equal(answersOf({ ...base, kind: "certificate", code: "AA", before: null }).careful, false);
  for (const lang of ["tr", "en"]) {
    assert.match(askTitle(out, lang), /^Ofis /);
    assert.match(askTitle({ ...out, name: "" }, lang), /^10\.0\.0\.2 /);
    assert.match(askTitle(inc, lang), /şifresiz|unencrypted/i);
    assert.match(askTitle({ ...inc, sync: true }, lang), /şifresiz|unencrypted/i);
    assert.match(receiverText(out, lang), lang === "tr" ? /Aktarımları Şifrele kapalı/ : /Encrypt Transfers is off/);
    const moved = receiverText({ ...base, kind: "certificate", code: null, before: "Eski" }, lang);
    assert.ok(["Eski", "Ofis", "10.0.0.2"].every((x) => moved.includes(x)), moved);
  }
});

test("the link of a message: the first web address, without the dot that ends the sentence", () => {
  assert.equal(cards.firstLink("Bakın: https://example.com/a?b=1. Sonra"), "https://example.com/a?b=1");
  assert.equal(cards.firstLink("(http://example.com)"), "http://example.com");
  assert.equal(cards.firstLink("file:///c:/x javascript:alert(1) example.com"), null);
});

// ---------------------------------------------------------------- the windows

test("every page sets the look and only the main window loads the store", () => {
  for (const page of ["src/routes/toast/+page.svelte", "src/routes/menu/+page.svelte"]) {
    const src = read(page);
    assert.doesNotMatch(src, /store\.svelte|#lib\/tr\.ts/, `${page} stands alone`);
    assert.match(src, /applyLook\(document\.documentElement,/, `${page} dresses itself`);
  }
  // what the notice window shows of a question must not bring the store in either
  for (const f of ["AskBody.svelte", "Icon.svelte", "cards.ts", "notice.ts", "asks.ts"]) assert.doesNotMatch(read(`src/lib/${f}`), /store\.svelte|"\.\/tr"/, f);
});

test("a question is ended by its buttons only, and what others write never becomes markup", () => {
  const q = read("src/lib/Questions.svelte");
  assert.match(q, /backdropCloses=\{false\}/);
  assert.match(q, /onClose=\{ask\.kind === "message" \? .* : undefined\}/, "no x and no Esc for a question");
  for (const f of ["src/lib/Questions.svelte", "src/lib/AskBody.svelte", "src/lib/HistoryView.svelte", "src/lib/TransferCard.svelte", "src/lib/Banners.svelte", "src/lib/DeviceList.svelte", "src/lib/Panels.svelte", "src/routes/toast/+page.svelte"]) {
    assert.doesNotMatch(read(f), /\{@html/, f);
  }
});

test("the production build never contains the mock", () => {
  assert.match(read("src/lib/backend.ts"), /else if \(import\.meta\.env\.DEV\) \{\s*chosen = import\("\.\/mock"\)/);
});
