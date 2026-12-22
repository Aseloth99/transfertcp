import { fill, t, type Key } from "./i18n";
import { notice } from "./notice";
import { store } from "./store.svelte";

/** Translate in the language shown now (reactive inside components). */
export const tr = (key: Key): string => t(store.lang, key);

/** Translate and fill placeholders: trf("deletedOne", { name }). */
export const trf = (key: Key, vars: Record<string, string | number>): string => fill(t(store.lang, key), vars);

/** Something the app sent: a key (`{arg}` is filled), or a sentence of the transfer core. */
export const tx = (keyOrText: string, arg = ""): string => notice(store.lang, keyOrText, arg);
