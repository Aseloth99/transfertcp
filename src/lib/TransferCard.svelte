<script lang="ts">
  /** Everything sent or received in one go: how far it is, what it is waiting for, and what can be done with it. */
  import { slide } from "svelte/transition";
  import Icon from "./Icon.svelte";
  import { tip } from "./tip.svelte";
  import { isActive, store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { ago, duration, fileKind, percent, rate, size } from "./format";
  import { stateText } from "./cards";
  import type { FileRow, Transfer } from "./api";

  let { t }: { t: Transfer } = $props();

  const active = $derived(isActive(t.status));
  const moving = $derived(t.status === "transferring");
  const pct = $derived(percent(t.done, t.size));
  const tone = $derived(t.status === "completed" ? (t.failed ? "warn" : "ok") : t.status === "failed" ? "bad" : t.status === "cancelled" ? "muted" : t.status === "waiting" ? "warn" : "");
  const icon = $derived(t.folder ? "folder" : t.files > 1 ? "squares" : fileKind(t.title));
  const text = $derived(stateText(t, store.lang, store.settings?.autoResume ?? true));
  /** A received file, or what this computer sent: both can be opened from here. */
  const there = $derived(t.status === "completed" && !!t.path);

  let open = $state(false);
  let rows = $state.raw<FileRow[]>([]);
  let total = $state(0);
  // the open list follows the card
  $effect(() => {
    void [t.done, t.completed, t.failed, t.status];
    if (!open) return;
    void store.run<{ rows: FileRow[]; total: number }>("transfer_files", { id: t.id }).then((r) => {
      if (r) ({ rows, total } = r);
    });
  });

  let asking = $state(false);
  function cancel() {
    // a big one is asked about; the small one goes at once
    if (!asking && t.done > 200 * 1024 * 1024 && t.direction === "send") {
      asking = true;
      return;
    }
    asking = false;
    void store.run("cancel_transfer", { id: t.id });
  }
  async function openIt(path: string) {
    if ((await store.run<string>("open_path", { path })) === "shown") store.say("info", "notDirectlyOpened");
  }
</script>

<article class={["card xfer", `t-${tone || "live"}`]} aria-label={t.title}>
  <div class="top">
    <span class={["tile", { live: moving }]}>
      <Icon name={icon} size={20} />
      <i class={t.direction} aria-hidden="true"><Icon name={t.direction === "send" ? "arrowUp" : "arrowDown"} size={10} /></i>
    </span>
    <div class="mid">
      <div class="name">
        <b>{t.files > 1 && !t.folder ? trf("andMore", { name: t.title, n: t.files - 1 }) : t.title}</b>
        {#if t.sync}<span class="badge accent">{tr("syncBadge")}</span>{/if}
      </div>
      <div class="sub">
        <span>{trf(t.direction === "send" ? "toDevice" : "fromDevice", { name: t.device })}</span>
        {#if t.files > 1}<span>{active ? trf("filesOf", { done: t.completed, n: t.files }) : trf("files", { n: t.files })}</span>{/if}
        <span>{active && t.done ? `${size(t.done, store.lang)} / ${size(t.size, store.lang)}` : size(t.size, store.lang)}</span>
        {#if !active && t.ended}<span>{ago(t.ended, store.now, store.lang)}</span>{/if}
      </div>
    </div>
    <div class="acts">
      {#if active}
        {#if (moving || t.status === "paused") && t.direction === "send"}
          {const paused = $derived(t.status === "paused")}
          <button class="icon-btn" {@attach tip(() => tr(paused ? "resume" : "pause"))} aria-label={tr(paused ? "resume" : "pause")} onclick={() => store.run("pause_transfer", { id: t.id, paused: !paused })}><Icon name={paused ? "play" : "pause"} size={15} /></button>
        {/if}
        {#if t.status === "waiting" && t.retryable}
          <button class="btn sm" onclick={() => store.run("retry_transfer", { id: t.id })}><Icon name="refresh" size={13} />{tr("retryShort")}</button>
        {/if}
        <button class="icon-btn" {@attach tip(() => tr("cancelTransfer"))} aria-label={tr("cancelTransfer")} onclick={cancel}><Icon name="x" size={15} /></button>
      {:else}
        {#if t.retryable}
          <button class="btn sm" {@attach tip(() => tr("retry"))} onclick={() => store.run("retry_transfer", { id: t.id })}><Icon name="refresh" size={13} />{tr("retryShort")}</button>
        {/if}
        {#if there}
          <button class="btn sm" onclick={() => openIt(t.path)}>{tr("openFile")}</button>
          <button class="icon-btn" {@attach tip(() => tr("openFolder"))} aria-label={tr("openFolder")} onclick={() => store.run("show_in_folder", { path: t.path })}><Icon name="folder" size={15} /></button>
        {/if}
        <button class="icon-btn quiet" {@attach tip(() => tr("removeCard"))} aria-label={tr("removeCard")} onclick={() => store.run("clear_transfers", { id: t.id })}><Icon name="x" size={14} /></button>
      {/if}
    </div>
  </div>

  {#if active}
    <div class="bar-track" role="progressbar" aria-valuenow={pct} aria-valuemin="0" aria-valuemax="100" aria-label={t.title}>
      <div class={["bar-fill", { still: !moving }]} style:width="{t.size ? (t.done / t.size) * 100 : 0}%"></div>
    </div>
  {/if}

  <div class="foot">
    {#if tone === "ok" && t.verified}
      <button class="state sha tone-ok" {@attach tip(() => tr("copySha"))} onclick={() => store.copySha(t.id)}><Icon name="shield" size={13} />{text}</button>
    {:else}
      <span class={["state", tone && `tone-${tone}`]}>
        {#if tone === "ok"}<Icon name="check" size={13} />{:else if tone === "bad" || tone === "warn"}<Icon name="warning" size={13} />{/if}
        {text}
      </span>
    {/if}
    {#if t.error && !active}<span class="err">{tx(t.error)}</span>{/if}
    {#if moving && t.current}<span class="cur">{t.current}</span>{/if}
    <span class="grow"></span>
    {#if moving}
      <span class="live">{rate(t.speed, store.lang)}</span>
      {#if t.eta !== null}<span class="live">{trf("stLeft", { t: duration(t.eta, store.lang) })}</span>{/if}
    {/if}
    {#if t.files > 1}
      <button class="more" aria-expanded={open} onclick={() => (open = !open)}>{tr("showFiles")}<Icon name={open ? "up" : "down"} size={13} /></button>
    {/if}
  </div>

  {#if asking}
    <div class="ask" transition:slide={{ duration: 150 }}>
      <span><b>{tr("cancelAsk")}</b> {tr("cancelAskHint")}</span>
      <button class="btn sm" onclick={() => (asking = false)}>{tr("cancelNo")}</button>
      <button class="btn sm danger" onclick={cancel}>{tr("cancelYes")}</button>
    </div>
  {/if}

  {#if open}
    <ul class="files well" transition:slide={{ duration: 160 }}>
      {#each rows as f (f.id)}
        <li>
          <Icon name={fileKind(f.name)} size={14} />
          <span class="fn">{f.relative ?? f.name}</span>
          {#if f.error && f.status === "failed"}<span class="ferr">{tx(f.error)}</span>{/if}
          <span class="fs">{size(f.size, store.lang)}</span>
          <span class={["fst", f.status]}>
            {#if f.status === "completed"}<Icon name="check" size={13} />{:else if f.status === "failed"}<Icon name="warning" size={13} />{:else if f.status === "cancelled"}<Icon name="x" size={12} />{:else if f.status === "transferring"}{percent(f.done, f.size)}%{:else}<Icon name="clock" size={12} />{/if}
          </span>
        </li>
      {/each}
      {#if total > rows.length}<li class="muted">{trf("filesMore", { n: total - rows.length })}</li>{/if}
    </ul>
  {/if}
</article>

<style>
  .xfer {
    gap: 9px;
    padding: 12px 14px;
    border-radius: 16px;
    box-shadow: var(--raised-sm);
    flex: none;
  }
  .top {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
  }
  .tile {
    position: relative;
    width: 40px;
    height: 40px;
    border-radius: 13px;
    display: grid;
    place-items: center;
    flex: none;
    box-shadow: var(--inset-sm);
    color: var(--muted);
  }
  .tile.live {
    color: var(--accent-text);
  }
  .t-ok .tile {
    color: var(--ok-text);
  }
  .t-bad .tile {
    color: var(--bad-text);
  }
  .tile i {
    position: absolute;
    right: -4px;
    bottom: -4px;
    width: 18px;
    height: 18px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    color: #fff;
  }
  .tile i.send {
    background: var(--sent);
  }
  .tile i.receive {
    background: var(--received);
  }
  .mid {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
  }
  .name {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
  }
  .name b {
    font-size: 13.5px;
    font-weight: 650;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .sub {
    display: flex;
    flex-wrap: wrap;
    gap: 0 12px;
    font-size: 12px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .acts {
    display: flex;
    align-items: center;
    gap: 8px;
    flex: none;
  }
  .quiet {
    box-shadow: none;
    background: transparent;
  }
  .bar-fill.still {
    opacity: 0.45;
  }
  .foot {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
    min-height: 18px;
    font-size: 12px;
  }
  .state {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    font-weight: 600;
    white-space: nowrap;
  }
  .sha {
    background: transparent;
    padding: 0;
    border-radius: 6px;
  }
  .sha:hover {
    text-decoration: underline;
    text-underline-offset: 3px;
  }
  .err,
  .cur {
    min-width: 0;
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .err {
    white-space: normal;
  }
  .grow {
    flex: 1;
  }
  .live {
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
    font-weight: 600;
  }
  .more {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: transparent;
    color: var(--muted);
    font-size: 12px;
    padding: 1px 4px;
    border-radius: 6px;
    flex: none;
  }
  .more:hover {
    color: var(--text);
  }
  .ask {
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 12.5px;
  }
  .ask span {
    flex: 1;
    color: var(--muted);
  }
  .ask b {
    color: var(--text);
  }
  .files {
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 5px;
    max-height: 210px;
    overflow-y: auto;
    font-size: 12px;
  }
  .files li {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
    flex: none;
  }
  .files :global(svg) {
    flex: none;
    color: var(--muted);
  }
  .fn {
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .ferr {
    color: var(--bad-text);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 45%;
  }
  .fs,
  .fst {
    font-variant-numeric: tabular-nums;
    color: var(--muted);
    flex: none;
  }
  .fst {
    width: 34px;
    text-align: right;
  }
  .fst.completed :global(svg) {
    color: var(--ok-text);
  }
  .fst.failed :global(svg) {
    color: var(--bad-text);
  }
</style>
