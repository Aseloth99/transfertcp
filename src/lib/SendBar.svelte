<script lang="ts">
  /**
   * What goes where: the chosen devices and the three things that can be sent. The whole bar is a place to drop files.
   * Without a chosen device the buttons still work: the device is asked for afterwards.
   */
  import Icon from "./Icon.svelte";
  import Avatar from "./Avatar.svelte";
  import { tip } from "./tip.svelte";
  import { store } from "./store.svelte";
  import { tr, trf } from "./tr";

  const all = $derived(store.chosen);
  const d = $derived(all.length === 1 ? all[0] : null);
  const away = $derived(all.filter((x) => !x.online).length);
  const names = $derived(all.map((x) => x.name).join(", "));
  const hot = $derived(store.dragging && !store.over);
</script>

<section class={["card send", { hot }]} aria-label={tr("sendTo")}>
  {#if hot}
    <div class="drop">
      <span class="fly"><Icon name="send" size={22} /></span>
      <b>{d?.online ? trf("dropOnTarget", { name: d.name }) : all.length > away ? trf("dropOnMany", { n: all.length }) : tr("dropAnywhere")}</b>
    </div>
  {:else}
    {#if d}
      <Avatar name={d.name} online={d.online} size={46} />
      <div class="who">
        <small>{tr("sendTo")}</small>
        <b>{d.name}</b>
        <span class="hint">{d.online ? tr("sendReady") : tr("sendAway")}</span>
      </div>
    {:else if all.length}
      <span class="stack" aria-hidden="true">
        {#each all.slice(0, 3) as x (x.key)}<Avatar name={x.name} online={x.online} size={38} />{/each}
      </span>
      <div class="who">
        <small>{tr("sendTo")}</small>
        <b>{trf("sendMany", { n: all.length })}</b>
        <span class="hint" {@attach tip(() => names)}>{away ? trf("sendManyAway", { n: away }) : names}</span>
      </div>
    {:else}
      <span class="none" aria-hidden="true"><Icon name="send" size={20} /></span>
      <div class="who">
        <b>{tr("sendNobody")}</b>
        <span class="hint">{tr("sendNobodyHint")}</span>
      </div>
    {/if}
    <div class="acts">
      <button class="btn primary big" {@attach tip(() => "Ctrl+O")} onclick={() => store.pickAndSend(false, store.targets)}><Icon name="file" size={17} />{tr("sendFiles")}</button>
      <button class="btn big" aria-label={tr("sendFolders")} {@attach tip(() => `${tr("sendFolders")} · Ctrl+Shift+O`)} onclick={() => store.pickAndSend(true, store.targets)}><Icon name="folder" size={17} /><span class="lbl">{tr("sendFolders")}</span></button>
      <button class="btn big" aria-label={tr("sendText")} {@attach tip(() => `${tr("sendText")} · Ctrl+T`)} onclick={() => (store.panel = { kind: "text", devices: store.targets })}><Icon name="text" size={17} /><span class="lbl">{tr("sendText")}</span></button>
    </div>
  {/if}
</section>

<style>
  .send {
    position: relative;
    flex: none;
    flex-direction: row;
    align-items: center;
    gap: 14px;
    min-height: 82px;
    padding: 14px 16px;
    transition: box-shadow 0.16s;
  }
  .send.hot {
    box-shadow:
      var(--inset-sm),
      inset 0 0 0 2px var(--accent);
  }
  .drop {
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 12px;
    font-size: 15px;
    color: var(--accent-text);
    pointer-events: none;
  }
  .fly {
    display: grid;
    animation: fly 1.1s ease-in-out infinite;
  }
  @keyframes fly {
    50% {
      transform: translate(5px, -5px);
    }
  }
  .none {
    width: 46px;
    height: 46px;
    border-radius: 15px;
    display: grid;
    place-items: center;
    flex: none;
    color: var(--accent-text);
    box-shadow: var(--inset-sm);
  }
  .stack {
    display: flex;
    flex: none;
  }
  .stack :global(.ava + .ava) {
    margin-left: -8px;
    outline: 2px solid var(--ring, var(--bg));
  }
  .who {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  .who small {
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
  }
  .who b {
    font-size: 15.5px;
    font-weight: 650;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .acts {
    display: flex;
    gap: 10px;
    flex: none;
  }
  .acts .btn.big {
    padding: 0 15px;
  }
  @container right (max-width: 640px) {
    .hint {
      display: none;
    }
    .who b {
      white-space: normal;
      line-height: 1.25;
      display: -webkit-box;
      -webkit-box-orient: vertical;
      -webkit-line-clamp: 2;
      line-clamp: 2;
    }
  }
  @container right (max-width: 575px) {
    .none,
    .lbl {
      display: none;
    }
    .who b {
      font-size: 14.5px;
    }
  }
</style>
