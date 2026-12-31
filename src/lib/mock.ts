/**
 * DEV ONLY: a fake app for the vite dev server (layout work and screenshots without Rust). backend.ts imports it
 * dynamically behind `import.meta.env.DEV`, so it never ships. Every device, file and address here is made up.
 *
 * The URL picks the scene: `?lang=tr|en&theme=dark|light&design=glass|neumorphic&accent=blue`, `&empty=1` (no device,
 * nothing sent), `&quiet=1` (devices, nothing on its way), `&ask=offer|text|sync|bad|plain|plainsend|certificate|moved|message|old`,
 * `&first=1` (the welcome dialog), `&trouble=1`, `&readonly=1`, `&notice=1`, `&toast=1`, `&still=1` (nothing moves:
 * for screenshots that must be equal), `&phone=1|2`, `&update=...` (UPDATE_SCENES;
 * `&offer=1` is "offer", `&busy=1` = files hold a downloaded update back).
 * The notice window: `/toast?ask=offer` or `/toast?toast=received|update|error`.
 */
import type { Accent, AppView, Ask, Design, DeviceView, FileRow, HistoryRow, IncomingAsk, LangPref, NoticeView, RemoteDevice, RemoteView, SettingsView, SpeedView, SyncView, ThemeMode, Toast, Transfer, TrustedView, UpdateStatus, WebView } from "./api";
import type { Backend, Command } from "./backend";
import { menuStateFrom } from "./traymenu";
import { detectSystemLang, resolveLang } from "./prefs";

const MB = 1024 * 1024;
const GB = 1024 * MB;

const local = (ms: number): string => {
  const d = new Date(ms - new Date(ms).getTimezoneOffset() * 60_000);
  return d.toISOString().slice(0, 23) + "000";
};

function devices(tr: boolean, now: number): DeviceView[] {
  const d = (name: string, ip: string, extra: Partial<DeviceView> = {}): DeviceView => ({ key: `${ip}:38520`, name, announced: name, custom: false, hostname: name, ip, port: 38520, online: true, manual: false, favorite: false, lastSeen: local(now - 4000), syncable: true, remote: false, ...extra });
  return [
    d(tr ? "Ofis Bilgisayarı" : "Office PC", "192.168.1.24", { favorite: true, custom: true, announced: "OFIS-PC" }),
    d(tr ? "Dizüstü" : "Laptop", "192.168.1.31"),
    d(tr ? "Okul Dizüstü" : "School Laptop", "127.77.12.40", { remote: true, hostname: "OKUL-PC", key: "127.77.12.40:38619", port: 38619 }),
    d("Atölye-2", "192.168.1.40", { syncable: false }),
    d(tr ? "Salon TV Kutusu" : "Living Room Box", "192.168.1.52", { online: false, lastSeen: local(now - 3 * 3600_000), manual: true }),
    d("NAS-Yedek", "192.168.1.60", { online: false, lastSeen: local(now - 26 * 3600_000) }),
  ];
}

function transfer(t: Partial<Transfer> & Pick<Transfer, "id" | "title" | "device" | "ip" | "size">): Transfer {
  return { direction: "send", folder: false, files: 1, completed: 0, failed: 0, cancelled: 0, done: 0, speed: 0, eta: null, status: "pending", queued: false, awaiting: false, sync: false, verified: false, current: null, error: null, path: `D:\\Dosyalar\\${t.title}`, started: Date.now() - 60_000, ended: null, retryable: false, ...t };
}

