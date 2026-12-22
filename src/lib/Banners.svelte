<script lang="ts">
  /** The strips under the title bar: what keeps TransferTCP from working, and the publisher's notice (× dismisses it for good). */
  import Icon from "./Icon.svelte";
  import { store } from "./store.svelte";
  import { tr, trf, tx } from "./tr";
  import { call } from "./backend";

  const trouble = $derived.by(() => {
    const [what, ...why] = (store.app?.me.trouble ?? "").split("|");
    return what ? trf(what === "listen" ? "troubleListen" : "troubleEngine", { why: tx(why.join("|")) }) : "";
  });
  const notice = $derived(store.app?.notice ?? null);
</script>

{#if trouble}
  <div class="banner bad" role="alert"><Icon name="warning" size={16} /><p>{trouble}</p></div>
{/if}
{#if store.app?.readOnly}
  <div class="banner" role="status">
    <Icon name="warning" size={16} />
    <p>{tr("readOnly")}</p>
    <button class="btn sm" onclick={() => store.run("open_data_folder")}><Icon name="folder" size={14} />{tr("openDataFolder")}</button>
  </div>
{/if}
{#if notice}
  <div class={["banner", { info: notice.level !== "warn" }]} role="status">
    <Icon name={notice.level === "warn" ? "warning" : "info"} size={16} />
    <p>{notice.text}</p>
    {#if notice.url}
      <button class="btn sm" onclick={() => call("open_link", { url: notice.url })}><Icon name="external" size={14} />{tr("open")}</button>
    {/if}
    <button class="x" aria-label={tr("close")} onclick={() => store.set("dismissedNotice", notice.id)}><Icon name="x" size={14} /></button>
  </div>
{/if}

<style>
  .banner {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 8px 10px 8px 14px;
    margin: 0 20px 10px;
    border-radius: 14px;
    color: var(--warn-text);
    background: color-mix(in srgb, var(--warn) 12%, var(--bg));
    box-shadow: var(--inset-sm);
    flex: none;
  }
  .banner.bad {
    color: var(--bad-text);
    background: color-mix(in srgb, var(--bad) 10%, var(--bg));
  }
  .banner.info {
    color: var(--accent-text);
    background: color-mix(in srgb, var(--accent) 10%, var(--bg));
  }
  .banner :global(svg) {
    flex: none;
  }
  p {
    flex: 1;
    min-width: 0;
    font-size: 12.5px;
    line-height: 1.4;
    color: var(--text);
  }
  .x {
    width: 26px;
    height: 26px;
    border-radius: 8px;
    display: grid;
    place-items: center;
    flex: none;
    color: var(--muted);
    background: transparent;
  }
  .x:hover {
    color: var(--text);
    background: color-mix(in srgb, var(--text) 8%, transparent);
  }
</style>
