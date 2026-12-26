<script lang="ts">
  /**
   * The inside of a question from another device: who asks and how sure that is, what it wants to send, and what a yes
   * covers. Used by the window's dialog (Questions.svelte) and the desktop notice (routes/toast), so it takes the
   * language instead of reading the store.
   */
  import Icon from "./Icon.svelte";
  import { fill, t as text, type Key, type Lang } from "./i18n";
  import { askTotal, peerLine } from "./cards";
  import { fileKind, size } from "./format";
  import type { IncomingAsk } from "./api";

  let { ask, lang, compact = false, always = $bindable(false) }: { ask: IncomingAsk; lang: Lang; compact?: boolean; always?: boolean } = $props();
  const say = (key: Key, vars: Record<string, string | number> = {}) => fill(text(lang, key), vars);
  const peer = $derived(peerLine(ask, lang));
  const shown = $derived(compact ? ask.items.slice(0, 2) : ask.items);
  const hidden = $derived(ask.more + ask.items.length - shown.length);
</script>

<div class={["peer", peer.tone && `p-${peer.tone}`]}>
  <Icon name={peer.tone === "ok" ? "shield" : peer.tone ? "warning" : "info"} size={15} />
  <span>{peer.text}{#if ask.ip.startsWith("127.77.")}<small>{say("remotePlain")}</small>{:else}<small class="mono">{ask.ip}</small>{/if}{#if ask.announced}<small>{say("announcedAs", { name: ask.announced })}</small>{/if}</span>
</div>

{#if ask.plain}<div class="peer p-warn"><Icon name="warning" size={15} /><span>{say("askPlain")}</span></div>{/if}

{#if ask.kind !== "text" && shown.length}
  <ul class="items well">
    {#each shown as i, n (n)}
      <li>
        <Icon name={i.folder ? "folder" : fileKind(i.name)} size={16} />
        <span>{i.name}</span>
        <small>{i.folder && i.files ? `${say("files", { n: i.files })} · ` : ""}{size(i.size, lang)}</small>
      </li>
    {/each}
    {#if hidden > 0}<li class="muted">{say("askMore", { n: hidden })}</li>{/if}
  </ul>
  {#if !compact || ask.files > 1}<p class="total">{askTotal(ask, lang)}</p>{/if}
{/if}

{#if ask.sync}<p class="hint">{say("askSyncNote")}</p>{/if}
{#if ask.note?.kind === "folder" && ask.note.files > 0}<p class="hint">{say("askNoteFolder", { n: ask.note.files })}</p>{/if}
{#if ask.note?.kind === "window"}<p class="hint">{say("askNoteWindow", { n: ask.note.files, s: ask.note.seconds })}</p>{/if}

{#if ask.offersAlways}
  <label class="always">
    <input type="checkbox" bind:checked={always} />
    <span>{say(ask.plain ? "askAlwaysPlain" : "askAlways")}{#if !compact}<small>{say("askAlwaysHint")}</small>{/if}</span>
  </label>
{/if}

<style>
  .peer {
    display: flex;
    gap: 9px;
    align-items: flex-start;
    font-size: 12.5px;
    line-height: 1.4;
    color: var(--muted);
  }
  .peer :global(svg) {
    flex: none;
    margin-top: 1px;
  }
  .peer span {
    display: flex;
    flex-direction: column;
  }
  .peer small {
    font-size: 11.5px;
    color: var(--muted);
  }
  .p-ok {
    color: var(--ok-text);
  }
  .p-warn {
    color: var(--warn-text);
  }
  .p-bad {
    color: var(--bad-text);
    font-weight: 600;
  }
  .items {
    list-style: none;
    display: flex;
    flex-direction: column;
    gap: 7px;
    max-height: 190px;
    overflow-y: auto;
  }
  .items li {
    display: flex;
    align-items: center;
    gap: 9px;
    min-width: 0;
    font-size: 12.5px;
  }
  .items li :global(svg) {
    flex: none;
    color: var(--accent-text);
  }
  .items li span {
    flex: 1;
    min-width: 0;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .items small {
    flex: none;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .total {
    font-weight: 650;
    font-size: 13px;
  }
  .always {
    display: flex;
    gap: 9px;
    align-items: flex-start;
    font-size: 12.5px;
    cursor: pointer;
  }
  .always span {
    display: flex;
    flex-direction: column;
  }
  .always small {
    color: var(--muted);
    font-size: 11.5px;
  }
  input {
    width: 16px;
    height: 16px;
    accent-color: var(--accent);
    flex: none;
    margin: 1px 0 0;
  }
</style>
