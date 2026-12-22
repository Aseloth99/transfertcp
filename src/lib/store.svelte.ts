/**
 * The UI's copy of the app's state. The app owns everything (settings, devices, transfers); the window shows the last
 * AppView it got and sends changes back. A changed setting shows at once and is saved at once; until the app has
 * answered for it, the states that arrive meanwhile do not overwrite it.
 */
import type { AppView, DeviceView, DragState, SettingsView, SpeedView, Toast } from "./api";
import type { Lang } from "./i18n";
import { call, errorKey, onDrag, onNotify, onOpenSettings, onOutbox, onPulse, onState, type Command } from "./backend";
import { detectSystemLang, resolveAccent, resolveDesign, resolveLang, resolveTheme } from "./prefs";

export type View = "main" | "settings";
export type Section = "general" | "transfer" | "security" | "update" | "about";
export const SECTIONS: readonly Section[] = ["general", "transfer", "security", "update", "about"];
export type Tab = "transfers" | "history" | "sync";
export const TABS: readonly Tab[] = ["transfers", "history", "sync"];

/** The dialog over the window (questions from other devices have their own place, Questions.svelte). */
export type Panel =
  | { kind: "pick"; paths: string[] }
  | { kind: "text"; devices: string[]; text?: string }
  | { kind: "add" }
  | { kind: "rename"; device: string }
  | { kind: "sync"; folder: string; device: string }
  | { kind: "phone" }
  | null;

/** A notice at the bottom of the window. */
export interface WindowToast {
  seq: number;
  kind: Toast["kind"];
  /** A dictionary key (filled with `arg`), a sentence of the core, or a ready text. */
  text: string;
  arg: string;
  action: string;
  actionLabel: string;
  path: string;
  ms: number;
}

/** The card under the devices, as a place to drop files. */
export const PHONE = "phone";

let toastSeq = 1;

class Store {
  app = $state.raw<AppView | null>(null);
  /** The settings as shown (may be ahead of `app.settings` while a save is on its way). */
  settings = $state<SettingsView | null>(null);
  speed = $state.raw<SpeedView>({ sent: [], received: [] });
  systemDark = $state(false);
  systemLang: Lang = detectSystemLang(typeof navigator !== "undefined" ? navigator.language : "");
  view = $state<View>("main");
  section = $state<Section>("general");
  tab = $state<Tab>("transfers");
  /** The devices the send bar sends to ("ip:port"): one, or several (Ctrl or Shift and a click). */
  targets = $state<string[]>([]);
  /** Where a Shift+click begins. */
  #anchor = "";
  panel = $state<Panel>(null);
  /** Files are being dragged over the window; `over` = the device card under the pointer. */
  dragging = $state(false);
  over = $state<string | null>(null);
  /** Ticks every second while something moves, else every 20 s: "5 min ago" and the questions follow it. */
  now = $state(Date.now());
  toast = $state<WindowToast | null>(null);

  lang = $derived<Lang>(this.app?.lang ?? resolveLang(this.settings?.language ?? "auto", this.systemLang));
  theme = $derived<"dark" | "light">(resolveTheme(this.settings?.theme ?? "system", this.systemDark));
  design = $derived(resolveDesign(this.settings?.design));
  accent = $derived(resolveAccent(this.settings?.accent));
  chosen = $derived<DeviceView[]>(this.app?.devices.filter((d) => this.targets.includes(d.key)) ?? []);
  active = $derived(this.app?.transfers.filter((t) => isActive(t.status)) ?? []);

  /** Sent, the app has not answered yet. */
  #sending: Partial<SettingsView> = {};
  #toastTimer: ReturnType<typeof setTimeout> | null = null;

  async init(): Promise<void> {
    if (typeof window !== "undefined" && window.matchMedia) {
      const mq = window.matchMedia("(prefers-color-scheme: dark)");
      this.systemDark = mq.matches;
      mq.addEventListener("change", (e) => (this.systemDark = e.matches));
    }
    setInterval(() => {
      const quick = this.active.length > 0 || (this.app?.asks.length ?? 0) > 0;
      if (quick || Date.now() - this.now >= 20_000) this.now = Date.now();
    }, 1000);
    await onState((s) => this.apply(s));
    await onPulse((s) => (this.speed = s));
    await onNotify((t) => this.showToast(t));
    await onOutbox(() => void this.takeOutbox());
    await onDrag((d) => this.drag(d));
    await onOpenSettings(() => {
      this.view = "settings";
      this.section = "general";
    });
    await this.refresh();
    await this.takeOutbox();
  }

