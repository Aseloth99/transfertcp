<script lang="ts">
  /** Everything ever sent and received, by day, with a search. Read page by page from the database. */
  import { onMount } from "svelte";
  import Icon from "./Icon.svelte";
  import Dialog from "./Dialog.svelte";
  import { tip } from "./tip.svelte";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { clock, dayOf, fileKind, size } from "./format";
  import type { HistoryRow } from "./api";

  let q = $state("");
  let rows = $state.raw<HistoryRow[]>([]);
  let more = $state(false);
  let loaded = $state(false);
  let clearing = $state(false);
  let field = $state<HTMLInputElement | null>(null);
  let ask = 0;

  async function load(offset: number) {
    const mine = ++ask;
    const r = await store.run<{ rows: HistoryRow[]; more: boolean }>("history", { search: q.trim(), offset });
    if (!r || mine !== ask) return;
    rows = offset ? [...rows, ...r.rows] : r.rows;
    more = r.more;
    loaded = true;
  }
  // a new search, and what ended meanwhile
  const ended = $derived((store.app?.transfers ?? []).filter((t) => t.ended).length);
  let timer: ReturnType<typeof setTimeout> | undefined;
  $effect(() => {
    void [q, ended];
    clearTimeout(timer);
    timer = setTimeout(() => void load(0), loaded ? 140 : 0);
    return () => clearTimeout(timer);
  });
  onMount(() => {
    const find = () => field?.focus();
    window.addEventListener("tt-find", find);
    return () => window.removeEventListener("tt-find", find);
  });

  const days = $derived.by(() => {
    const out: { day: string; rows: HistoryRow[] }[] = [];
    for (const r of rows) {
      const day = dayOf(r.started ?? r.ended, store.now, store.lang);
      if (out[out.length - 1]?.day === day) out[out.length - 1].rows.push(r);
      else out.push({ day, rows: [r] });
    }
    return out;
  });
  const bad = (r: HistoryRow) => r.status === "failed" || r.status === "cancelled" || r.status === "waiting";

  async function remove(ids: string[]) {
    clearing = false;
    await store.run("remove_history", { ids });
    await load(0);
  }
  async function openIt(r: HistoryRow) {
    if (r.kind === "text") {
      await store.copy(r.text ?? "");
    } else if (r.path && (await store.run<string>("open_path", { path: r.path })) === "shown") store.say("info", "notDirectlyOpened");
  }
</script>

<div class="head">
  <label class="search"><Icon name="search" size={15} /><input class="field" bind:this={field} bind:value={q} placeholder={tr("historySearch")} spellcheck="false" aria-label={tr("historySearch")} /></label>
  <button class="btn" disabled={!rows.length} onclick={() => (clearing = true)}><Icon name="trash" size={14} />{tr("historyClear")}</button>
</div>

