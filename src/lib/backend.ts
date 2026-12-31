/**
 * The only door to the Rust app. Inside the app it is Tauri's `invoke` and the "tt://..." events; in the vite dev
 * server without Tauri (screenshots, layout work) a mock answers instead. The mock is imported dynamically behind
 * `import.meta.env.DEV`, so a production build does not contain it.
 */
import type { AppView, DragState, NoticeView, SpeedView, Toast, TrayMenuState, UpdateStatus } from "./api";

/** Every command the app offers (tests check that both sides agree). */
export const COMMANDS = [
  "get_state",
  "set_setting",
  "set_autostart",
  "reset_settings",
  "set_shell_menu",
  "take_outbox",
  "describe_paths",
  "send_files",
  "send_text",
  "pick_paths",
  "pick_folder",
  "cancel_transfer",
  "pause_transfer",
  "retry_transfer",
  "clear_transfers",
  "transfer_files",
  "copy_checksums",
  "open_path",
  "show_in_folder",
  "open_download_folder",
  "open_data_folder",
  "open_link",
  "scan",
  "add_device",
  "forget_device",
  "remote_show",
  "remote_type",
  "remote_cancel",
  "remote_retry",
  "remote_relay_key",
  "remote_own",
  "remote_remove",
  "star_device",
  "rename_device",
  "answer",
  "copy_text",
  "trust_auto",
  "trust_remove",
  "trust_plain_end",
  "history",
  "remove_history",
  "sync_add",
  "sync_remove",
  "sync_enable",
  "sync_now",
  "web_start",
  "web_stop",
  "web_add",
  "web_remove",
  "web_text",
  "pasted_files",
  "paste_image",
  "notice_state",
  "notice_size",
  "notice_hide",
  "notice_action",
  "window_minimize",
  "window_toggle_maximize",
  "window_hide",
  "window_start_drag",
  "quit_app",
  "get_update",
  "check_update_now",
  "start_update",
  "install_update_now",
  "cancel_update",
  "decline_update",
  "tray_menu_state",
  "tray_menu_action",
  "tray_menu_size",
  "tray_menu_hide",
] as const;
export type Command = (typeof COMMANDS)[number];

export const STATE_EVENT = "tt://state";
export const PULSE_EVENT = "tt://pulse";
export const OUTBOX_EVENT = "tt://outbox";
export const UPDATE_EVENT = "tt://update";
export const OPEN_UPDATE_EVENT = "tt://open-update";
export const OPEN_SETTINGS_EVENT = "tt://open-settings";
export const NOTIFY_EVENT = "tt://notify";
export const TOAST_EVENT = "tt://toast";
export const MENU_STATE_EVENT = "tt://menu-state";
export const MENU_SHOWN_EVENT = "tt://menu-shown";

type Off = () => void;

export interface Backend {
  /** Bytes go as they are (a pasted picture). */
  call(cmd: Command, args?: Record<string, unknown> | Uint8Array): Promise<unknown>;
  onState(cb: (s: AppView) => void): Promise<Off>;
  /** The speed graph took a point. */
  onPulse(cb: (s: SpeedView) => void): Promise<Off>;
  /** Explorer handed files over (read take_outbox). */
  onOutbox(cb: () => void): Promise<Off>;
  /** Files dragged over this window. */
  onDrag(cb: (d: DragState) => void): Promise<Off>;
  onUpdate(cb: (u: UpdateStatus) => void): Promise<Off>;
  onOpenUpdate(cb: () => void): Promise<Off>;
  onOpenSettings(cb: () => void): Promise<Off>;
  onNotify(cb: (t: Toast) => void): Promise<Off>;
  /** The notice window: what it shows changed. */
  onNotice(cb: (n: NoticeView) => void): Promise<Off>;
  /** The tray menu window: its state changed (`shown` false) or it is being shown (`shown` true). */
  onMenu(cb: (state: TrayMenuState, shown: boolean) => void): Promise<Off>;
}