  apply(s: AppView): void {
    this.app = s;
    this.speed = s.speed;
    this.settings = { ...s.settings, ...this.#sending };
    // a removed device is let go; the only one in sight is the target until the user picks another one
    const left = this.targets.filter((k) => s.devices.some((d) => d.key === k));
    if (left.length !== this.targets.length) this.targets = left;
    const online = s.devices.filter((d) => d.online);
    if (!left.length && online.length === 1) this.targets = [online[0].key];
  }

  /** A click on a device: only this one, this one too (Ctrl), or everything up to this one (Shift). */
  choose(key: string, how: "only" | "too" | "upto" = "only"): void {
    const keys = this.app?.devices.map((d) => d.key) ?? [];
    const from = keys.indexOf(this.#anchor);
    if (how === "upto" && from >= 0) {
      const to = keys.indexOf(key);
      this.targets = keys.slice(Math.min(from, to), Math.max(from, to) + 1);
      return;
    }
    this.#anchor = key;
    if (how === "too") this.targets = this.targets.includes(key) ? this.targets.filter((k) => k !== key) : [...this.targets, key];
    else this.targets = [key];
  }
  chooseOnline(): void {
    this.targets = this.app?.devices.filter((d) => d.online).map((d) => d.key) ?? [];
  }

  async refresh(): Promise<void> {
    try {
      this.apply(await call<AppView>("get_state"));
    } catch (e) {
      this.say("error", errorKey(e));
    }
  }

  /** Change one setting: shown at once, saved at once. */
  async set<K extends keyof SettingsView>(field: K, value: SettingsView[K]): Promise<boolean> {
    if (!this.settings) return false;
    this.settings = { ...this.settings, [field]: value };
    this.#sending = { ...this.#sending, [field]: value };
    let ok = true;
    try {
      if (field === "autostart") await call("set_autostart", { enabled: value });
      else if (field === "shellMenu") await call("set_shell_menu", { enabled: value });
      else await call("set_setting", { key: field, value });
    } catch (e) {
      ok = false;
      this.say("error", errorKey(e));
    }
    if (this.#sending[field] === value) {
      const rest = { ...this.#sending };
      delete rest[field];
      this.#sending = rest;
    }
    await this.refresh();
    return ok;
  }

  /** Run a command; a failure becomes a notice. Returns undefined on failure. */
  async run<T>(cmd: Command, args?: Record<string, unknown> | Uint8Array): Promise<T | undefined> {
    try {
      return await call<T>(cmd, args);
    } catch (e) {
      this.say("error", errorKey(e));
      return undefined;
    }
  }

  // ---------------------------------------------------------------- sending

  async send(keys: string[], paths: string[]): Promise<boolean> {
    if (!paths.length || !keys.length) return false;
    const n = await this.run<number>("send_files", { keys, paths });
    if (n === undefined) return false;
    this.view = "main";
    this.tab = "transfers";
    return true;
  }

  /** "Dosya" / "Klasör": to these devices, or to the ones chosen afterwards. */
  async pickAndSend(folder: boolean, keys: string[]): Promise<void> {
    const paths = await this.run<string[]>("pick_paths", { folder });
    if (!paths?.length) return;
    if (keys.length) await this.send(keys, paths);
    else this.panel = { kind: "pick", paths };
  }

  /** Puts files on the page for the phone (and opens it when it is off). */
  async share(paths: string[]): Promise<void> {
    if (!this.app?.web && (await this.run("web_start")) === undefined) return;
    if (paths.length) await this.run("web_add", { paths });
  }

  /** Ctrl+V: files copied in Explorer or a picture wait for a device; a text opens the text window. */
  async paste(text: string, picture: Blob | null): Promise<void> {
    const paths = (await this.run<string[]>("pasted_files")) ?? [];
    if (!paths.length && picture && !text) {
      const saved = await this.run<string>("paste_image", new Uint8Array(await picture.arrayBuffer()));
      if (saved) paths.push(saved);
    }
    if (paths.length) {
      this.view = "main";
      this.panel = { kind: "pick", paths };
    } else if (text.trim()) {
      this.view = "main";
      this.panel = { kind: "text", devices: this.#online(), text };
    }
  }

  /** The chosen devices that are there now. */
  #online(): string[] {
    return this.chosen.filter((d) => d.online).map((d) => d.key);
  }

  async copy(text: string): Promise<void> {
    if ((await this.run("copy_text", { id: "", text })) !== undefined) this.say("success", "textCopied", { ms: 1800 });
  }

  /** The SHA-256 of a card or of a line of the history. */
  async copySha(id: string): Promise<void> {
    const n = await this.run<number>("copy_checksums", { id });
    if (n) this.say("success", n > 1 ? "sha_copied_many" : "sha_copied", { arg: String(n), ms: 1800 });
  }

  async takeOutbox(): Promise<void> {
    const paths = await this.run<string[]>("take_outbox");
    if (!paths?.length) return;
    this.view = "main";
    const before = this.panel?.kind === "pick" ? this.panel.paths : [];
    this.panel = { kind: "pick", paths: [...new Set([...before, ...paths])] };
  }

  drag(d: DragState): void {
    if (d.type === "leave" || this.view !== "main") {
      this.dragging = false;
      this.over = null;
      return;
    }
    const card = document.elementFromPoint(d.x, d.y)?.closest<HTMLElement>("[data-device]");
    this.over = card?.dataset.device ?? null;
    if (d.type === "over") {
      this.dragging = true;
      return;
    }
    const to = this.over;
    this.dragging = false;
    this.over = null;
    if (to === PHONE || this.panel?.kind === "phone") {
      this.panel = { kind: "phone" };
      void this.share(d.paths);
    } else if (to) {
      void this.send([to], d.paths);
    } else if (this.panel?.kind === "pick") {
      this.panel = { kind: "pick", paths: [...new Set([...this.panel.paths, ...d.paths])] };
    } else if (this.panel) {
      return; // another dialog is open: nothing is sent behind it
    } else if (this.#online().length) void this.send(this.targets, d.paths);
    else this.panel = { kind: "pick", paths: d.paths };
  }

  // ---------------------------------------------------------------- notices

  /** A notice from the app (a dictionary key with its argument). */
  showToast(t: Toast): void {
    this.toast = { seq: toastSeq++, kind: t.kind, text: t.key, arg: t.arg, action: t.action === "show" ? "" : t.action, actionLabel: "", path: t.path, ms: t.ms || 4000 };
    this.#arm();
  }

  /** A notice of the window itself; `text` is a key or a ready sentence. */
  say(kind: Toast["kind"], text: string, extra: Partial<WindowToast> = {}): void {
    this.toast = { seq: toastSeq++, kind, text, arg: "", action: "", actionLabel: "", path: "", ms: kind === "error" ? 6000 : 3500, ...extra };
    this.#arm();
  }

  hideToast(): void {
    if (this.#toastTimer !== null) clearTimeout(this.#toastTimer);
    this.#toastTimer = null;
    this.toast = null;
  }

  /** Hovering a notice holds it; leaving it starts its time again. */
  holdToast(hold: boolean): void {
    if (hold) {
      if (this.#toastTimer !== null) clearTimeout(this.#toastTimer);
      this.#toastTimer = null;
    } else this.#arm();
  }

  #arm(): void {
    if (this.#toastTimer !== null) clearTimeout(this.#toastTimer);
    const seq = this.toast?.seq;
    this.#toastTimer = setTimeout(() => {
      if (this.toast?.seq === seq) this.toast = null;
    }, this.toast?.ms ?? 4000);
  }

  /** Window commands answer with nothing. */
  async win(cmd: "window_minimize" | "window_toggle_maximize" | "window_hide" | "window_start_drag" | "quit_app"): Promise<void> {
    try {
      await call(cmd);
    } catch {
      /* the window commands are best effort */
    }
  }
}

export const isActive = (s: string): boolean => s === "pending" || s === "connecting" || s === "transferring" || s === "paused" || s === "waiting";

export const store = new Store();
