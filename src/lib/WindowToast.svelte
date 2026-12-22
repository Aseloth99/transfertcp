<script lang="ts">
  /**
   * The window's own notice, at the bottom: what came in or went out, errors of commands and the engine's notices while the
   * window is open (closed, they go to the desktop). One at a time; hovering holds it.
   */
  import { fly } from "svelte/transition";
  import Icon from "./Icon.svelte";
  import { store } from "./store.svelte";
  import { tr, tx } from "./tr";

  const t = $derived(store.toast);
  const ICON = { info: "info", success: "check", warn: "warning", error: "warning" } as const;

  function act() {
    const toast = store.toast;
    if (!toast) return;
    store.hideToast();
    if (toast.action === "update") {
      store.view = "settings";
      store.section = "update";
    } else if (toast.action === "folder") void (toast.path ? store.run("show_in_folder", { path: toast.path }) : store.run("open_download_folder"));
  }
  const label = $derived(
    t ? t.actionLabel || (t.action === "update" ? tr("update") : t.action === "folder" ? tr("openFolder") : "") : "",
  );
</script>

{#key t?.seq}
  {#if t}
    <div
      class="wtoast tone-{t.kind}"
      role={t.kind === "error" ? "alert" : "status"}
      transition:fly={{ y: 16, duration: 180 }}
      onmouseenter={() => store.holdToast(true)}
      onmouseleave={() => store.holdToast(false)}
    >
      <span class="ico"><Icon name={ICON[t.kind]} size={17} /></span>
      <p>{tx(t.text, t.arg)}</p>
      {#if label}
        <button class="btn sm" onclick={act}>{#if t.action === "folder"}<Icon name="folder" size={14} />{/if}{label}</button>
      {/if}
      <button class="x" aria-label={tr("close")} onclick={() => store.hideToast()}><Icon name="x" size={14} /></button>
    </div>
  {/if}
{/key}

<style>
  .wtoast {
    position: absolute;
    left: 50%;
    bottom: 18px;
    translate: -50% 0;
    z-index: 50;
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: min(560px, calc(100% - 40px));
    min-height: 44px;
    padding: 6px 8px 6px 14px;
    border-radius: 14px;
    background: var(--bg);
    box-shadow:
      var(--raised),
      0 10px 30px -10px rgba(0, 0, 0, 0.3);
  }
  p {
    flex: 1;
    min-width: 0;
    font-size: 13px;
    line-height: 1.35;
    padding: 4px 0;
  }
  .ico {
    flex: none;
    display: grid;
    color: var(--accent-text);
  }
  .tone-success .ico {
    color: var(--ok-text);
  }
  .tone-warn .ico {
    color: var(--warn-text);
  }
  .tone-error .ico {
    color: var(--bad-text);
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