function transfers(tr: boolean, now: number): Transfer[] {
  const office = { device: tr ? "Ofis Bilgisayarı" : "Office PC", ip: "192.168.1.24" };
  const laptop = { device: tr ? "Dizüstü" : "Laptop", ip: "192.168.1.31" };
  return [
    transfer({ id: "a", ...office, title: tr ? "Tatil Fotoğrafları" : "Holiday Photos", folder: true, files: 248, completed: 91, size: 4.2 * GB, done: 1.6 * GB, speed: 86 * MB, eta: 31, status: "transferring", current: "IMG_2041.jpg" }),
    transfer({ id: "b", ...laptop, title: tr ? "sunum-son.pptx" : "slides-final.pptx", direction: "receive", size: 64 * MB, done: 41 * MB, speed: 22 * MB, eta: 1, status: "transferring" }),
    transfer({ id: "c", ...laptop, title: "ubuntu-24.04.iso", size: 5.8 * GB, status: "pending", queued: true }),
    transfer({ id: "d", device: "Atölye-2", ip: "192.168.1.40", title: tr ? "cizim.dwg" : "drawing.dwg", size: 18 * MB, status: "pending", awaiting: true }),
    transfer({ id: "e", device: tr ? "Salon TV Kutusu" : "Living Room Box", ip: "192.168.1.52", title: "film-gecesi.mkv", size: 2.1 * GB, done: 1.3 * GB, status: "waiting", error: "Bağlantı kesildi.", retryable: true }),
    transfer({ id: "f", ...office, title: tr ? "rapor.pdf" : "report.pdf", files: 3, completed: 3, size: 12.4 * MB, done: 12.4 * MB, status: "completed", verified: true, started: now - 95_000, ended: now - 92_000 }),
    transfer({ id: "g", ...laptop, title: tr ? "ses-kaydi.m4a" : "recording.m4a", direction: "receive", size: 38 * MB, done: 38 * MB, status: "completed", verified: true, started: now - 640_000, ended: now - 639_000 }),
    transfer({ id: "h", device: "Atölye-2", ip: "192.168.1.40", title: tr ? "arsiv.zip" : "archive.zip", size: 740 * MB, done: 120 * MB, status: "failed", error: "Alıcı gönderimi kabul etmedi.", retryable: true, started: now - 1_800_000, ended: now - 1_795_000 }),
  ];
}

function filesOf(id: string, tr: boolean): { rows: FileRow[]; total: number } {
  const f = (n: number, status: FileRow["status"], extra: Partial<FileRow> = {}): FileRow => ({ id: `${id}${n}`, name: `IMG_${2038 + n}.jpg`, relative: `${tr ? "Tatil Fotoğrafları" : "Holiday Photos"}/IMG_${2038 + n}.jpg`, size: (4 + (n % 5)) * MB, done: 0, status, error: null, path: "", ...extra });
  return { rows: [f(0, "failed", { error: "Dosya gönderilirken değişti; yeniden gönderin." }), f(3, "transferring", { done: 3.1 * MB }), f(4, "pending"), f(5, "pending"), f(1, "completed"), f(2, "completed")], total: id === "a" ? 248 : 6 };
}

function history(tr: boolean, now: number): HistoryRow[] {
  const h = (n: number, at: number, r: Partial<HistoryRow> & Pick<HistoryRow, "name" | "device">): HistoryRow => ({ id: `h${n}`, path: `D:\\${r.name}`, size: 12 * MB, ip: "192.168.1.24", direction: "send", status: "completed", done: 12 * MB, started: local(now - at), ended: local(now - at + 2000), speed: 90 * MB, error: null, verified: true, kind: "file", text: null, ...r });
  const office = tr ? "Ofis Bilgisayarı" : "Office PC";
  const laptop = tr ? "Dizüstü" : "Laptop";
  return [
    h(1, 95_000, { name: tr ? "rapor.pdf" : "report.pdf", device: office }),
    h(2, 640_000, { name: tr ? "ses-kaydi.m4a" : "recording.m4a", device: laptop, direction: "receive", size: 38 * MB }),
    h(3, 1_800_000, { name: tr ? "arsiv.zip" : "archive.zip", device: "Atölye-2", status: "failed", error: "Alıcı gönderimi kabul etmedi.", verified: false, size: 740 * MB }),
    h(4, 86_400_000, { name: "", kind: "text", text: "https://example.com/toplanti", device: laptop, verified: false, path: null, size: 28 }),
    h(5, 87_000_000, { name: tr ? "butce.xlsx" : "budget.xlsx", device: office, size: 480 * 1024 }),
    h(6, 88_000_000, { name: "film-gecesi.mkv", device: tr ? "Salon TV Kutusu" : "Living Room Box", size: 2.1 * GB, status: "cancelled", verified: false }),
    h(7, 5 * 86_400_000, { name: "ubuntu-24.04.iso", device: laptop, size: 5.8 * GB }),
  ];
}

