<script lang="ts">
  /** The window's own dialogs: which device, a text, a device by address, a device's name, a folder in sync. */
  import Dialog from "./Dialog.svelte";
  import DevicePick from "./DevicePick.svelte";
  import PhoneDialog from "./PhoneDialog.svelte";
  import Icon from "./Icon.svelte";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { baseName, fileKind, size } from "./format";
  import { call, errorKey } from "./backend";
  import type { PathInfo } from "./api";

  const panel = $derived(store.panel);
  const devices = $derived(store.app?.devices ?? []);
  const nameOf = (key: string) => devices.find((d) => d.key === key)?.name ?? key;
  const close = () => (store.panel = null);

  let to = $state<string[]>([]);
  let text = $state("");
  let address = $state("");
  let name = $state("");
  let folder = $state("");
  let busy = $state(false);
  let error = $state("");
  let items = $state.raw<PathInfo[]>([]);
  let field = $state<HTMLElement | null>(null);

  // a dialog opens with what it is about
  let was: string | null = null;
  $effect(() => {
    const p = store.panel;
    const kind = p?.kind ?? null;
    if (p?.kind === "pick") void call<PathInfo[]>("describe_paths", { paths: p.paths }).then((r) => (items = r)).catch(() => {});
    if (kind === was) return;
    was = kind;
    error = "";
    busy = false;
    if (!p) return;
    if (p.kind === "pick") to = store.chosen.filter((d) => d.online).map((d) => d.key);
    if (p.kind === "text") {
      to = p.devices;
      text = p.text ?? "";
    }
    if (p.kind === "add") address = "";
    if (p.kind === "rename") {
      const d = store.app?.devices.find((x) => x.key === p.device);
      name = d?.custom ? d.name : "";
    }
    if (p.kind === "sync") {
      to = p.device ? [p.device] : [];
      folder = p.folder;
    }
    setTimeout(() => field?.focus(), 30);
  });

  /** Runs a command of the open dialog: closes it when it worked, else says why inside it. */
  async function run(work: () => Promise<unknown>): Promise<boolean> {
    if (busy) return false;
    busy = true;
    error = "";
    try {
      await work();
      close();
      return true;
    } catch (e) {
      error = errorKey(e);
      return false;
    } finally {
      busy = false;
    }
  }

  async function sendPicked() {
    if (panel?.kind !== "pick" || !to.length) return;
    const [keys, paths] = [to, panel.paths];
    if (await run(() => call("send_files", { keys, paths }))) {
      store.targets = keys;
      store.view = "main";
      store.tab = "transfers";
    }
  }
  async function addFiles() {
    const more = await store.run<string[]>("pick_paths", { folder: false });
    if (more?.length && panel?.kind === "pick") store.panel = { kind: "pick", paths: [...new Set([...panel.paths, ...more])] };
  }
  async function sendText() {
    if (busy || !to.length || !text.trim()) return;
    const keys = to;
    busy = true;
    error = "";
    const got = await Promise.allSettled(keys.map((key) => call("send_text", { key, text })));
    busy = false;
    const missed = keys.filter((_, i) => got[i].status === "rejected");
    if (missed.length) {
      // the dialog stays for the ones it did not reach
      const why = tx(errorKey((got.find((g) => g.status === "rejected") as PromiseRejectedResult).reason));
      error = keys.length > 1 ? trf("textFailedAt", { name: missed.map(nameOf).join(", "), why }) : why;
      to = missed;
      return;
    }
    close();
    store.say("success", keys.length > 1 ? trf("text_sent_many", { n: keys.length }) : trf("text_sent", { name: nameOf(keys[0]) }));
  }
  async function addDevice() {
    let added = "";
    if (address.trim() && (await run(async () => (added = await call<string>("add_device", { address: address.trim() }))))) store.say("success", trf("deviceAdded", { name: added }));
  }
  async function rename() {
    if (panel?.kind !== "rename") return;
    const key = panel.device;
    await run(() => call("rename_device", { key, name: name.trim() }));
  }
  async function chooseFolder() {
    const f = await store.run<string | null>("pick_folder", { purpose: "sync" });
    if (f) folder = f;
  }
  async function addSync() {
    const [key] = to;
    if (!key || !folder) return;
    if (await run(() => call("sync_add", { folder, key }))) {
      store.view = "main";
      store.tab = "sync";
      store.say("success", trf("syncAdded", { name: baseName(folder), device: nameOf(key) }));
    }
  }
  const enter = (go: () => void) => (e: KeyboardEvent) => {
    if (e.key === "Enter" && !e.isComposing) {
      e.preventDefault();
      go();
    }
  };
</script>

