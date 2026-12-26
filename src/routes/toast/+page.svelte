<script lang="ts">
  /**
   * The desktop notice (app-shell's toast.rs): a card at the bottom right while the window is not on screen. It
   * shows what other devices ask first (with Kabul Et / Reddet right there), then what came in or went out. It never
   * takes the focus. A message goes by itself after its time, but not while the pointer is on it; a question stays
   * until it is answered or withdrawn. The window follows the card's height (`notice_size`).
   */
  import { onMount } from "svelte";
  import "../../app.css";
  import "../../glass.css";
  import Icon from "#lib/Icon.svelte";
  import AskBody from "#lib/AskBody.svelte";
  import { ASK_ICON } from "#lib/asks.ts";
  import { answersOf, askTitle, receiverText } from "#lib/cards.ts";
  import { call, onNotice } from "#lib/backend.ts";
  import type { NoticeView } from "#lib/api.ts";
  import { fill, t, type Key } from "#lib/i18n.ts";
  import { notice } from "#lib/notice.ts";
  import { applyLook, detectSystemLang, resolveAccent, resolveDesign, resolveLang, resolveTheme } from "#lib/prefs.ts";

  let view = $state.raw<NoticeView | null>(null);
  let got = $state(Date.now());
  let now = $state(Date.now());
  let always = $state(false);
  let height = $state(0);
  const systemDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches ?? false;

  const lang = $derived(resolveLang(view?.lang ?? "auto", detectSystemLang(navigator.language)));
  const say = (key: Key, vars: Record<string, string | number> = {}) => fill(t(lang, key), vars);
  const ask = $derived(view?.asks[0] ?? null);
  const toast = $derived(ask ? null : (view?.toast ?? null));
  const left = $derived(ask && "secondsLeft" in ask ? Math.max(0, ask.secondsLeft - Math.max(0, Math.floor((now - got) / 1000))) : 0);

  const ICON = { info: "info", success: "check", warn: "warning", error: "warning" } as const;
  const actionLabel = $derived(toast?.action === "update" ? say("update") : toast?.action === "folder" ? say("openFolder") : toast?.action === "show" ? say("showWindow") : "");

  let timer: ReturnType<typeof setTimeout> | null = null;
  let hovered = false;
  let armedFor = -1;
  const close = () => call<null>("notice_hide").catch(() => {});
  function arm(ms: number) {
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(() => {
      if (ask) return;
      if (hovered) arm(1500);
      else void close();
    }, ms);
  }
  let askShown = "";
  function take(v: NoticeView | null) {
    if (!v) return;
    view = v;
    got = Date.now();
    applyLook(document.documentElement, resolveTheme(v.theme, systemDark), resolveDesign(v.style), resolveAccent(v.accent));
    const id = v.asks[0]?.id ?? "";
    if (id !== askShown) {
      askShown = id;
      always = false;
    }
    if (!v.asks.length && v.toast && v.toast.seq !== armedFor) {
      armedFor = v.toast.seq;
      arm(v.toast.ms || 5000);
    }
  }
  const act = () => toast?.action && call<null>("notice_action", { action: toast.action }).catch(() => {});
  let busy = $state(false);
  async function answer(accept: boolean) {
    if (!ask || busy) return;
    busy = true;
    const id = ask.id;
    await call("answer", { id, accept, always: accept && always }).catch(() => {});
    busy = false;
  }
  async function copy() {
    if (!ask) return;
    await call("copy_text", { id: ask.id, text: null }).catch(() => {});
    await answer(true);
  }

  $effect(() => {
    document.documentElement.lang = lang;
  });
  // the window is as tall as the card and the frame around it (10 px on each side)
  $effect(() => {
    if (height) void call("notice_size", { height: Math.ceil(height) + 20 }).catch(() => {});
  });
  onMount(() => {
    call<NoticeView | null>("notice_state").then(take).catch(() => {});
    const off = onNotice(take);
    const tick = setInterval(() => (now = Date.now()), 1000);
    return () => {
      if (timer !== null) clearTimeout(timer);
      clearInterval(tick);
      void off.then((f) => f());
    };
  });
</script>

<svelte:window oncontextmenu={(e) => e.preventDefault()} />

