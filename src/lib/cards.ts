/** What a transfer's card says about its state (pure; tested with node --test). */
import type { Ask, IncomingAsk, SyncView, Transfer } from "./api";
import { ago, duration, pctText, percent, size } from "./format";
import { fill, t as text, type Key, type Lang } from "./i18n";

export function stateText(t: Transfer, lang: Lang, autoResume: boolean): string {
  const say = (key: Key, vars: Record<string, string | number> = {}) => fill(text(lang, key), vars);
  switch (t.status) {
    case "transferring":
      return pctText(percent(t.done, t.size), lang);
    case "paused":
      return `${say("stPaused")} · ${pctText(percent(t.done, t.size), lang)}`;
    case "waiting":
      return say(autoResume && t.direction === "send" ? "stWaiting" : "stWaitingManual");
    case "connecting":
      return t.awaiting ? say("stAwaiting", { name: t.device }) : say("stConnecting");
    case "pending":
      return t.awaiting ? say("stAwaiting", { name: t.device }) : say(t.queued ? "stQueued" : "stPending");
    case "completed": {
      if (t.failed) return say("stFailedSome", { n: t.failed });
      const done = say(t.verified ? "stVerified" : t.direction === "receive" ? "stReceived" : "stCompleted");
      const took = t.started && t.ended ? (t.ended - t.started) / 1000 : 0;
      return took >= 1 ? `${done} · ${say("stTook", { t: duration(took, lang) })}` : done;
    }
    case "failed":
      return t.failed > 1 ? say("stFailedSome", { n: t.failed }) : say("stFailed");
    case "cancelled":
      return say("stCancelled");
  }
}

/** Who asks, in one line under the title, and how much it should be believed. */
export function peerLine(a: IncomingAsk, lang: Lang): { text: string; tone: "ok" | "warn" | "bad" | "" } {
  const keys: Record<IncomingAsk["state"], [Key, "ok" | "warn" | "bad" | ""]> = {
    verified: ["peerVerified", "ok"],
    legacy: ["peerLegacy", ""],
    moved: ["peerMoved", ""],
    unknown: ["peerUnknown", ""],
    mismatch: ["peerMismatch", "bad"],
    cert_changed: ["peerCertChanged", "bad"],
    unverified: ["peerUnverified", "bad"],
  };
  const [key, tone] = keys[a.state] ?? ["peerUnknown", ""];
  return { text: fill(text(lang, key), { known: a.known || a.name }), tone: a.warns && tone === "" ? "warn" : tone };
}

export function askTitle(a: Ask, lang: Lang): string {
  const key: Key = a.kind === "certificate" ? (a.before === null ? "certTitle" : "movedTitle") : a.kind === "message" ? "textFrom" : a.kind === "text" ? "askTextTitle" : a.sync ? "askSyncTitle" : "askTitle";
  return fill(text(lang, key), { name: a.name });
}

export function askTotal(a: IncomingAsk, lang: Lang): string {
  return a.files === 1 ? fill(text(lang, "askTotalOne"), { size: size(a.bytes, lang) }) : fill(text(lang, "askTotal"), { files: a.files, size: size(a.bytes, lang) });
}

export function syncText(s: SyncView, nowMs: number, lang: Lang): { text: string; tone: "ok" | "warn" | "bad" | "muted" | "" } {
  const say = (key: Key, vars: Record<string, string | number> = {}) => fill(text(lang, key), vars);
  switch (s.state) {
    case "off":
      return { text: say("syncOff"), tone: "muted" };
    case "up_to_date":
      return { text: s.last_run ? say("syncUpToDateAt", { ago: ago(s.last_run, nowMs, lang) }) : say("syncUpToDate"), tone: "ok" };
    case "soon":
      return { text: say("syncSoon"), tone: "" };
    case "running":
      return { text: say("syncRunning"), tone: "" };
    case "device_away":
      return { text: say("syncAway"), tone: "muted" };
    case "folder_missing":
      return { text: say("syncMissing"), tone: "bad" };
    default:
      return { text: say("syncFailed"), tone: "warn" };
  }
}

/** The first web address in a text, when it has one: the message dialog offers to open it. */
export function firstLink(s: string): string | null {
  const m = /\bhttps?:\/\/[^\s<>"'“”]+/i.exec(s);
  return m ? m[0].replace(/[.,;:!?)\]}]+$/, "") : null;
}
