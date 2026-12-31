/**
 * What the app sends to the page and takes from it (src-tauri/src/appstate.rs `view`, groups.rs, commands.rs). Rust
 * is the source; tests/ui.test.mjs checks the names on both sides.
 */
export type ThemeMode = "system" | "dark" | "light";
export type LangPref = "auto" | "tr" | "en";
export type Design = "neumorphic" | "glass";
export type Accent = "cyan" | "blue" | "teal" | "indigo" | "violet" | "rose" | "orange" | "red" | "green" | "yellow";

/** Settings as the window names them (appstate.rs `KEYS`). */
export interface SettingsView {
  firstRun: boolean;
  deviceName: string;
  startMinimized: boolean;
  notifications: boolean;
  sounds: boolean;
  /** "" = the Windows Downloads folder. */
  downloadFolder: string;
  port: number;
  /** Bytes per second, 0 = no limit. */
  speedLimit: number;
  maxConcurrent: number;
  autoOpen: boolean;
  overwrite: boolean;
  autoResume: boolean;
  theme: ThemeMode;
  language: LangPref;
  accent: Accent;
  design: Design;
  logging: boolean;
  autoUpdateCheck: boolean;
  autoUpdateInstall: boolean;
  encrypt: boolean;
  acceptAnyone: boolean;
  /** Paired devices are looked for over the internet. */
  remote: boolean;
  dismissedNotice: string;
  autostart: boolean;
  shellMenu: boolean;
}

export interface DeviceView {
  /** "ip:port" */
  key: string;
  /** The user's own name for it, or the one it announces. */
  name: string;
  announced: string;
  custom: boolean;
  hostname: string;
  ip: string;
  port: number;
  online: boolean;
  manual: boolean;
  favorite: boolean;
  /** Local time, "2026-12-21T14:05:00.123456". */
  lastSeen: string | null;
  /** Its certificate is known: a folder can be kept in sync with it. */
  syncable: boolean;
  /** Paired with a code and outside this network; `ip` is then an address on this computer that means nothing to the user. */
  remote: boolean;
}

/** A device paired with a code (`RemoteView.devices`); `key` is its card in the device list. */
export interface RemoteDevice {
  fingerprint: string;
  key: string;
  name: string;
  since: string;
  state: "off" | "waiting" | "connecting" | "up" | "failed";
  /** While it is up: in the same network, straight through the routers, or over the server. */
  road: "near" | "direct" | "relay" | null;
  /** Milliseconds there and back when the tunnel came up. */
  delay: number | null;
  /** Why it failed: a key of the dictionary. */
  trouble: string | null;
  /** The user's own computer as well: the two share the key of the way over the server. */
  own: boolean;
}

export interface RemoteView {
  on: boolean;
  devices: RemoteDevice[];
  /** A code is out (`code`), or the other computer's was typed (`code` is empty). `error`: it ended with this; `note`: it goes
   *  on, but this is in the way at the moment. */
  pairing: { code: string; secondsLeft: number; state: "waiting" | "connecting" | "failed"; error: string | null; note?: string | null } | null;
  /** The key of the way over the server is there (it is never shown again). */
  relayKey: boolean;
}

export type TransferStatus = "pending" | "connecting" | "transferring" | "paused" | "waiting" | "completed" | "failed" | "cancelled";

/** Everything sent in one go is one card. */
export interface Transfer {
  id: string;
  direction: "send" | "receive";
  device: string;
  ip: string;
  title: string;
  folder: boolean;
  files: number;
  completed: number;
  failed: number;
  cancelled: number;
  size: number;
  done: number;
  speed: number;
  eta: number | null;
  status: TransferStatus;
  queued: boolean;
  /** The other side's user has not answered yet. */
  awaiting: boolean;
  sync: boolean;
  verified: boolean;
  current: string | null;
  error: string | null;
  path: string;
  started: number | null;
  ended: number | null;
  retryable: boolean;
}

export interface FileRow {
  id: string;
  name: string;
  relative: string | null;
  size: number;
  done: number;
  status: TransferStatus;
  error: string | null;
  path: string;
}

/** Bytes per second, one point every half second, the newest last. */
export interface SpeedView {
  sent: number[];
  received: number[];
}

export interface AskItem {
  name: string;
  size: number;
  files: number;
  folder: boolean;
}

/** Somebody wants to send: a file or folder of an old version ("file"), a list ("offer"), or a text. */
export interface IncomingAsk {
  id: string;
  kind: "file" | "offer" | "text";
  name: string;
  /** The name the device gives itself, when the known name is another one. */
  announced: string | null;
  ip: string;
  state: "verified" | "legacy" | "moved" | "unknown" | "mismatch" | "cert_changed" | "unverified";
  warns: boolean;
  known: string | null;
  items: AskItem[];
  more: number;
  files: number;
  bytes: number;
  sync: boolean;
  offersAlways: boolean;
  /** We ask for encryption, the sender has it turned off. */
  plain: boolean;
  /** What a yes also covers with an old version (it asks file by file). */
  note: { kind: "folder"; files: number } | { kind: "window"; files: number; seconds: number } | null;
  secondsLeft: number;
}
export interface CertificateAsk {
  id: string;
  kind: "certificate";
  name: string;
  ip: string;
  code: string | null;
  /** Set: another device had this address until now (its name), and nothing is wrong with the certificate. */
  before: string | null;
}
/** We send with encryption on, the receiver has it turned off: send unencrypted? */
export interface PlainAsk {
  id: string;
  kind: "plain";
  name: string;
  ip: string;
}
export interface MessageAsk {
  id: string;
  kind: "message";
  name: string;
  ip: string;
  text: string;
}
export type Ask = IncomingAsk | CertificateAsk | PlainAsk | MessageAsk;