{#if ask || toast}
  <div
    class="shell toast tone-{ask ? ('warns' in ask && ask.warns && (ask.state !== 'unknown' || ask.plain)) || ask.kind === 'certificate' || ask.kind === 'plain' ? 'warn' : 'info' : toast?.kind}"
    role={ask ? "alertdialog" : "status"}
    aria-label={ask ? askTitle(ask, lang) : "TransferTCP"}
    bind:offsetHeight={height}
    onmouseenter={() => (hovered = true)}
    onmouseleave={() => (hovered = false)}
  >
    <span class="strip" aria-hidden="true"></span>
    <span class="ico"><Icon name={ask ? ASK_ICON[ask.kind] : ICON[toast?.kind ?? "info"]} size={20} /></span>
    <div class="txt">
      {#if ask}
        <b>{askTitle(ask, lang)}</b>
        {#if ask.kind === "certificate" || ask.kind === "plain"}
          <p class="msg whole">{receiverText(ask, lang)}</p>
          {#if ask.kind === "certificate" && ask.before === null}<p class="code"><small>{say("certCode")}</small> <b class="mono">{ask.code}</b></p>{/if}
        {:else if ask.kind === "message"}
          <p class="msg text">{ask.text}</p>
        {:else}
          <AskBody {ask} {lang} compact bind:always />
        {/if}
        <div class="acts">
          {#if ask.kind === "message"}
            <button class="btn sm primary" onclick={copy}><Icon name="copy" size={14} />{say("textCopy")}</button>
            <button class="btn sm" onclick={() => answer(true)}>{say("close")}</button>
          {:else}
            {const says = $derived(answersOf(ask))}
            <button class={["btn sm", { primary: !says.careful }]} disabled={busy} onclick={() => answer(true)}>{#if !says.careful}<Icon name="check" size={14} />{/if}{say(says.yes)}</button>
            <button class={["btn sm", { primary: says.careful }]} disabled={busy} onclick={() => answer(false)}>{say(says.no)}</button>
            {#if "secondsLeft" in ask}<span class="left">{say("askSeconds", { s: left })}</span>{/if}
          {/if}
        </div>
        {#if (view?.asks.length ?? 0) > 1}<small class="muted">{say("askMany", { n: (view?.asks.length ?? 1) - 1 })}</small>{/if}
      {:else if toast}
        <b>TransferTCP</b>
        <p class="msg">{notice(lang, toast.key, toast.arg)}</p>
        {#if actionLabel}
          <button class="btn sm primary one" onclick={act}><Icon name={toast.action === "update" ? "download" : toast.action === "folder" ? "folder" : "panel"} size={14} />{actionLabel}</button>
        {/if}
      {/if}
    </div>
    {#if !ask}<button class="x" aria-label={say("close")} onclick={close}><Icon name="x" size={14} /></button>{/if}
  </div>
{/if}

<style>
  /* the window itself is transparent: only the card is painted */
  :global(html),
  :global(body) {
    background: transparent !important;
    overflow: hidden;
  }
  .toast {
    position: absolute;
    left: 10px;
    right: 10px;
    bottom: 10px;
    display: flex;
    gap: 12px;
    align-items: flex-start;
    padding: 12px 12px 13px 16px;
    /* the tone is for the strip and the icon: `.tone-warn` alone would colour every word */
    color: var(--text);
    background: var(--bg);
    border-radius: 16px;
    box-shadow:
      0 0 0 1px color-mix(in srgb, var(--lo) 45%, transparent),
      0 6px 18px rgba(0, 0, 0, 0.26);
    overflow: hidden;
  }
  :global(:root[data-style="glass"]) .toast {
    background: var(--g-menu);
    box-shadow:
      var(--g-shell-edge),
      0 6px 18px rgba(0, 0, 0, 0.26);
  }
  .strip {
    position: absolute;
    left: 0;
    top: 0;
    bottom: 0;
    width: 4px;
    background: var(--accent);
  }
  .tone-success .strip {
    background: var(--ok);
  }
  .tone-warn .strip {
    background: var(--warn);
  }
  .tone-error .strip {
    background: var(--bad);
  }
  .ico {
    display: grid;
    flex: none;
    margin-top: 1px;
    color: var(--accent-text);
  }
  .tone-success .ico {
    color: var(--ok-text);
  }
  .tone-warn .ico {
    color: var(--warn-text);
  }
  .tone-error .ico {
    color: var(--bad-text);
  }
  .txt {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 7px;
  }
  .txt > b {
    font-size: 13px;
  }
  .msg {
    font-size: 12.5px;
    line-height: 1.4;
    margin-top: -4px;
    display: -webkit-box;
    -webkit-line-clamp: 3;
    line-clamp: 3;
    -webkit-box-orient: vertical;
    overflow: hidden;
    overflow-wrap: anywhere;
  }
  .msg.whole {
    display: block;
  }
  .msg.text {
    white-space: pre-wrap;
    -webkit-line-clamp: 6;
    line-clamp: 6;
  }
  .code {
    font-size: 12.5px;
  }
  .code small {
    color: var(--muted);
  }
  .acts {
    display: flex;
    align-items: center;
    gap: 9px;
    margin-top: 2px;
  }
  .left {
    flex: 1;
    text-align: right;
    font-size: 11.5px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .one {
    align-self: flex-start;
  }
  .x {
    flex: none;
    display: grid;
    place-items: center;
    width: 24px;
    height: 24px;
    border-radius: 8px;
    background: transparent;
    color: var(--muted);
  }
  .x:hover {
    background: color-mix(in srgb, var(--text) 9%, transparent);
    color: var(--text);
  }
</style>
