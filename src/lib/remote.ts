/** What a paired device's card says about its connection. */
import type { RemoteDevice } from "./api";
import type { Key } from "./i18n";

export interface RemoteLine {
  key: Key;
  tone: "" | "ok" | "warn";
  /** Why it does not work, for the tooltip. */
  tip: Key | "";
  delay: number;
}

const ROADS: Record<NonNullable<RemoteDevice["road"]>, Key> = { near: "remoteUpNear", direct: "remoteUpDirect", relay: "remoteUpRelay" };

export function remoteLine(d: RemoteDevice): RemoteLine {
  const line = (key: Key, tone: RemoteLine["tone"] = "", tip: RemoteLine["tip"] = ""): RemoteLine => ({ key, tone, tip, delay: 0 });
  switch (d.state) {
    case "up":
      return { ...line(ROADS[d.road ?? "direct"], "ok"), delay: d.delay ?? 0 };
    case "connecting":
      return line("remoteConnecting");
    case "failed":
      return line("remoteFailed", "warn", (d.trouble ?? "") as Key | "");
    case "off":
      return line("remoteOff");
    default:
      return line("remoteAway");
  }
}
