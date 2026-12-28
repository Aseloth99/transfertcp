<script lang="ts">
  /**
   * A device that does not show up by itself: one in another network (paired once with a code that one of the two shows
   * and the other types), or one of this network by its address. A code that is out stays valid when the dialog closes.
   */
  import { untrack } from "svelte";
  import Dialog from "./Dialog.svelte";
  import Icon from "./Icon.svelte";
  import Switch from "./Switch.svelte";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { duration, grouped } from "./format";
  import { call, errorKey } from "./backend";

  let mode = $state<"far" | "near">("far");
  let address = $state("");
  let typed = $state("");
  let own = $state(false);
  let busy = $state(false);
  let error = $state("");

  const pairing = $derived(store.app?.remote.pairing ?? null);
  const shown = $derived(pairing && !pairing.error ? pairing.code : "");
  const looking = $derived(Boolean(pairing && !pairing.error && !pairing.code));
  const failed = $derived(error || (pairing?.error ?? ""));
  const letters = $derived(typed.replace(/-/g, "").length);
  // (16: the code of an earlier version, which gets an answer of its own)
  const complete = $derived(letters === 6 || letters === 16);

  // it worked: the pairing is gone without an error
  let was = false;
  let given = false;
  $effect(() => {
    const now = pairing !== null && !pairing.error;
    if (was && !pairing && !given) untrack(close);
    was = now;
    given = false;
  });

  function close() {
    if (pairing && (pairing.error || !pairing.code)) void store.run("remote_cancel");
    store.panel = null;
  }
  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    busy = true;
    error = "";
    try {
      await work();
      return true;
    } catch (e) {
      error = errorKey(e);
      return false;
    } finally {
      busy = false;
    }
  }
  async function cancel() {
    given = true;
    await store.run("remote_cancel");
  }
  const make = () => run(() => call("remote_show", { own }));
  const type = () => complete && run(() => call("remote_type", { code: typed, own }));
  async function add() {
    let name = "";
    if (address.trim() && (await run(async () => (name = await call<string>("add_device", { address: address.trim() }))))) {
      store.panel = null;
      store.say("success", trf("deviceAdded", { name }));
    }
  }
  /** In groups, as the other computer shows it; only while writing at the end, so that the caret stays. */
  function write(e: Event & { currentTarget: HTMLInputElement }) {
    const el = e.currentTarget;
    error = "";
    typed = el.selectionStart === el.value.length ? grouped(el.value) : el.value;
    el.value = typed;
  }
  const enter = (go: () => unknown) => (e: KeyboardEvent) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      void go();
    }
  };
</script>

<Dialog title={tr("addTitle")} icon="plus" size="wide" backdropCloses={!typed} onClose={close}>
  <div class="seg" role="tablist">
    <button role="tab" aria-selected={mode === "far"} class={{ on: mode === "far" }} onclick={() => ((mode = "far"), (error = ""))}><Icon name="globe" size={14} />{tr("addFar")}</button>
    <button role="tab" aria-selected={mode === "near"} class={{ on: mode === "near" }} onclick={() => ((mode = "near"), (error = ""))}><Icon name="link" size={14} />{tr("addNear")}</button>
  </div>
  {#if mode === "near"}
    <p class="hint">{tr("addHint")}</p>
    <!-- svelte-ignore a11y_autofocus -->
    <input class="field mono" bind:value={address} placeholder="192.168.1.20" spellcheck="false" autofocus aria-label={tr("addNear")} onkeydown={enter(add)} />
  {:else}
    <p class="hint">{tr("remoteHint")}</p>
    <!-- first: a code that is out already carries the answer -->
    {#if !shown}
      <Switch checked={own} disabled={looking} label={tr("remoteOwn")} hint={tr("remoteOwnHint")} onchange={(v) => (own = v)} />
    {/if}
    <section class={["way", { live: shown }]}>
      <b>{tr("remoteMine")}</b>
      {#if shown}
        <div class="code">
          <span class="mono" aria-label={tr("remoteCodeLabel")}>{shown}</span>
          <button class="icon-btn" aria-label={tr("textCopy")} onclick={() => store.copy(shown)}><Icon name="copy" size={15} /></button>
        </div>
        {#if pairing?.note}<p class="tone-bad err" role="alert"><Icon name="warning" size={14} />{tx(pairing.note)}</p>{/if}
        <p class="hint wait"><span class="spin"></span>{pairing?.state === "connecting" ? tr("remotePairing") : trf("remoteWaits", { left: duration(pairing?.secondsLeft ?? 0, store.lang) })}</p>
      {:else}
        <p class="hint">{tr("remoteMineHint")}</p>
        <button class="btn" disabled={busy || looking} onclick={make}><Icon name="key" size={15} />{tr("remoteMake")}</button>
      {/if}
    </section>
    {#if !shown}
      <section class="way">
        <b>{tr("remoteTheirs")}</b>
        <div class="type">
          <input class="field mono" value={typed} oninput={write} disabled={looking} placeholder="K7Q-F29" maxlength="24" spellcheck="false" autocomplete="off" aria-label={tr("remoteCodeLabel")} onkeydown={enter(type)} />
          <button class="btn primary" disabled={!complete || busy || looking} onclick={type}>{#if looking}<span class="spin"></span>{/if}{tr("remoteConnect")}</button>
        </div>
        {#if looking}<p class="hint">{tr(pairing?.state === "connecting" ? "remotePairing" : "remoteSearching")}</p>{/if}
      </section>
    {/if}
  {/if}
  {#if failed && !(mode === "near" && !error)}<p class="tone-bad err" role="alert"><Icon name="warning" size={14} />{tx(failed)}</p>{/if}
  {#snippet actions()}
    {#if shown && mode === "far"}
      <button class="btn" onclick={cancel}>{tr("remoteCancel")}</button>
      <button class="btn primary" onclick={close}>{tr("close")}</button>
    {:else}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      {#if mode === "near"}
        <button class="btn primary" disabled={!address.trim() || busy} onclick={add}>{#if busy}<span class="spin"></span>{/if}{tr(busy ? "addSearching" : "addButton")}</button>
      {/if}
    {/if}
  {/snippet}
</Dialog>

<style>
  .seg {
    align-self: flex-start;
  }
  .seg button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .way {
    display: flex;
    flex-direction: column;
    align-items: flex-start;
    gap: 8px;
    padding: 12px 14px;
    border-radius: 14px;
    box-shadow: var(--inset-sm);
  }
  .way b {
    font-size: 13px;
    font-weight: 650;
  }
  .way.live {
    align-items: stretch;
  }
  .code {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 6px 2px;
    animation: rise 0.28s cubic-bezier(0.2, 0.9, 0.3, 1.2);
  }
  .code span {
    font-size: 34px;
    line-height: 1.15;
    font-weight: 650;
    letter-spacing: 0.08em;
    color: var(--accent-text);
    user-select: text;
  }
  .wait {
    display: flex;
    align-items: baseline;
    gap: 8px;
  }
  .wait .spin {
    flex: none;
    translate: 0 2px;
  }
  .type {
    display: flex;
    gap: 8px;
    width: 100%;
  }
  .type .field {
    flex: 1;
    min-width: 0;
    text-transform: uppercase;
    letter-spacing: 0.04em;
  }
  .type .field::placeholder {
    opacity: 0.45;
  }
  .err {
    display: flex;
    gap: 7px;
    align-items: flex-start;
    font-size: 12.5px;
  }
  .err :global(svg) {
    flex: none;
    margin-top: 2px;
  }
  @keyframes rise {
    from {
      opacity: 0;
      transform: translateY(6px) scale(0.98);
    }
  }
</style>