function asks(kind: string | null, tr: boolean): Ask[] {
  const base: IncomingAsk = {
    id: "q1", kind: "offer", name: tr ? "Dizüstü" : "Laptop", announced: null, ip: "192.168.1.31", state: "verified", warns: false, known: tr ? "Dizüstü" : "Laptop",
    items: [
      { name: tr ? "Proje Çizimleri" : "Project Drawings", size: 312 * MB, files: 42, folder: true },
      { name: tr ? "teklif.docx" : "offer.docx", size: 1.2 * MB, files: 1, folder: false },
      { name: "kapak.png", size: 3.4 * MB, files: 1, folder: false },
    ],
    more: 0, files: 44, bytes: 316.6 * MB, sync: false, offersAlways: true, plain: false, note: null, secondsLeft: 52,
  };
  switch (kind) {
    case "offer":
      return [base];
    case "sync":
      return [{ ...base, sync: true, items: [base.items[0]], files: 42 }];
    case "text":
      return [{ ...base, kind: "text", items: [], files: 0, bytes: 0, offersAlways: false }];
    case "bad":
      return [{ ...base, state: "mismatch", warns: true, known: tr ? "Ofis Bilgisayarı" : "Office PC", name: tr ? "Ofis Bilgisayarı" : "Office PC", ip: "192.168.1.77", offersAlways: false }];
    case "old":
      return [{ ...base, kind: "file", state: "unknown", warns: true, known: null, name: "ESKI-PC", items: [base.items[1]], files: 1, bytes: 1.2 * MB, offersAlways: false, note: { kind: "window", files: 19, seconds: 60 } }];
    case "plain":
      return [{ ...base, state: "unverified", warns: true, plain: true }];
    case "plainsend":
      return [{ id: "c1", kind: "plain", name: tr ? "Ofis Bilgisayarı" : "Office PC", ip: "192.168.1.24" }];
    case "certificate":
      return [{ id: "c1", kind: "certificate", name: tr ? "Ofis Bilgisayarı" : "Office PC", ip: "192.168.1.24", code: "7F3A 91C2 08DE B45E", before: null }];
    case "moved":
      return [{ id: "c1", kind: "certificate", name: tr ? "Dizüstü" : "Laptop", ip: "192.168.1.24", code: null, before: tr ? "Ofis Bilgisayarı" : "Office PC" }];
    case "message":
      return [{ id: "m1", kind: "message", name: tr ? "Dizüstü" : "Laptop", ip: "192.168.1.31", text: tr ? "Toplantı bağlantısı:\nhttps://example.com/toplanti\n\nSaat 14.00'te görüşelim." : "The meeting link:\nhttps://example.com/meeting\n\nSee you at 2 pm." }];
    default:
      return [];
  }
}

function wave(seed: number, top: number): number[] {
  return Array.from({ length: 120 }, (_, i) => Math.max(0, top * (0.72 + 0.2 * Math.sin((i + seed) / 7) + 0.08 * Math.sin((i * seed) / 3))));
}

export const UPDATE_SCENES = ["none", "offer", "downloading", "ready", "failed", "installing", "updated", "mandatory"] as const;
export type UpdateScene = (typeof UPDATE_SCENES)[number];

