<script lang="ts">
  /** The main view: the devices on the left; the send bar, the speed and the three lists on the right. */
  import { flip } from "svelte/animate";
  import { fade } from "svelte/transition";
  import Icon from "./Icon.svelte";
  import DeviceList from "./DeviceList.svelte";
  import SendBar from "./SendBar.svelte";
  import SpeedPanel from "./SpeedPanel.svelte";
  import TransferCard from "./TransferCard.svelte";
  import HistoryView from "./HistoryView.svelte";
  import SyncList from "./SyncList.svelte";
  import Dialog from "./Dialog.svelte";
  import { isActive, store, TABS, type Tab } from "./store.svelte";
  import { tip } from "./tip.svelte";
  import { tr, trf } from "./tr";
  import type { Key } from "./i18n";

  const transfers = $derived(store.app?.transfers ?? []);
  const finished = $derived(transfers.some((t) => !isActive(t.status)));
  const many = $derived(store.active.length > 1);
  /** What can be paused: only what this computer sends. */
  const sending = $derived(store.active.filter((t) => t.direction === "send" && (t.status === "transferring" || t.status === "paused")));
  const held = $derived(sending.length > 0 && sending.every((t) => t.status === "paused"));
  let ending = $state(false);
  function pauseAll() {
    const paused = !held;
    for (const { id } of sending) void store.run("pause_transfer", { id, paused });
  }
  function cancelAll() {
    ending = false;
    for (const { id } of store.active) void store.run("cancel_transfer", { id });
  }
  const TAB: Record<Tab, { key: Key; icon: string }> = {
    transfers: { key: "tabTransfers", icon: "swap" },
    history: { key: "tabHistory", icon: "clock" },
    sync: { key: "tabSync", icon: "sync" },
  };
</script>

<div class="cols">
  <DeviceList />
  <div class="right">
    <SendBar />
    <SpeedPanel />
    <div class="tabs">
      <div class="seg" role="tablist">
        {#each TABS as id (id)}
          <button role="tab" aria-selected={store.tab === id} class={{ on: store.tab === id }} onclick={() => (store.tab = id)}>
            <Icon name={TAB[id].icon} size={14} />{tr(TAB[id].key)}
            {#if id === "transfers" && store.active.length}<i class="n">{store.active.length}</i>{/if}
          </button>
        {/each}
      </div>
      <span class="grow"></span>
      {#if store.tab === "transfers" && many}
        {#if sending.length}
          <button class="icon-btn" {@attach tip(() => tr(held ? "resumeAll" : "pauseAll"))} aria-label={tr(held ? "resumeAll" : "pauseAll")} onclick={pauseAll}><Icon name={held ? "play" : "pause"} size={14} /></button>
        {/if}
        <button class="icon-btn" {@attach tip(() => tr("cancelAll"))} aria-label={tr("cancelAll")} onclick={() => (ending = true)}><Icon name="ban" size={14} /></button>
      {/if}
      {#if store.tab === "transfers" && finished}
        <button class="btn sm" aria-label={tr("clearDone")} {@attach tip(() => tr("clearDone"))} transition:fade={{ duration: 120 }} onclick={() => store.run("clear_transfers", { id: "" })}><Icon name="check" size={13} /><span class="lbl">{tr("clearDone")}</span></button>
      {/if}
    </div>
    <div class="list" role="tabpanel">
      {#if store.tab === "transfers"}
        {#each transfers as t (t.id)}
          <div animate:flip={{ duration: 220 }} in:fade={{ duration: 160 }}><TransferCard {t} /></div>
        {:else}
          <div class="empty">
            <span class="big"><Icon name="swap" size={26} /></span>
            <b>{tr("transfersNone")}</b>
            <p>{tr("transfersNoneHint")}</p>
          </div>
        {/each}
      {:else if store.tab === "history"}
        <HistoryView />
      {:else}
        <SyncList />
      {/if}
    </div>
  </div>
</div>

{#if ending}
  <Dialog title={tr("cancelAll")} icon="ban" onClose={() => (ending = false)}>
    <p>{trf("cancelAllAsk", { n: store.active.length })}</p>
    <p class="hint">{tr("cancelAskHint")}</p>
    {#snippet actions()}
      <button class="btn" onclick={() => (ending = false)}>{tr("cancelNo")}</button>
      <button class="btn danger" onclick={cancelAll}>{tr("cancelYes")}</button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .cols {
    flex: 1;
    min-height: 0;
    display: flex;
    gap: 18px;
    padding: 4px 18px 18px;
  }
  .right {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 14px;
    container: right / inline-size;
  }
  .tabs {
    display: flex;
    align-items: center;
    gap: 10px;
    flex: none;
    min-height: 34px;
  }
  .seg button {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 6px 13px;
    font-size: 12.5px;
  }
  .seg button.on :global(svg) {
    color: var(--accent-text);
  }
  .n {
    font-style: normal;
    font-size: 11px;
    font-weight: 700;
    min-width: 17px;
    height: 17px;
    padding: 0 5px;
    border-radius: 9px;
    display: grid;
    place-items: center;
    color: var(--on-accent);
    background: var(--accent-fill);
  }
  .seg {
    flex-wrap: nowrap;
    white-space: nowrap;
  }
  .grow {
    flex: 1;
  }
  @container right (max-width: 560px) {
    .lbl {
      display: none;
    }
    .seg button {
      padding: 6px 10px;
      gap: 6px;
    }
  }
  .list {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 12px;
    margin: -8px -14px -18px -10px;
    padding: 8px 14px 20px 10px;
  }
  .list > .empty,
  .list > :global(.empty) {
    flex: 1;
  }
</style>
