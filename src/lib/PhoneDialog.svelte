<script lang="ts">
  /**
   * "Telefonla Paylaş": the QR code that opens a page of this computer in the phone's browser, who is there now, and
   * what the phone may take. Closing the dialog leaves sharing on (the card under the devices shows it); only
   * "Paylaşımı Bitir" ends it.
   */
  import Dialog from "./Dialog.svelte";
  import Icon from "./Icon.svelte";
  import { errorKey, call } from "./backend";
  import { fileKind, size } from "./format";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";

  let { onClose }: { onClose: () => void } = $props();

  const web = $derived(store.app?.web ?? null);
  let chosen = $state("");
  const link = $derived(web?.links.find((l) => l.ip === chosen) ?? web?.links[0] ?? null);
  let error = $state("");
  let text = $state("");
  let typing = false;
  let timer: ReturnType<typeof setTimeout> | null = null;

  async function start() {
    error = "";
    try {
      await call("web_start");
    } catch (e) {
      error = errorKey(e);
    }
  }
  $effect(() => {
    void start();
    return () => {
      if (timer !== null) save();
    };
  });
  // the text as the app has it, unless the user is writing
  $effect(() => {
    const now = web?.text ?? "";
    if (!typing) text = now;
  });
  function save() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    typing = false;
    void store.run("web_text", { text });
  }
  function typed() {
    typing = true;
    if (timer !== null) clearTimeout(timer);
    timer = setTimeout(save, 500);
  }
  async function add(folder: boolean) {
    const paths = await store.run<string[]>("pick_paths", { folder });
    if (paths?.length) await store.run("web_add", { paths });
  }
  async function stop() {
    if (timer !== null) clearTimeout(timer);
    timer = null;
    await store.run("web_stop");
    onClose();
  }
  const code = $derived(web?.code ? `${web.code.slice(0, 3)} ${web.code.slice(3)}` : "");
</script>