/** Made-up notes of three versions in the server's "version\nnote" block form (2.0.0 is the running one: left out). */
const NOTES = [
  "2.0.2",
  "- Hız grafiğinde kalan süre daha doğru.",
  "- Büyük klasörler daha hızlı listeleniyor.",
  "",
  "2.0.1",
  "- Eşitlenen klasör çıkarılıp takılınca kendiliğinden sürüyor.",
  "",
  "2.0.0",
  "- Yeni tasarım.",
].join("\n");

/** The update status of a scene; `busy` = files are on their way (what a downloaded update then waits for). */
export function updateState(scene: UpdateScene, busy: boolean): UpdateStatus {
  const u: UpdateStatus = {
    current: "2.0.0", offer: { version: "2.0.2", notes: NOTES, size: 14_889_779, mandatory: scene === "mandatory" }, phase: { state: "idle" },
    done: 0, total: 0, waitingFor: "", updatedFrom: "", dev: false,
  };
  if (scene === "none") u.offer = null;
  if (scene === "updated") Object.assign(u, { offer: null, current: "2.0.2", updatedFrom: "2.0.0" });
  if (scene === "downloading") Object.assign(u, { phase: { state: "downloading" }, done: 6_396_313, total: 14_889_779, waitingFor: busy ? "session" : "" });
  if (scene === "ready") Object.assign(u, { phase: { state: "ready" }, waitingFor: busy ? "session" : "window" });
  if (scene === "installing") u.phase = { state: "installing" };
  if (scene === "failed") u.phase = { state: "failed", error: "checksum" };
  return u;
}

/** `&phone=1` = sharing is on, `&phone=2` = a phone is there and files wait for it. The QR code is a drawing only. */
function phone(tr: boolean, busy: boolean): WebView {
  let path = "";
  const eye = (x: number, y: number) => (path += `M${x} ${y}h7v7h-7zM${x + 1} ${y + 1}v5h5v-5zM${x + 2} ${y + 2}h3v3h-3z`);
  for (let i = 0; i < 33 * 33; i++) {
    const [x, y] = [i % 33, Math.floor(i / 33)];
    if ((x < 8 && y < 8) || (x > 24 && y < 8) || (x < 8 && y > 24)) continue;
    if ((x * 7 + y * 13 + ((x * y) % 5) * 3) % 7 < 3) path += `M${x} ${y}h1v1h-1z`;
  }
  eye(0, 0), eye(26, 0), eye(0, 26);
  const link = (ip: string) => ({ ip, address: `${ip}:38530`, url: `http://${ip}:38530/x/`, qr: { size: 33, path } });
  return {
    links: busy ? [link("192.168.1.20"), link("10.8.0.3")] : [link("192.168.1.20")],
    code: "483920",
    items: busy ? [{ id: 1, name: tr ? "Tatil Fotoğrafları.zip" : "Holiday Photos.zip", size: 740 * MB, folder: true, files: 248 }, { id: 2, name: tr ? "rapor.pdf" : "report.pdf", size: 12 * MB, folder: false, files: 1 }] : [],
    text: busy ? "https://example.com/toplanti" : "",
    visitors: busy ? [{ name: "iPhone", ip: "192.168.1.44" }] : [],
  };
}

/** `&remote=up|relay|away|failed|off` = how the paired device is reached. */
function remote(q: URLSearchParams, tr: boolean, now: number): RemoteView {
  const kind = q.get("remote") ?? "up";
  const state = ({ relay: "up", away: "waiting" } as Record<string, RemoteDevice["state"]>)[kind] ?? (kind as RemoteDevice["state"]);
  return {
    on: kind !== "off", pairing: null, relayKey: kind === "relay",
    devices: q.get("empty") === "1" ? [] : [{ fingerprint: "d", key: "127.77.12.40:38619", name: tr ? "Okul Dizüstü" : "School Laptop", since: new Date(now - 9 * 86_400_000).toISOString(), state, road: state === "up" ? (kind === "relay" ? "relay" : "direct") : null, delay: state === "up" ? 24 : null, trouble: state === "failed" ? "remote_udp" : null, own: true }],
  };
}

