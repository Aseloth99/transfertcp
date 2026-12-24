<script lang="ts">
  /** Folders kept up to date on another computer (one way, nothing is deleted). */
  import Icon from "./Icon.svelte";
  import Dialog from "./Dialog.svelte";
  import { tip } from "./tip.svelte";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { syncText } from "./cards";
  import type { SyncView } from "./api";

  const syncs = $derived(store.app?.syncs ?? []);
  let removing = $state<SyncView | null>(null);
  const add = () => (store.panel = { kind: "sync", folder: "", device: "" });
  function remove() {
    const s = removing;
    removing = null;
    if (s) void store.run("sync_remove", { id: s.id });
  }
</script>

{#if syncs.length}
  <div class="intro">
    <p class="hint">{tr("syncIntro")}</p>
    <button class="btn primary" onclick={add}><Icon name="plus" size={15} />{tr("syncAdd")}</button>
  </div>
  {#each syncs as s (s.id)}
    {const st = $derived(syncText(s, store.now, store.lang))}
    <article class={["card", { off: !s.enabled }]}>
      <span class={["tile", { run: s.state === "running" }]}><Icon name={s.state === "running" ? "sync" : "folder"} size={20} /></span>
      <div class="mid">
        <div class="way"><b>{s.name}</b><Icon name="next" size={13} /><b>{s.device}</b></div>
        <small class="mono">{s.folder}</small>
        <small class={["state", st.tone && `tone-${st.tone}`]}>{st.text}{#if s.last_error && s.state === "failed"}: {tx(s.last_error)}{/if}</small>
      </div>
      <button class="icon-btn" disabled={!s.enabled || s.state === "running"} {@attach tip(() => tr("syncNow"))} aria-label={tr("syncNow")} onclick={() => store.run("sync_now", { id: s.id })}><Icon name="refresh" size={15} /></button>
      <button class="icon-btn" {@attach tip(() => tr("remove"))} aria-label={tr("remove")} onclick={() => (removing = s)}><Icon name="trash" size={15} /></button>
      <button class={["switch", { on: s.enabled }]} role="switch" aria-checked={s.enabled} aria-label={s.name} onclick={() => store.run("sync_enable", { id: s.id, on: !s.enabled })}><i></i></button>
    </article>
  {/each}
{:else}
  <div class="empty">
    <span class="big"><Icon name="sync" size={26} /></span>
    <b>{tr("syncNone")}</b>
    <p>{tr("syncIntro")}</p>
    <button class="btn primary" onclick={add}><Icon name="plus" size={15} />{tr("syncAdd")}</button>
  </div>
{/if}

{#if removing}
  <Dialog title={tr("remove")} icon="trash" onClose={() => (removing = null)}>
    <p>{trf("syncRemoveAsk", { name: removing.name, device: removing.device })}</p>
    {#snippet actions()}
      <button class="btn" onclick={() => (removing = null)}>{tr("cancel")}</button>
      <button class="btn danger" onclick={remove}>{tr("remove")}</button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .intro {
    display: flex;
    align-items: center;
    gap: 18px;
    padding: 0 6px 4px;
  }
  .intro p {
    flex: 1;
  }
  .card {
    flex-direction: row;
    align-items: center;
    gap: 12px;
    padding: 12px 16px 12px 14px;
    border-radius: 16px;
    box-shadow: var(--raised-sm);
    flex: none;
  }
  .off .mid {
    opacity: 0.6;
  }
  .tile {
    width: 40px;
    height: 40px;
    border-radius: 13px;
    display: grid;
    place-items: center;
    flex: none;
    color: var(--accent-text);
    box-shadow: var(--inset-sm);
  }
  .tile.run :global(svg) {
    animation: spin 1.6s linear infinite;
  }
  :global(:root[data-calm]) .tile.run :global(svg) {
    animation-timing-function: steps(20);
  }
  .mid {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .way {
    display: flex;
    align-items: center;
    gap: 6px;
    min-width: 0;
  }
  .way b {
    font-weight: 650;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .way :global(svg) {
    color: var(--muted);
    flex: none;
  }
  small {
    font-size: 11.5px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .state {
    font-size: 12px;
    font-weight: 600;
  }
  small.tone-ok {
    color: var(--ok-text);
  }
  small.tone-warn {
    color: var(--warn-text);
  }
  small.tone-bad {
    color: var(--bad-text);
  }
</style>