<Dialog title={tr("phoneTitle")} icon="phone" size="wide" {onClose}>
  {#if error}
    <p class="tone-bad" role="alert">{tx(error)}</p>
    <button class="btn" onclick={start}>{tr("phoneRetry")}</button>
  {:else}
    <div class="top">
      <div class="qr">
        {#if link?.qr}
          <svg viewBox="-3 -3 {link.qr.size + 6} {link.qr.size + 6}" role="img" aria-label={tr("phoneQr")}><path d={link.qr.path} /></svg>
        {:else if web}
          <p>{tr("phoneNoAddress")}</p>
        {:else}
          <span class="spin"></span>
        {/if}
      </div>
      <div class="how">
        <ol>
          <li>{tr("phoneStep1")}</li>
          <li>{tr("phoneStep2")}</li>
          <li>{tr("phoneStep3")}</li>
        </ol>
        {#if link}
          <p class="alt">
            {tr("phoneAlt")}
            <span><b class="mono">{link.address}</b>{#if code}<i>{tr("phoneCode")}</i><b class="mono">{code}</b>{/if}</span>
            {#if !code}<small class="tone-warn">{tr("phoneCodeGone")}</small>{/if}
          </p>
        {/if}
        <p class={["here", { yes: !!web?.visitors.length }]} role="status">
          <i class={["led", web?.visitors.length ? "on" : ""]} aria-hidden="true"></i>
          {web?.visitors.length ? trf("phoneHere", { name: web.visitors.map((v) => v.name).join(", ") }) : tr("phoneWaiting")}
        </p>
      </div>
    </div>
    {#if (web?.links.length ?? 0) > 1}
      <div class="nets">
        <span>{tr("phoneNets")}</span>
        <div class="seg">
          {#each web?.links ?? [] as l (l.ip)}
            <button class={["mono", { on: l.ip === link?.ip }]} aria-pressed={l.ip === link?.ip} onclick={() => (chosen = l.ip)}>{l.ip}</button>
          {/each}
        </div>
      </div>
    {/if}

    <b class="lab">{tr("phoneItems")}</b>
    <div class={["files well", { hot: store.dragging }]}>
      {#each web?.items ?? [] as i (i.id)}
        <div class="f">
          <Icon name={i.folder ? "folder" : fileKind(i.name)} size={15} />
          <span>{i.name}</span>
          <small>{size(i.size, store.lang)}</small>
          <button aria-label={tr("remove")} onclick={() => store.run("web_remove", { id: i.id })}><Icon name="x" size={12} /></button>
        </div>
      {/each}
      <div class="f foot">
        <span class="muted">{store.dragging ? tr("phoneDrop") : web?.items.length ? "" : tr("phoneItemsNone")}</span>
        <button class="lnk" onclick={() => add(false)}><Icon name="plus" size={12} />{tr("sendFiles")}</button>
        <button class="lnk" onclick={() => add(true)}><Icon name="plus" size={12} />{tr("sendFolders")}</button>
      </div>
    </div>
    <input class="field" bind:value={text} oninput={typed} placeholder={tr("phoneText")} aria-label={tr("phoneText")} maxlength="100000" spellcheck="false" />
    <p class="hint note"><Icon name="info" size={14} />{tr("phoneNote")}</p>
  {/if}
  {#snippet actions()}
    <button class="btn danger" onclick={stop}>{tr("phoneStop")}</button>
    <button class="btn primary" onclick={onClose}>{tr("phoneKeep")}</button>
  {/snippet}
</Dialog>

<style>
  .top {
    display: flex;
    gap: 18px;
    align-items: stretch;
  }
  /* always dark on white: cameras read it in both themes */
  .qr {
    flex: none;
    width: 184px;
    height: 184px;
    border-radius: 18px;
    background: #fff;
    color: #5b6675;
    display: grid;
    place-items: center;
    box-shadow: var(--raised-sm);
    text-align: center;
    font-size: 12px;
  }
  .qr svg {
    width: 100%;
    height: 100%;
    shape-rendering: crispEdges;
  }
  .qr path {
    fill: #0b1220;
  }
  .how {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 9px;
    font-size: 12.5px;
  }
  ol {
    list-style: none;
    counter-reset: step;
    display: flex;
    flex-direction: column;
    gap: 6px;
    margin: 0;
    padding: 0;
  }
  li {
    counter-increment: step;
    display: flex;
    gap: 9px;
    line-height: 1.4;
  }
  li::before {
    content: counter(step);
    flex: none;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    font-size: 10.5px;
    font-weight: 700;
    color: var(--on-accent);
    background: var(--accent-fill);
  }
  .alt {
    color: var(--muted);
    line-height: 1.45;
  }
  .alt span {
    display: flex;
    flex-wrap: wrap;
    align-items: baseline;
    gap: 2px 7px;
    color: var(--text);
  }
  .alt i {
    font-style: normal;
    color: var(--muted);
  }
  .alt b {
    font-size: 13px;
    user-select: text;
  }
  .here {
    margin-top: auto;
    display: flex;
    align-items: center;
    gap: 7px;
    font-weight: 600;
    color: var(--muted);
  }
  .here.yes {
    color: var(--text);
  }
  .nets {
    display: flex;
    align-items: center;
    flex-wrap: wrap;
    gap: 6px 10px;
    font-size: 12px;
    color: var(--muted);
  }
  .nets .seg {
    flex-wrap: wrap;
  }
  .nets button {
    font-size: 11px;
    padding: 4px 9px;
  }
  .lab {
    font-size: 12px;
    font-weight: 650;
    margin-bottom: -4px;
  }
  .files {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12.5px;
    max-height: 150px;
    overflow-y: auto;
  }
  .files.hot {
    box-shadow:
      var(--inset-sm),
      inset 0 0 0 2px var(--accent);
  }
  .f {
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
  }
  .f :global(svg) {
    flex: none;
    color: var(--accent-text);
  }
  .f span {
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .f small {
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .f button {
    background: transparent;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    border-radius: 6px;
    padding: 2px 4px;
    color: var(--muted);
  }
  .f button :global(svg) {
    color: inherit;
  }
  .f button:hover {
    color: var(--text);
  }
  .f .lnk {
    font-weight: 600;
    color: var(--accent-text);
  }
  .note {
    display: flex;
    gap: 7px;
    align-items: flex-start;
  }
  .note :global(svg) {
    flex: none;
    margin-top: 1px;
  }
</style>
