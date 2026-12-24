/**
 * The tray icon's right-click menu as data (routes/menu/+page.svelte draws it, tests/traymenu.test.mjs checks it).
 *
 * The same entries, in the same order, as the native menu TransferTCP falls back to (src-tauri/src/tray.rs `rows`), in
 * the family's skeleton:
 *   [Güncelle · vX  ·  --]  ·  Göster / Gizle  ·  Ayarlar  ·  İndirme Klasörünü Aç  ·  --  ·  Tema ▸  ·  --  ·  Çıkış
 * The theme list (Sistem, Koyu, Açık) opens in place: this menu is a small page of its own, not a native menu with
 * sub-menus.
 */
import type { AppView, TrayMenuState } from "./api";
import { firstRows, quitRow, type Row, SEP, settingsRow, themeRows } from "./menurows";

export type MenuRow = Row<"folder">;

export function menuRows(s: TrayMenuState, themeOpen: boolean): MenuRow[] {
  const rows: MenuRow[] = firstRows(s);
  rows.push(settingsRow("menuSettings"));
  rows.push(SEP);
  rows.push({ kind: "item", id: "folder", icon: "folder", key: "menuFolder", tone: "accent" });
  rows.push(SEP);
  rows.push(...themeRows(s.theme, themeOpen), SEP, quitRow);
  return rows;
}

/**
 * The menu's state from the app state, the way the backend builds it (tray.rs `menu_state`). The backend sends it
 * ready made; this copy feeds the mock (screenshots) and the tests.
 */
export function menuStateFrom(app: AppView, windowVisible: boolean, offer: string | null): TrayMenuState {
  return {
    windowVisible,
    active: app.transfers.filter((t) => t.status === "transferring" || t.status === "connecting" || t.status === "pending").length,
    offer: offer || null,
    theme: app.settings.theme,
    style: app.settings.design === "glass" ? "glass" : "neumorphic",
    lang: app.settings.language,
    accent: app.settings.accent,
  };
}