export function createMock(query: string): Backend {
  const q = new URLSearchParams(query);
  const langPref = (q.get("lang") as LangPref | null) ?? "auto";
  const lang = resolveLang(langPref, detectSystemLang(navigator.language));
  const tr = lang === "tr";
  const now = Date.now();
  const empty = q.get("empty") === "1";
  const quiet = empty || q.get("quiet") === "1";
  const settings: SettingsView = {
    firstRun: q.get("first") === "1", deviceName: "", startMinimized: true, notifications: true, sounds: false, downloadFolder: "D:\\İndirilenler", port: 38520, speedLimit: 0, maxConcurrent: 3,
    autoOpen: false, overwrite: false, autoResume: true, theme: (q.get("theme") as ThemeMode | null) ?? "system", language: langPref, accent: (q.get("accent") as Accent | null) ?? "cyan",
    design: (q.get("design") as Design | null) ?? "neumorphic", logging: true, autoUpdateCheck: true, autoUpdateInstall: false, encrypt: true, acceptAnyone: false, remote: true, dismissedNotice: "", autostart: true, shellMenu: false,
  };
  const syncs: SyncView[] = quiet && q.get("tab") !== "sync" ? [] : [
    { id: "s1", folder: "D:\\Projeler\\Çizimler", name: "Çizimler", fingerprint: "a", device: tr ? "Ofis Bilgisayarı" : "Office PC", enabled: true, last_run: new Date(now - 240_000).toISOString(), last_error: null, state: "up_to_date" },
    { id: "s2", folder: "D:\\Fotoğraflar", name: "Fotoğraflar", fingerprint: "b", device: "NAS-Yedek", enabled: true, last_run: null, last_error: null, state: "device_away" },
    { id: "s3", folder: "E:\\Notlar", name: "Notlar", fingerprint: "c", device: tr ? "Dizüstü" : "Laptop", enabled: false, last_run: null, last_error: null, state: "off" },
  ];
  const trusted: TrustedView[] = [
    { fingerprint: "a", name: tr ? "Ofis Bilgisayarı" : "Office PC", ip: "192.168.1.24", pinned: true, autoAccept: true, plain: false, lastSeen: now - 60_000 },
    { fingerprint: "b", name: tr ? "Dizüstü" : "Laptop", ip: "192.168.1.31", pinned: true, autoAccept: false, plain: true, lastSeen: now - 640_000 },
    { fingerprint: "c", name: "ESKI-PC", ip: "192.168.1.90", pinned: false, autoAccept: false, plain: false, lastSeen: now - 9 * 86_400_000 },
  ];
  const app: AppView = {
    rev: 1, version: "2.0.0", lang, settings, readOnly: q.get("readonly") === "1",
    me: { name: tr ? "Masaüstü" : "Desktop", folder: settings.downloadFolder, port: 38520, addresses: ["192.168.1.20"], trouble: q.get("trouble") === "1" ? "listen|Port kullanımda (38520)." : "", code: "3F9A 11C0 A4BB CCDD" },
    devices: empty ? [] : devices(tr, now),
    transfers: quiet ? [] : transfers(tr, now),
    speed: quiet ? { sent: Array(120).fill(0), received: Array(120).fill(0) } : { sent: wave(3, 96 * MB), received: wave(11, 24 * MB).map((v, i) => (i < 84 ? 0 : v)) },
    asks: asks(q.get("ask"), tr), syncs, trusted: empty ? [] : trusted, web: q.get("phone") ? phone(tr, q.get("phone") === "2") : null, remote: remote(q, tr, now),
    notice: q.get("notice") === "1" ? { id: "n1", text: tr ? "Cumartesi 02.00 ile 03.00 arasında güncelleme sunucusu bakımda." : "The update server is down for maintenance on Saturday, 2 to 3 am.", url: "https://example.com", level: "info" } : null,
    dataDir: "C:\\Users\\Kullanıcı\\AppData\\Local\\TransferTCP",
  };
  const stateCbs = new Set<(s: AppView) => void>();
  const pulseCbs = new Set<(s: SpeedView) => void>();
  const notifyCbs = new Set<(t: Toast) => void>();
  const send = () => {
    app.rev++;
    const copy = structuredClone(app);
    stateCbs.forEach((cb) => cb(copy));
  };

  const scenes = UPDATE_SCENES as readonly string[];
  const scene = q.get("offer") === "1" ? "offer" : scenes.includes(q.get("update") ?? "") ? (q.get("update") as UpdateScene) : "none";
  let update = updateState(scene, q.get("busy") === "1");

  const toastOf = (kind: string): Toast | null => {
    const t = (k: Toast["kind"], key: string, arg: string, action: string): Toast => ({ seq: 1, kind: k, key, arg, action, path: "", ms: 60_000 });
    const what = `${tr ? "rapor.pdf" : "report.pdf"}|2\u0001${tr ? "Ofis Bilgisayarı" : "Office PC"}`;
    if (kind === "received" || kind === "1") return t("success", "received", what, "folder");
    if (kind === "update") return t("info", "updated_to", "2.0.2", "");
    if (kind === "error") return t("error", "send_failed", what, "show");
    return null;
  };
  if (q.get("toast")) setTimeout(() => notifyCbs.forEach((cb) => cb(toastOf(q.get("toast")!)!)), 500);

  // `&come=1`: a device that is away comes back after a moment
  if (q.get("come") === "1") setTimeout(() => {
    const d = app.devices.find((x) => !x.online);
    if (d) d.online = true;
    send();
  }, 1500);

  // things move a little, so that the page is seen alive (never in a test: a running timer would keep Node open)
  if (typeof window !== "undefined" && !quiet && q.get("still") !== "1") {
    setInterval(() => {
      for (const t of app.transfers) {
        if (t.status !== "transferring") continue;
        t.done = Math.min(t.size, t.done + t.speed / 2);
        t.speed *= 0.97 + Math.random() * 0.06;
        t.eta = Math.ceil((t.size - t.done) / t.speed);
        if (t.done >= t.size) Object.assign(t, { status: "completed", verified: true, ended: Date.now(), speed: 0, eta: null, completed: t.files });
      }
      const sum = (d: string) => app.transfers.filter((t) => t.status === "transferring" && t.direction === d).reduce((n, t) => n + t.speed, 0);
      app.speed = { sent: [...app.speed.sent.slice(1), sum("send")], received: [...app.speed.received.slice(1), sum("receive")] };
      pulseCbs.forEach((cb) => cb(app.speed));
      send();
    }, 500);
  }

  const answers: Partial<Record<Command, (a: Record<string, unknown>) => unknown>> = {
    get_state: () => structuredClone(app),
    set_setting: (a) => {
      (settings as unknown as Record<string, unknown>)[a.key as string] = a.value;
      if (a.key === "language") app.lang = resolveLang(a.value as LangPref, detectSystemLang(navigator.language));
      if (a.key === "dismissedNotice") app.notice = null;
      send();
    },
    set_autostart: (a) => void ((settings.autostart = a.enabled as boolean), send()),
    set_shell_menu: (a) => void ((settings.shellMenu = a.enabled as boolean), send()),
    take_outbox: () => [],
    describe_paths: (a) => (a.paths as string[]).map((p, i) => ({ path: p, name: p.split("\\").pop(), folder: !/\.\w+$/.test(p), size: /\.\w+$/.test(p) ? (i + 1) * 7.3 * MB : null })),
    pick_paths: (a) => (a.folder ? ["D:\\Projeler\\Çizimler"] : ["D:\\rapor.pdf", "D:\\kapak.png"]),
    pick_folder: () => "D:\\Projeler\\Çizimler",
    transfer_files: (a) => filesOf(a.id as string, tr),
    copy_checksums: (a) => app.transfers.find((t) => t.id === a.id)?.files ?? 1,
    scan: () => new Promise((r) => setTimeout(() => r(3), 1500)),
    remote_show: () => {
      app.remote.pairing = { code: "K7Q-F29", secondsLeft: 86_340, state: "waiting", error: null };
      send();
      return app.remote.pairing.code;
    },
    remote_type: () => {
      app.remote.pairing = { code: "", secondsLeft: 60, state: "waiting", error: null };
      send();
      setTimeout(() => ((app.remote.pairing = { code: "", secondsLeft: 40, state: "failed", error: "remote_nobody" }), send()), 1800);
    },
    remote_cancel: () => void ((app.remote.pairing = null), send()),
    remote_own: (a) => {
      const d = app.remote.devices.find((x) => x.fingerprint === a.fingerprint);
      if (d) d.own = a.on as boolean;
      send();
      return true;
    },
    remote_remove: (a) => {
      app.remote.devices = app.remote.devices.filter((d) => d.fingerprint !== a.fingerprint);
      send();
      return true;
    },
    add_device: () => new Promise((_, no) => setTimeout(() => no("device_not_found"), 900)),
    cancel_transfer: (a) => {
      const t = app.transfers.find((x) => x.id === a.id);
      if (t) Object.assign(t, { status: "cancelled", ended: Date.now(), retryable: t.direction === "send" });
      send();
    },
    pause_transfer: (a) => {
      const t = app.transfers.find((x) => x.id === a.id);
      if (t) t.status = a.paused ? "paused" : "transferring";
      send();
    },
    clear_transfers: (a) => {
      app.transfers = app.transfers.filter((t) => (a.id ? t.id !== a.id : t.ended === null));
      send();
    },
    web_start: () => void ((app.web ??= phone(tr, false)), send()),
    web_stop: () => void ((app.web = null), send()),
    web_remove: (a) => {
      if (app.web) app.web.items = app.web.items.filter((i) => i.id !== a.id);
      send();
    },
    web_text: (a) => {
      if (app.web) app.web.text = a.text as string;
    },
    pasted_files: () => [],
    star_device: (a) => {
      const d = app.devices.find((x) => x.key === a.key);
      if (d) d.favorite = a.on as boolean;
      send();
    },
    answer: (a) => {
      app.asks = app.asks.filter((x) => x.id !== a.id);
      send();
      return true;
    },
    history: (a) => ({ rows: empty ? [] : history(tr, now).filter((h) => !a.search || (h.name + h.device + (h.text ?? "")).toLowerCase().includes((a.search as string).toLowerCase())), more: false }),
    open_path: () => "opened",
    get_update: () => structuredClone(update),
    check_update_now: () => (update.offer ? `offer:${update.offer.version}` : "up_to_date"),
    start_update: () => {
      if (!update.offer) throw "no_offer";
      update = updateState("downloading", false);
    },
    install_update_now: () => {
      if (update.phase.state !== "ready") return false;
      update = updateState("installing", false);
      return true;
    },
    decline_update: () => update.offer !== null,
    notice_state: (): NoticeView => ({ toast: toastOf(q.get("toast") ?? ""), asks: app.asks, theme: settings.theme, style: settings.design, lang: settings.language, accent: settings.accent }),
    tray_menu_state: () => menuStateFrom(app, q.get("window") !== "hidden", update.offer?.version ?? null),
  };

  const on = <T,>(set: Set<(v: T) => void>) => async (cb: (v: T) => void) => {
    set.add(cb);
    return () => void set.delete(cb);
  };
  const never = async () => () => {};
  return {
    call: async (cmd, args) => answers[cmd]?.((args ?? {}) as Record<string, unknown>) ?? null,
    onState: on(stateCbs),
    onPulse: on(pulseCbs),
    onNotify: on(notifyCbs),
    onOutbox: never,
    onDrag: never,
    onUpdate: never,
    onOpenUpdate: never,
    onOpenSettings: never,
    onNotice: never,
    onMenu: never,
  };
}