export interface SyncView {
  id: string;
  folder: string;
  name: string;
  fingerprint: string;
  device: string;
  enabled: boolean;
  last_run: string | null;
  last_error: string | null;
  state: "off" | "up_to_date" | "soon" | "running" | "device_away" | "folder_missing" | "failed";
}

export interface TrustedView {
  fingerprint: string;
  name: string;
  ip: string;
  /** Verified over an encrypted connection. */
  pinned: boolean;
  autoAccept: boolean;
  /** Unencrypted transfers are allowed without a question (at its known address). */
  plain: boolean;
  lastSeen: number | null;
}

export interface Notice {
  id: string;
  text: string;
  url: string;
  level: string;
}

/** Sharing with a phone's browser ("Telefonla Paylaş"). */
export interface WebView {
  /** One for each of this computer's addresses, the likely one first. */
  links: { ip: string; address: string; url: string; qr: { size: number; path: string } | null }[];
  /** Six digits for browsers without a camera; null after too many wrong tries. */
  code: string | null;
  items: { id: number; name: string; size: number; folder: boolean; files: number }[];
  /** Shown on the phone, ready to be copied. */
  text: string;
  /** Pages that are open now. */
  visitors: { name: string; ip: string }[];
}

export interface AppView {
  rev: number;
  version: string;
  lang: "tr" | "en";
  settings: SettingsView;
  /** The settings file cannot be read: nothing is saved over it. */
  readOnly: boolean;
  me: {
    name: string;
    folder: string;
    /** 0 = not listening. */
    port: number;
    addresses: string[];
    /** "" | "listen|<why>" | "engine|<why>" */
    trouble: string;
    /** What another computer shows when it asks about this one's identity. */
    code: string;
  };
  devices: DeviceView[];
  transfers: Transfer[];
  speed: SpeedView;
  asks: Ask[];
  syncs: SyncView[];
  trusted: TrustedView[];
  /** null = off. */
  web: WebView | null;
  remote: RemoteView;
  notice: Notice | null;
  dataDir: string;
}

export interface HistoryRow {
  id: string;
  name: string;
  path: string | null;
  size: number;
  ip: string;
  device: string;
  direction: "send" | "receive";
  status: string;
  done: number;
  started: string | null;
  ended: string | null;
  speed: number;
  error: string | null;
  verified: boolean;
  kind: "file" | "text";
  text: string | null;
}

export interface PathInfo {
  path: string;
  name: string;
  folder: boolean;
  size: number | null;
}

/** Files dragged over the window: where they are (CSS px) and, when they were let go, what they are. */
export interface DragState {
  type: "over" | "drop" | "leave";
  x: number;
  y: number;
  paths: string[];
}

export interface Toast {
  seq: number;
  kind: "info" | "success" | "warn" | "error";
  /** A dictionary key; `arg` fills it (tr.ts `notice`). */
  key: string;
  arg: string;
  /** "" | "update" | "show" | "folder" */
  action: string;
  path: string;
  ms: number;
}

/** The desktop notice window (lib.rs `notice_view`). */
export interface NoticeView {
  toast: Toast | null;
  asks: Ask[];
  theme: ThemeMode;
  style: Design;
  lang: LangPref;
  accent: Accent;
}

/** What the tray menu shows: "tt://menu-state" while it may be open, "tt://menu-shown" when it has just appeared. */
export interface TrayMenuState {
  windowVisible: boolean;
  active: number;
  offer: string | null;
  theme: ThemeMode;
  style: Design;
  lang: LangPref;
  accent: Accent;
}

// ---------------------------------------------------------------- updates (updatestate.rs, the family's shape)

export interface UpdateOffer {
  version: string;
  /** Plain text as the server wrote it; may hold several versions as "version\nnote" blocks (updates.ts splitNotes). */
  notes: string;
  size: number | null;
  /** The server wants it installed (never while files are on their way). */
  mandatory: boolean;
}

export type UpdatePhaseState = "idle" | "downloading" | "ready" | "installing" | "failed";

export interface UpdateStatus {
  current: string;
  offer: UpdateOffer | null;
  phase: { state: UpdatePhaseState; error?: string };
  done: number;
  total: number;
  /** "session" = files are on their way or a question is open; "window" = the window is open (automatic install). */
  waitingFor: "" | "session" | "window";
  updatedFrom: string;
  dev: boolean;
}