const inTauri = (): boolean => typeof window !== "undefined" && "__TAURI_INTERNALS__" in window;

let chosen: Promise<Backend> | null = null;

function backend(): Promise<Backend> {
  if (chosen) return chosen;
  if (inTauri()) {
    chosen = (async () => {
      const { invoke } = await import("@tauri-apps/api/core");
      const { listen } = await import("@tauri-apps/api/event");
      const { getCurrentWebview } = await import("@tauri-apps/api/webview");
      const on =
        <T>(name: string) =>
        async (cb: (p: T) => void): Promise<Off> =>
          listen<T>(name, (e) => cb(e.payload));
      return {
        call: (cmd, args) => invoke(cmd, args ?? {}),
        onState: on<AppView>(STATE_EVENT),
        onPulse: on<SpeedView>(PULSE_EVENT),
        onOutbox: async (cb) => listen(OUTBOX_EVENT, () => cb()),
        onDrag: async (cb) =>
          getCurrentWebview().onDragDropEvent((e) => {
            const p = e.payload;
            if (p.type === "leave") return cb({ type: "leave", x: 0, y: 0, paths: [] });
            const scale = window.devicePixelRatio || 1;
            cb({ type: p.type === "drop" ? "drop" : "over", x: p.position.x / scale, y: p.position.y / scale, paths: p.type === "drop" ? p.paths : [] });
          }),
        onUpdate: on<UpdateStatus>(UPDATE_EVENT),
        onOpenUpdate: async (cb) => listen(OPEN_UPDATE_EVENT, () => cb()),
        onOpenSettings: async (cb) => listen(OPEN_SETTINGS_EVENT, () => cb()),
        onNotify: on<Toast>(NOTIFY_EVENT),
        onNotice: on<NoticeView>(TOAST_EVENT),
        onMenu: async (cb) => {
          const offs = await Promise.all([
            listen<TrayMenuState>(MENU_STATE_EVENT, (e) => cb(e.payload, false)),
            listen<TrayMenuState>(MENU_SHOWN_EVENT, (e) => cb(e.payload, true)),
          ]);
          return () => offs.forEach((off) => off());
        },
      } satisfies Backend;
    })();
  } else if (import.meta.env.DEV) {
    chosen = import("./mock").then((m) => m.createMock(window.location.search));
  } else {
    chosen = Promise.reject(new Error("The TransferTCP UI runs inside the TransferTCP app only"));
  }
  return chosen;
}

/** Run a command of the app. */
export async function call<T = unknown>(cmd: Command, args?: Record<string, unknown> | Uint8Array): Promise<T> {
  return (await (await backend()).call(cmd, args)) as T;
}

export const onState = async (cb: (s: AppView) => void): Promise<Off> => (await backend()).onState(cb);
export const onPulse = async (cb: (s: SpeedView) => void): Promise<Off> => (await backend()).onPulse(cb);
export const onOutbox = async (cb: () => void): Promise<Off> => (await backend()).onOutbox(cb);
export const onDrag = async (cb: (d: DragState) => void): Promise<Off> => (await backend()).onDrag(cb);
export const onUpdate = async (cb: (u: UpdateStatus) => void): Promise<Off> => (await backend()).onUpdate(cb);
export const onOpenUpdate = async (cb: () => void): Promise<Off> => (await backend()).onOpenUpdate(cb);
export const onOpenSettings = async (cb: () => void): Promise<Off> => (await backend()).onOpenSettings(cb);
export const onNotify = async (cb: (t: Toast) => void): Promise<Off> => (await backend()).onNotify(cb);
export const onNotice = async (cb: (n: NoticeView) => void): Promise<Off> => (await backend()).onNotice(cb);
export const onMenu = async (cb: (state: TrayMenuState, shown: boolean) => void): Promise<Off> => (await backend()).onMenu(cb);

/** The error key a failed command threw (the app throws dictionary keys as strings). */
export function errorKey(e: unknown): string {
  return typeof e === "string" ? e : e instanceof Error ? e.message : String(e);
}