{#snippet trouble()}
  {#if error}<p class="tone-bad err" role="alert"><Icon name="warning" size={14} />{tx(error)}</p>{/if}
{/snippet}

{#if panel?.kind === "pick"}
  <Dialog title={tr("pickTitle")} icon="send" size="wide" onClose={close}>
    <div class="files well">
      {#each items.slice(0, 5) as i (i.path)}
        <div class="f">
          <Icon name={i.folder ? "folder" : fileKind(i.name)} size={15} />
          <span>{i.name}</span>
          {#if i.size !== null}<small>{size(i.size, store.lang)}</small>{/if}
          <button aria-label={tr("remove")} onclick={() => { const rest = panel.paths.filter((p) => p !== i.path); store.panel = rest.length ? { kind: "pick", paths: rest } : null; }}><Icon name="x" size={12} /></button>
        </div>
      {/each}
      <div class="f foot">
        <span class="muted">{items.length > 5 ? trf("askMore", { n: items.length - 5 }) : items.length === 1 ? tr("pickOne") : trf("pickCount", { n: items.length })}</span>
        <button class="lnk" onclick={addFiles}><Icon name="plus" size={12} />{tr("pickAddMore")}</button>
      </div>
    </div>
    <DevicePick {devices} many bind:value={to} onDouble={sendPicked} />
    {@render trouble()}
    {#snippet actions()}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      <button class="btn primary" disabled={!to.length || busy} onclick={sendPicked}><Icon name="send" size={15} />{to.length > 1 ? trf("pickSendMany", { n: to.length }) : tr("pickSend")}</button>
    {/snippet}
  </Dialog>
{:else if panel?.kind === "text"}
  <Dialog title={tr("textTitle")} icon="text" size="wide" backdropCloses={!text} onClose={close}>
    {#if panel.devices.length}
      <p class="muted">{trf("textTo", { name: to.map(nameOf).join(", ") })}</p>
    {:else}
      <DevicePick {devices} many bind:value={to} />
    {/if}
    <textarea
      class="field area"
      bind:this={field}
      bind:value={text}
      placeholder={tr("textPlaceholder")}
      aria-label={tr("textTitle")}
      onkeydown={(e) => {
        if (e.key === "Enter" && e.ctrlKey) void sendText();
      }}
    ></textarea>
    <p class="hint">{tr("textHint")}</p>
    {@render trouble()}
    {#snippet actions()}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      <button class="btn primary" disabled={!to.length || !text.trim() || busy} onclick={sendText}>
        {#if busy}<span class="spin"></span>{:else}<Icon name="send" size={15} />{/if}{tr(busy ? "textSending" : "textSend")}
      </button>
    {/snippet}
  </Dialog>
{:else if panel?.kind === "add"}
  <Dialog title={tr("addTitle")} icon="plus" onClose={close}>
    <p class="hint">{tr("addHint")}</p>
    <input class="field mono" bind:this={field} bind:value={address} placeholder="192.168.1.20" spellcheck="false" aria-label={tr("addTitle")} onkeydown={enter(addDevice)} />
    {@render trouble()}
    {#snippet actions()}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      <button class="btn primary" disabled={!address.trim() || busy} onclick={addDevice}>{#if busy}<span class="spin"></span>{/if}{tr(busy ? "addSearching" : "addButton")}</button>
    {/snippet}
  </Dialog>
{:else if panel?.kind === "rename"}
  {const d = $derived(devices.find((x) => x.key === panel.device))}
  <Dialog title={tr("renameTitle")} icon="edit" onClose={close}>
    <input class="field" bind:this={field} bind:value={name} placeholder={d?.announced ?? ""} maxlength="64" spellcheck="false" aria-label={tr("renameTitle")} onkeydown={enter(rename)} />
    <p class="hint">{trf("renameHint", { name: d?.announced ?? "" })}</p>
    {@render trouble()}
    {#snippet actions()}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      <button class="btn primary" disabled={busy} onclick={rename}>{tr("save")}</button>
    {/snippet}
  </Dialog>
{:else if panel?.kind === "sync"}
  <Dialog title={tr("syncAddTitle")} icon="sync" size="wide" onClose={close}>
    <p class="hint">{tr("syncIntro")}</p>
    <b class="lab">{tr("syncFolder")}</b>
    <div class="folder">
      <span class={["field mono", { muted: !folder }]}>{folder || "—"}</span>
      <button class="btn" onclick={chooseFolder}><Icon name="folder" size={15} />{tr("syncChoose")}</button>
    </div>
    <b class="lab">{tr("syncDevice")}</b>
    <DevicePick devices={devices.filter((x) => x.syncable)} bind:value={to} offline none={tr("syncNoDevice")} />
    {@render trouble()}
    {#snippet actions()}
      <button class="btn" onclick={close}>{tr("cancel")}</button>
      <button class="btn primary" disabled={!folder || !to.length || busy} onclick={addSync}><Icon name="sync" size={15} />{tr("syncStart")}</button>
    {/snippet}
  </Dialog>
{:else if panel?.kind === "phone"}
  <PhoneDialog onClose={close} />
{/if}

<style>
  .files {
    display: flex;
    flex-direction: column;
    gap: 6px;
    font-size: 12.5px;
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
  .area {
    min-height: 130px;
  }
  .lab {
    font-size: 12px;
    font-weight: 650;
    margin-bottom: -4px;
  }
  .folder {
    display: flex;
    gap: 8px;
  }
  .folder .field {
    flex: 1;
    display: flex;
    align-items: center;
    overflow: hidden;
    white-space: nowrap;
    font-size: 11.5px;
  }
</style>
