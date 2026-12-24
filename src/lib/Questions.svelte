<script lang="ts">
  /**
   * What other devices ask (or tell) while the window is open: one at a time, oldest first. Only its buttons end a
   * question: a stray click or Esc must not decline what somebody sends.
   */
  import Dialog from "./Dialog.svelte";
  import AskBody from "./AskBody.svelte";
  import Icon from "./Icon.svelte";
  import { store } from "./store.svelte";
  import { tr, trf } from "./tr";
  import { askTitle, firstLink } from "./cards";
  import { ASK_ICON } from "./asks";

  const asks = $derived(store.app?.asks ?? []);
  const ask = $derived(asks[0] ?? null);
  let always = $state(false);
  let shownFor = "";
  /** Counts down between the states the app sends. */
  let got = $state(Date.now());
  $effect(() => {
    if (ask && ask.id !== shownFor) {
      shownFor = ask.id;
      always = false;
    }
  });
  $effect(() => {
    void store.app;
    got = Date.now();
  });
  const left = $derived(ask && "secondsLeft" in ask ? Math.max(0, ask.secondsLeft - Math.max(0, Math.floor((store.now - got) / 1000))) : 0);

  let busy = $state(false);
  async function answer(accept: boolean) {
    if (!ask || busy) return;
    busy = true;
    await store.run("answer", { id: ask.id, accept, always: accept && always });
    busy = false;
  }
  async function copy(id: string) {
    if ((await store.run("copy_text", { id, text: null })) === undefined) return;
    store.say("success", "textCopied", { ms: 1800 });
    await answer(true);
  }
</script>

{#if ask}
  {#key ask.id}
    <Dialog title={askTitle(ask, store.lang)} icon={ASK_ICON[ask.kind]} size="wide" backdropCloses={false} onClose={ask.kind === "message" ? () => answer(true) : undefined}>
      {#if ask.kind === "certificate"}
        {#if ask.before !== null}
          <p>{trf("movedText", { ip: ask.ip, name: ask.name || ask.ip, before: ask.before || tr("movedSomebody") })}</p>
        {:else}
          <p>{tr("certText")}</p>
          <div class="code well"><small>{tr("certCode")}</small><b class="mono">{ask.code}</b></div>
        {/if}
      {:else if ask.kind === "message"}
        <div class="msg well">{ask.text}</div>
      {:else}
        <AskBody {ask} lang={store.lang} bind:always />
      {/if}
      {#if asks.length > 1}<p class="hint">{trf("askMany", { n: asks.length - 1 })}</p>{/if}
      {#snippet actions()}
        {#if ask.kind === "message"}
          {const link = $derived(firstLink(ask.text))}
          {#if link}<button class="btn" onclick={() => store.run("open_link", { url: link })}><Icon name="external" size={15} />{tr("textOpenLink")}</button>{/if}
          <button class="btn primary" onclick={() => copy(ask.id)}><Icon name="copy" size={15} />{tr("textCopy")}</button>
        {:else}
          {#if ask.kind !== "certificate"}<span class="left">{trf("askSeconds", { s: left })}</span>{/if}
          <button class="btn" disabled={busy} onclick={() => answer(false)}>{tr(ask.kind === "certificate" ? "certDecline" : "askDecline")}</button>
          <button class="btn primary" disabled={busy} onclick={() => answer(true)}><Icon name="check" size={15} />{tr(ask.kind !== "certificate" ? "askAccept" : ask.before === null ? "certAccept" : "movedAccept")}</button>
        {/if}
      {/snippet}
    </Dialog>
  {/key}
{/if}

<style>
  .left {
    flex: 1;
    align-self: center;
    font-size: 12px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .code {
    display: flex;
    flex-direction: column;
    gap: 4px;
    align-items: center;
  }
  .code small {
    color: var(--muted);
  }
  .code b {
    font-size: 17px;
    letter-spacing: 0.08em;
    user-select: text;
  }
  .msg {
    max-height: 320px;
    overflow: auto;
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    user-select: text;
    line-height: 1.5;
  }
</style>
