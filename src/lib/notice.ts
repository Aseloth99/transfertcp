import { fill, isKey, t, type Lang } from "./i18n";
import { errorIn } from "./errors";

/**
 * A notice's text in `lang`. What was sent or received comes as "title|<how many more>\u0001device" (lib.rs
 * `finished`); everything else has a plain argument.
 */
export function notice(lang: Lang, key: string, arg = ""): string {
  // a command's error may carry its reason: "key|reason"
  const at = key.indexOf("|");
  if (at > 0 && isKey(key.slice(0, at))) return notice(lang, key.slice(0, at), errorIn(lang, key.slice(at + 1)));
  if (!isKey(key)) return errorIn(lang, key);
  const cut = arg.indexOf("\u0001");
  if (cut < 0) return fill(t(lang, key), { arg });
  const [title, more] = splitMore(arg.slice(0, cut));
  return fill(t(lang, key), { what: more ? fill(t(lang, "andMore"), { name: title, n: more }) : title, device: arg.slice(cut + 1) });
}

function splitMore(what: string): [string, number] {
  // a file name cannot hold "|"
  const at = what.lastIndexOf("|");
  return at < 0 ? [what, 0] : [what.slice(0, at), Number(what.slice(at + 1)) || 0];
}
