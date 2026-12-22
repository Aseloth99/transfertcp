/** The arithmetic of the speed graph (pure; tested with node --test). */
import type { SpeedView, Transfer } from "./api";

/** A round top for the scale: 1, 2 or 5 times a power of 1024 bytes and its decades. */
export function niceMax(v: number): number {
  const floor = 1024 * 1024;
  if (!(v > floor)) return floor;
  let unit = floor;
  while (v >= unit * 1024) unit *= 1024;
  const n = v / unit;
  for (const step of [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]) if (n <= step) return step * unit;
  return unit * 1024;
}

export interface Graph {
  n: number;
  max: number;
  x: (i: number) => number;
  y: (v: number) => number;
  sent: string;
  received: string;
  sentArea: string;
  receivedArea: string;
}

/** The two lines in a box of `w` × `h`: 12 px on top for the scale's label, the zero line on the last pixel. */
export function graph(s: SpeedView, w: number, h: number): Graph {
  const n = Math.max(2, s.sent.length, s.received.length);
  const top = 12;
  const base = h - 1;
  const max = niceMax(Math.max(0, ...s.sent, ...s.received));
  const x = (i: number) => (i / (n - 1)) * w;
  const y = (v: number) => base - (Math.max(0, v) / max) * (base - top);
  const line = (a: number[]) => {
    // a short series (just started) is the right end of the picture
    const from = n - a.length;
    return a.map((v, i) => `${i ? "L" : "M"}${x(from + i).toFixed(1)} ${y(v).toFixed(1)}`).join("");
  };
  const area = (a: number[]) => (a.length ? `${line(a)}L${w} ${base}L${x(n - a.length).toFixed(1)} ${base}Z` : "");
  return { n, max, x, y, sent: line(s.sent), received: line(s.received), sentArea: area(s.sent), receivedArea: area(s.received) };
}

/** What is still to go (paused and interrupted transfers do not count: they are not on their way). */
export function remaining(active: Transfer[]): { bytes: number; eta: number | null } {
  let bytes = 0;
  let speed = 0;
  for (const t of active) {
    if (t.status === "paused" || t.status === "waiting") continue;
    bytes += Math.max(0, t.size - t.done);
    speed += t.speed;
  }
  return { bytes, eta: bytes > 0 && speed > 1024 ? bytes / speed : null };
}
