/**
 * Numbers, sizes and times for the UI (pure; tested with node --test). Turkish writes "1,2 GB" and "%45", English
 * "1.2 GB" and "45%".
 */
import { fill, t, type Lang } from "./i18n";

const local = (s: string, lang: Lang): string => (lang === "tr" ? s.replace(".", ",") : s);

/** The percent sign around a number that is already written out. */
export function pctText(value: number | string, lang: Lang): string {
  return lang === "tr" ? `%${value}` : `${value}%`;
}

const UNITS = ["B", "KB", "MB", "GB", "TB"];

/** "800 B", "512 KB", "10,4 MB", "1,25 GB": three digits at most, no needless zeros after big numbers. */
export function size(bytes: number, lang: Lang): string {
  if (!Number.isFinite(bytes) || bytes < 0) return "—";
  let n = bytes;
  let unit = 0;
  // 1023.9 KB must not become "1024 KB"
  while (n >= 999.5 && unit < UNITS.length - 1) {
    n /= 1024;
    unit++;
  }
  const digits = unit < 2 ? 0 : n < 10 ? 2 : n < 100 ? 1 : 0;
  return `${local(n.toFixed(digits), lang)} ${UNITS[unit]}`;
}

/** "84,2 MB/sn" / "84.2 MB/s". */
export function rate(bytesPerSecond: number, lang: Lang): string {
  return `${size(Math.max(0, bytesPerSecond), lang)}/${lang === "tr" ? "sn" : "s"}`;
}

/** "8 sn", "2 dk 15 sn", "1 sa 3 dk", "2 gün": at most two units. */
export function duration(seconds: number, lang: Lang): string {
  const s = Math.max(0, Math.round(seconds));
  const u = lang === "tr" ? { s: "sn", m: "dk", h: "sa", d: "gün" } : { s: "s", m: "min", h: "h", d: "d" };
  if (s < 60) return `${s} ${u.s}`;
  if (s < 3600) return `${Math.floor(s / 60)} ${u.m}${s % 60 && s < 600 ? ` ${s % 60} ${u.s}` : ""}`;
  if (s < 86400) return `${Math.floor(s / 3600)} ${u.h}${Math.floor((s % 3600) / 60) ? ` ${Math.floor((s % 3600) / 60)} ${u.m}` : ""}`;
  return `${Math.floor(s / 86400)} ${u.d}`;
}

/** Whole percent, never 100 before the last byte. */
export function percent(done: number, total: number): number {
  if (total <= 0) return 0;
  return done >= total ? 100 : Math.min(99, Math.floor((done / total) * 100));
}

/** A time from the app: milliseconds, or local text as the database keeps it ("2026-12-21T14:05:00.123456"). */
export function toMs(at: number | string | null | undefined): number {
  if (typeof at === "number") return at;
  if (!at) return 0;
  const ms = Date.parse(at.replace(" ", "T").replace(/(\.\d{3})\d+/, "$1"));
  return Number.isFinite(ms) ? ms : 0;
}

/** "az önce", "5 dk önce", "3 sa önce", "dün", "2 gün önce", "11 Ara" (a week and more). */
export function ago(at: number | string | null, nowMs: number, lang: Lang): string {
  const ms = toMs(at);
  if (!ms) return "";
  const s = Math.max(0, Math.floor((nowMs - ms) / 1000));
  if (s < 60) return t(lang, "ago_now");
  if (s < 3600) return fill(t(lang, "ago_min"), { n: Math.floor(s / 60) });
  if (s < 86400) return fill(t(lang, "ago_hour"), { n: Math.floor(s / 3600) });
  if (s < 2 * 86400) return t(lang, "ago_yesterday");
  if (s < 7 * 86400) return fill(t(lang, "ago_day"), { n: Math.floor(s / 86400) });
  return new Intl.DateTimeFormat(lang === "tr" ? "tr-TR" : "en-GB", { day: "numeric", month: "short", year: s > 300 * 86400 ? "numeric" : undefined }).format(ms);
}

/** The day a history line belongs to: "Bugün", "Dün", "21 Aralık 2026". */
export function dayOf(at: number | string | null, nowMs: number, lang: Lang): string {
  const ms = toMs(at);
  if (!ms) return "—";
  const start = (v: number) => new Date(v).setHours(0, 0, 0, 0);
  const days = Math.round((start(nowMs) - start(ms)) / 86400_000);
  if (days === 0) return t(lang, "today");
  if (days === 1) return t(lang, "yesterday");
  return new Intl.DateTimeFormat(lang === "tr" ? "tr-TR" : "en-GB", { day: "numeric", month: "long", year: "numeric" }).format(ms);
}

/** "14.05" / "14:05" */
export function clock(at: number | string | null, lang: Lang): string {
  const ms = toMs(at);
  return ms ? new Intl.DateTimeFormat(lang === "tr" ? "tr-TR" : "en-GB", { hour: "2-digit", minute: "2-digit" }).format(ms) : "";
}

/** The last part of a path ("C:\\a\\b.json" → "b.json"). */
export function baseName(path: string): string {
  return path.split(/[\\/]/).filter(Boolean).pop() ?? path;
}

export type FileKind = "image" | "video" | "music" | "archive" | "app" | "file";

/** The drawing a file gets, by its extension. */
export function fileKind(name: string): FileKind {
  const ext = /\.([^.]+)$/.exec(name.toLowerCase())?.[1] ?? "";
  if (/^(jpe?g|png|gif|webp|bmp|heic|heif|avif|svg|tiff?|raw|cr2|nef|dng)$/.test(ext)) return "image";
  if (/^(mp4|mkv|mov|avi|webm|wmv|m4v|mts|ts|3gp|flv)$/.test(ext)) return "video";
  if (/^(mp3|wav|flac|m4a|aac|ogg|opus|wma)$/.test(ext)) return "music";
  if (/^(zip|rar|7z|tar|gz|bz2|xz|iso)$/.test(ext)) return "archive";
  if (/^(exe|msi|apk|dmg|msix|appx)$/.test(ext)) return "app";
  return "file";
}

/** The one or two letters on a device's tile: "MUSTAFA-PC" → "MP", "ofis" → "O". */
export function initials(name: string): string {
  const words = name.split(/[\s\-_.()]+/).filter((w) => /[\p{L}\p{N}]/u.test(w));
  const first = [...(words[0] ?? "?")][0] ?? "?";
  const second = words.length > 1 ? ([...words[words.length - 1]][0] ?? "") : "";
  return (first + second).toLocaleUpperCase("tr-TR");
}

/** A number that always belongs to the same name (FNV-1a), whatever its letter case. */
export function nameHue(name: string): number {
  let h = 0x811c9dc5;
  for (const c of name.trim().toLowerCase()) h = Math.imul(h ^ (c.codePointAt(0) ?? 0), 0x01000193) >>> 0;
  return h;
}

/** A pairing code while it is typed: `K7Q-F29`. A longer one, of an earlier version, in groups of four. */
export function grouped(typed: string): string {
  const plain = typed.toLocaleUpperCase("en").replace(/İ/g, "I").replace(/[^A-Z0-9]/g, "").slice(0, 16);
  return plain.match(plain.length > 6 ? /.{1,4}/g : /.{1,3}/g)?.join("-") ?? "";
}
