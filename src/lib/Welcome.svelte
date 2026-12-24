<script lang="ts">
  /** The first start: this computer's name, where files go, and whether to start at login. Everything has a good default. */
  import Dialog from "./Dialog.svelte";
  import Icon from "./Icon.svelte";
  import Switch from "./Switch.svelte";
  import { store } from "./store.svelte";
  import { tr } from "./tr";

  let name = $state(store.settings?.deviceName || store.app?.me.name || "");
  let atLogin = $state(true);
  let busy = $state(false);

  async function chooseFolder() {
    const f = await store.run<string | null>("pick_folder", { purpose: "download" });
    if (f) await store.set("downloadFolder", f);
  }
  async function start() {
    if (busy) return;
    busy = true;
    const wanted = name.trim();
    if (wanted && wanted !== store.app?.me.name) await store.set("deviceName", wanted);
    if (atLogin !== store.settings?.autostart) await store.set("autostart", atLogin);
    await store.set("firstRun", false);
    busy = false;
  }
</script>

<Dialog title={tr("welcomeTitle")} icon="swap" size="wide" backdropCloses={false}>
  <p>{tr("welcomeText")}</p>
  <label class="f">
    <b>{tr("welcomeName")}</b>
    <input class="field" bind:value={name} maxlength="64" spellcheck="false" onkeydown={(e) => e.key === "Enter" && start()} />
  </label>
  <div class="f">
    <b>{tr("welcomeFolder")}</b>
    <div class="folder">
      <span class="field mono">{store.app?.me.folder}</span>
      <button class="btn" onclick={chooseFolder}><Icon name="folder" size={15} />{tr("downloadChange")}</button>
    </div>
  </div>
  <Switch checked={atLogin} label={tr("startAtLogin")} hint={tr("startAtLoginHint")} onchange={(v) => (atLogin = v)} />
  {#snippet actions()}
    <button class="btn primary big" disabled={busy} onclick={start}>{tr("welcomeStart")}</button>
  {/snippet}
</Dialog>

<style>
  .f {
    display: flex;
    flex-direction: column;
    gap: 6px;
  }
  .f b {
    font-size: 12.5px;
    font-weight: 600;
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