{#if loaded && !rows.length}
  <div class="empty">
    <span class="big"><Icon name={q.trim() ? "search" : "clock"} size={26} /></span>
    <b>{q.trim() ? trf("historyNoMatch", { q: q.trim() }) : tr("historyNone")}</b>
    {#if !q.trim()}<p>{tr("historyNoneHint")}</p>{/if}
  </div>
{:else}
  <div class="days">
    {#each days as d, i (d.day + i)}
      <h3>{d.day}</h3>
      <ul class="card">
        {#each d.rows as r, j (r.id + j)}
          <li>
            <span class={["dir", r.direction]} aria-hidden="true"><Icon name={r.direction === "send" ? "arrowUp" : "arrowDown"} size={12} /></span>
            <Icon name={r.kind === "text" ? "text" : fileKind(r.name)} size={16} />
            <div class="mid">
              <b>{r.kind === "text" ? (r.text ?? r.name) : r.name}</b>
              <small>
                {trf(r.direction === "send" ? "toDevice" : "fromDevice", { name: r.device || r.ip })}{#if r.kind !== "text"}&nbsp; · &nbsp;{size(r.size, store.lang)}{/if}
                {#if bad(r)}&nbsp; · &nbsp;<span class={r.status === "failed" ? "tone-bad" : "tone-muted"}>{r.error ? tx(r.error) : tr(r.status === "cancelled" ? "stCancelled" : r.status === "waiting" ? "stWaitingManual" : "stFailed")}</span>{/if}
              </small>
            </div>
            {#if r.verified && !bad(r)}<button class="ok" {@attach tip(() => `${tr("stVerified")}\n${tr("copySha")}`)} aria-label={tr("copySha")} onclick={() => store.copySha(r.id)}><Icon name="shield" size={14} /></button>{/if}
            <time>{clock(r.started ?? r.ended, store.lang)}</time>
            <span class="acts">
              {#if r.kind === "text"}
                <button class="icon-btn quiet" {@attach tip(() => tr("textCopy"))} aria-label={tr("textCopy")} onclick={() => openIt(r)}><Icon name="copy" size={14} /></button>
              {:else if r.path && !bad(r)}
                <button class="icon-btn quiet" {@attach tip(() => tr("openFile"))} aria-label={tr("openFile")} onclick={() => openIt(r)}><Icon name="external" size={14} /></button>
                <button class="icon-btn quiet" {@attach tip(() => tr("openFolder"))} aria-label={tr("openFolder")} onclick={() => store.run("show_in_folder", { path: r.path })}><Icon name="folder" size={14} /></button>
              {/if}
              <button class="icon-btn quiet" {@attach tip(() => tr("historyRemove"))} aria-label={tr("historyRemove")} onclick={() => remove([r.id])}><Icon name="x" size={14} /></button>
            </span>
          </li>
        {/each}
      </ul>
    {/each}
    {#if more}<button class="btn load" onclick={() => load(rows.length)}><Icon name="down" size={14} />{tr("historyMore")}</button>{/if}
  </div>
{/if}

{#if clearing}
  <Dialog title={tr("historyClear")} icon="trash" onClose={() => (clearing = false)}>
    <p>{tr("historyClearAsk")}</p>
    {#snippet actions()}
      <button class="btn" onclick={() => (clearing = false)}>{tr("cancel")}</button>
      <button class="btn danger" onclick={() => remove([])}>{tr("historyClear")}</button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .head {
    display: flex;
    gap: 10px;
    padding: 2px 4px 10px;
    flex: none;
  }
  .search {
    position: relative;
    flex: 1;
    display: flex;
  }
  .search :global(svg) {
    position: absolute;
    left: 12px;
    top: 11px;
    color: var(--muted);
    pointer-events: none;
  }
  .search .field {
    flex: 1;
    padding-left: 36px;
  }
  .btn {
    min-height: 36px;
  }
  .days {
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  h3 {
    font-size: 12px;
    font-weight: 650;
    color: var(--muted);
    padding: 6px 6px 0;
  }
  ul {
    list-style: none;
    gap: 0;
    padding: 4px 10px;
    border-radius: 16px;
    box-shadow: var(--raised-sm);
  }
  li {
    display: flex;
    align-items: center;
    gap: 11px;
    padding: 8px 4px;
    min-width: 0;
  }
  li + li {
    border-top: 1px solid color-mix(in srgb, var(--text) 8%, transparent);
  }
  li > :global(svg) {
    color: var(--muted);
    flex: none;
  }
  .dir {
    width: 20px;
    height: 20px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    flex: none;
    color: var(--sent);
    background: color-mix(in srgb, currentColor 16%, transparent);
  }
  .dir.receive {
    color: var(--received);
  }
  .mid {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .mid b {
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  small {
    font-size: 12px;
    color: var(--muted);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .ok {
    display: grid;
    background: transparent;
    padding: 4px;
    border-radius: 7px;
    color: var(--ok-text);
  }
  time {
    font-size: 12px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    flex: none;
  }
  .acts {
    display: flex;
    justify-content: flex-end;
    flex: none;
    width: 84px; /* three buttons: the times stay in one column */
    opacity: 0;
    transition: opacity 0.12s;
  }
  li:hover .acts,
  .acts:focus-within {
    opacity: 1;
  }
  .quiet {
    width: 28px;
    height: 28px;
    box-shadow: none;
    background: transparent;
  }
  .load {
    align-self: center;
    margin: 6px 0;
  }
</style>
