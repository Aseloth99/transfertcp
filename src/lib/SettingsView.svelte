<script lang="ts">
  /** Settings: a side menu of five pages; every change applies and is saved at once (store.set). */
  import Icon from "./Icon.svelte";
  import AboutCard from "./AboutCard.svelte";
  import LookCard from "./LookCard.svelte";
  import SettingsFrame from "./SettingsFrame.svelte";
  import Avatar from "./Avatar.svelte";
  import Switch from "./Switch.svelte";
  import Dialog from "./Dialog.svelte";
  import UpdateCard from "./UpdateCard.svelte";
  import { update } from "./update.svelte";
  import type { Key } from "./i18n";
  import { remoteLine } from "./remote";
  import { store, type Section } from "./store.svelte";
  import { ago } from "./format";
  import { tip } from "./tip.svelte";
  import { tr, trf } from "./tr";
  import { call } from "./backend";

  const app = $derived(store.app!);
  const st = $derived(store.settings!);

  const PAGES: { id: Section; key: Key; icon: string }[] = [
    { id: "general", key: "secGeneral", icon: "gear" },
    { id: "transfer", key: "secTransfer", icon: "swap" },
    { id: "security", key: "secSecurity", icon: "shield" },
    { id: "update", key: "secUpdates", icon: "update" },
    { id: "about", key: "secAbout", icon: "info" },
  ];

  // ---------------------------------------------------------------- fields with their own text while being written

  // the name saves itself a moment after the last key, and when the field is left
  let name = $state(store.settings?.deviceName ?? "");
  let nameTimer: ReturnType<typeof setTimeout> | undefined;
  function saveName() {
    clearTimeout(nameTimer);
    if (name.trim() !== st.deviceName) void store.set("deviceName", name.trim());
  }

  let port = $state(String(store.settings?.port ?? ""));
  const portValue = $derived(Number(port));
  const portOk = $derived(/^\d+$/.test(port) && portValue >= 1024 && portValue <= 65535);

  const MB = 1024 * 1024;
  const LIMITS = [0, 1, 5, 10, 25, 50, 100];
  /** The limit in MB/s as text ("2.5"), also for one that is not on the list. */
  let custom = $state(store.settings?.speedLimit && !LIMITS.includes(store.settings.speedLimit / MB) ? String(Math.round((store.settings.speedLimit / MB) * 100) / 100) : "");
  function saveCustom() {
    const v = Number(custom.replace(",", "."));
    if (custom.trim() && Number.isFinite(v) && v > 0) void store.set("speedLimit", Math.round(v * MB));
    else custom = "";
  }

  async function chooseFolder() {
    const f = await store.run<string | null>("pick_folder", { purpose: "download" });
    if (f) await store.set("downloadFolder", f);
  }

  // the key of the way over the server: written once, never shown again
  let relayKey = $state("");
  async function saveRelay(e: SubmitEvent) {
    e.preventDefault();
    if ((await store.run<null>("remote_relay_key", { key: relayKey })) !== undefined) relayKey = "";
  }

  let asking = $state<"reset" | "trusted" | null>(null);
  async function reset() {
    asking = null;
    if ((await store.run("reset_settings")) === undefined) return;
    await store.refresh();
    port = String(st.port);
    custom = "";
    store.say("success", "reset_done");
  }
  async function forgetAll() {
    asking = null;
    for (const { fingerprint } of app.trusted) await store.run("trust_remove", { fingerprint });
  }

  // ---------------------------------------------------------------- updates

  const checkLine = $derived.by((): { text: string; tone: string } | null => {
    const u = update.status;
    switch (update.check) {
      case "checking":
        return { text: tr("checking"), tone: "" };
      case "upToDate":
        return { text: "✓  " + trf("upToDate", { v: u?.current ?? app.version }), tone: "tone-ok" };
      case "failed":
        return { text: "✕  " + tr("checkFailed"), tone: "tone-bad" };
      case "dev":
        return { text: tr("devBuild"), tone: "" };
      case "offer":
        return u?.offer ? { text: trf("offerFound", { v: u.offer.version }), tone: "tone-ok" } : null;
    }
    if (u?.dev) return { text: tr("devBuild"), tone: "" };
    if (u?.updatedFrom && !u.offer) return { text: "✓  " + trf("updatedNote", { from: u.updatedFrom, to: u.current }), tone: "tone-ok" };
    return null;
  });
</script>

<SettingsFrame pages={PAGES} open={store.section} version="TransferTCP {app.version}" onopen={(id) => (store.section = id)}>
  {#if store.section === "general"}
    <section class="card">
      <h3 class="card-title"><Icon name="monitor" size={15} />{tr("groupThis")}</h3>
      <div class="row col">
        <div class="lbl"><b>{tr("deviceName")}</b><small>{tr("deviceNameHint")}</small></div>
        <input
          class="field"
          bind:value={name}
          placeholder={app.me.name}
          maxlength="64"
          spellcheck="false"
          aria-label={tr("deviceName")}
          oninput={() => {
            clearTimeout(nameTimer);
            nameTimer = setTimeout(saveName, 900);
          }}
          onblur={saveName}
        />
      </div>
    </section>
    <LookCard look={{ language: st.language, theme: st.theme, design: store.design, accent: store.accent }} shown={store.theme} systemLang={store.systemLang} onpick={(c) => Object.entries(c).forEach(([k, v]) => void store.set(k as keyof typeof c, v))} />
    <section class="card">
      <h3 class="card-title"><Icon name="rocket" size={15} />{tr("groupStart")}</h3>
      <Switch checked={st.autostart} label={tr("startAtLogin")} hint={tr("startAtLoginHint")} onchange={(v) => store.set("autostart", v)} />
      <Switch checked={st.startMinimized} label={tr("startMinimized")} hint={tr("startMinimizedHint")} onchange={(v) => store.set("startMinimized", v)} />
      <Switch checked={st.notifications} label={tr("showNotifications")} hint={tr("showNotificationsHint")} onchange={(v) => store.set("notifications", v)} />
      <Switch checked={st.sounds} label={tr("sounds")} hint={tr("soundsHint")} onchange={(v) => store.set("sounds", v)} />
      <Switch checked={st.shellMenu} label={tr("shellMenu")} hint={tr("shellMenuHint")} onchange={(v) => store.set("shellMenu", v)} />
    </section>
    <section class="card">
      <div class="row">
        <div class="lbl"><b>{tr("groupReset")}</b><small>{tr("resetHint")}</small></div>
        <button class="btn" onclick={() => (asking = "reset")}><Icon name="undo" size={15} />{tr("resetSettings")}</button>
      </div>
    </section>
  {:else if store.section === "transfer"}
    <section class="card">
      <h3 class="card-title"><Icon name="download" size={15} />{tr("groupReceive")}</h3>
      <div class="row col">
        <div class="lbl"><b>{tr("downloadFolder")}</b></div>
        <div class="line">
          <span class="field mono path-field">{app.me.folder}</span>
          <button class="btn" onclick={chooseFolder}><Icon name="folder" size={15} />{tr("downloadChange")}</button>
          <button class="btn" onclick={() => store.run("open_download_folder")}><Icon name="external" size={15} />{tr("open")}</button>
        </div>
        {#if st.downloadFolder}<button class="btn sm" style:align-self="flex-start" onclick={() => store.set("downloadFolder", "")}><Icon name="undo" size={13} />{tr("downloadDefault")}</button>{/if}
      </div>
      <Switch checked={st.overwrite} label={tr("overwrite")} hint={tr("overwriteHint")} onchange={(v) => store.set("overwrite", v)} />
      <Switch checked={st.autoOpen} label={tr("autoOpen")} hint={tr("autoOpenHint")} onchange={(v) => store.set("autoOpen", v)} />
    </section>
    <section class="card">
      <h3 class="card-title"><Icon name="send" size={15} />{tr("groupSend")}</h3>
      <Switch checked={st.autoResume} label={tr("autoResume")} hint={tr("autoResumeHint")} onchange={(v) => store.set("autoResume", v)} />
      <div class="row">
        <div class="lbl"><b>{tr("maxConcurrent")}</b><small>{tr("maxConcurrentHint")}</small></div>
        <div class="step">
          <button class="icon-btn" disabled={st.maxConcurrent <= 1} aria-label="−" onclick={() => store.set("maxConcurrent", st.maxConcurrent - 1)}><Icon name="minus" size={14} /></button>
          <b aria-live="polite">{st.maxConcurrent}</b>
          <button class="icon-btn" disabled={st.maxConcurrent >= 10} aria-label="+" onclick={() => store.set("maxConcurrent", st.maxConcurrent + 1)}><Icon name="plus" size={14} /></button>
        </div>
      </div>
      <div class="row col">
        <div class="lbl"><b>{tr("speedLimit")}</b><small>{tr("speedLimitHint")}</small></div>
        <div class="line">
          <div class="seg">
            {#each LIMITS as l (l)}
              <button
                class={{ on: st.speedLimit === l * MB }}
                onclick={() => {
                  custom = "";
                  void store.set("speedLimit", l * MB);
                }}>{l ? l : tr("speedUnlimited")}</button>
            {/each}
          </div>
          <input class="field num" bind:value={custom} inputmode="decimal" placeholder="…" aria-label={tr("speedLimit")} onblur={saveCustom} onkeydown={(e) => e.key === "Enter" && saveCustom()} />
          <span class="unit">{tr("speedCustom")}</span>
        </div>
      </div>
    </section>
    <section class="card">
      <h3 class="card-title"><Icon name="gauge" size={15} />{tr("port")}</h3>
      <div class="row">
        <div class="lbl"><b>{tr("port")}</b><small class={portOk ? "" : "tone-bad"}>{tr("portHint")}</small></div>
        <div class="step">
          <input class={["field num", { bad: !portOk }]} bind:value={port} inputmode="numeric" maxlength="5" aria-label={tr("port")} onkeydown={(e) => e.key === "Enter" && portOk && store.set("port", portValue)} />
          <button class="btn" disabled={!portOk || portValue === st.port} onclick={() => store.set("port", portValue)}>{tr("portSave")}</button>
        </div>
      </div>
    </section>
  {:else if store.section === "security"}
    <section class="card">
      <h3 class="card-title"><Icon name="lock" size={15} />{tr("groupSecurity")}</h3>
      <Switch checked={st.encrypt} label={tr("encrypt")} hint={tr("encryptHint")} onchange={(v) => store.set("encrypt", v)} />
      <Switch checked={st.acceptAnyone} label={tr("acceptAnyone")} hint={tr("acceptAnyoneHint")} onchange={(v) => store.set("acceptAnyone", v)} />
      {#if app.me.code}
        <div class="row">
          <div class="lbl"><b>{tr("myCode")}</b><small>{tr("myCodeHint")}</small></div>
          <span class="code mono">{app.me.code}</span>
          <button class="icon-btn" {@attach tip(() => tr("textCopy"))} aria-label={tr("textCopy")} onclick={() => store.copy(app.me.code)}><Icon name="copy" size={14} /></button>
        </div>
      {/if}
    </section>
    <section class="card">
      <h3 class="card-title">
        <Icon name="shield" size={15} />{tr("groupTrusted")}
        {#if app.trusted.length > 1}<button class="btn sm all" onclick={() => (asking = "trusted")}>{tr("trustedClear")}</button>{/if}
      </h3>
      <p class="hint">{tr("trustedHint")}</p>
      {#if app.trusted.length}
        <ul class="trusted">
          {#each app.trusted as d (d.fingerprint)}
            <li>
              <Avatar name={d.name} online={app.devices.some((x) => x.online && x.ip === d.ip)} size={34} />
              <div class="who">
                <b>{d.name}</b>
                <small class={{ pinned: d.pinned }}><Icon name={d.pinned ? "shield" : "info"} size={12} />{tr(d.pinned ? "trustedPinned" : "trustedPlain")}{#if d.lastSeen}&nbsp;· {ago(d.lastSeen, store.now, store.lang)}{/if}</small>
                {#if d.plain}
                  <button type="button" class="plain" {@attach tip(() => tr("trustedPlainEnd"))} onclick={() => store.run("trust_plain_end", { fingerprint: d.fingerprint })}>{tr("trustedPlainOn")}<Icon name="x" size={11} /></button>
                {/if}
              </div>
              <label class="auto">{tr("trustedAuto")}
                <button type="button" class={["switch", { on: d.autoAccept }]} role="switch" aria-checked={d.autoAccept} aria-label={tr("trustedAuto")} onclick={() => store.run("trust_auto", { fingerprint: d.fingerprint, on: !d.autoAccept })}><i></i></button>
              </label>
              <button class="icon-btn quiet" {@attach tip(() => tr("remove"))} aria-label={tr("remove")} onclick={() => store.run("trust_remove", { fingerprint: d.fingerprint })}><Icon name="x" size={14} /></button>
            </li>
          {/each}
        </ul>
      {:else}
        <p class="hint">{tr("trustedNone")}</p>
      {/if}
    </section>
    <section class="card">
      <h3 class="card-title"><Icon name="globe" size={15} />{tr("groupRemote")}</h3>
      <Switch checked={st.remote} label={tr("remoteOn")} hint={tr("remoteOnHint")} onchange={(v) => store.set("remote", v)} />
      {#if app.remote.devices.length}
        <ul class="trusted">
          {#each app.remote.devices as d (d.fingerprint)}
            {const line = $derived(remoteLine(d))}
            <li>
              <Avatar name={d.name} online={d.state === "up"} size={34} />
              <div class="who">
                <b>{d.name}</b>
                <small class={line.tone}>{tr(line.key)}{line.delay ? ` · ${trf("remoteDelay", { ms: line.delay })}` : ""}</small>
                {#if line.tip}<small class="why">{tr(line.tip)}</small>{/if}
              </div>
              <label class="auto" {@attach tip(() => tr("remoteOwnTip"))}>{tr("remoteOwnShort")}
                <button type="button" class={["switch", { on: d.own }]} role="switch" aria-checked={d.own} aria-label={tr("remoteOwn")} onclick={() => store.run("remote_own", { fingerprint: d.fingerprint, on: !d.own })}><i></i></button>
              </label>
              {#if st.remote && d.state !== "up"}
                <button class="icon-btn quiet" {@attach tip(() => tr("remoteRetry"))} aria-label={tr("remoteRetry")} onclick={() => store.run("remote_retry", { fingerprint: d.fingerprint })}><Icon name="refresh" size={14} /></button>
              {/if}
              <button class="icon-btn quiet" {@attach tip(() => tr("remoteRemove"))} aria-label={tr("remoteRemove")} onclick={() => store.run("remote_remove", { fingerprint: d.fingerprint })}><Icon name="x" size={14} /></button>
            </li>
          {/each}
        </ul>
      {:else}
        <p class="hint">{tr("remoteNone")}</p>
      {/if}
      <div class="row col relay">
        <div class="lbl"><b>{tr("relayTitle")}</b><small>{tr("relayHint")}</small></div>
        {#if app.remote.relayKey}
          <div class="line"><span class="ok"><Icon name="check" size={14} />{tr("relaySaved")}</span><button class="btn" onclick={() => store.run("remote_relay_key", { key: "" })}><Icon name="x" size={15} />{tr("relayForget")}</button></div>
        {:else}
          <form class="line" onsubmit={saveRelay}>
            <input class="field mono" type="password" bind:value={relayKey} placeholder="akt_…" aria-label={tr("relayPaste")} autocomplete="off" spellcheck="false" maxlength="200" />
            <button class="btn" disabled={!relayKey.trim()}><Icon name="key" size={15} />{tr("relaySave")}</button>
          </form>
        {/if}
      </div>
    </section>
    <section class="card">
      <h3 class="card-title"><Icon name="file" size={15} />{tr("groupData")}</h3>
      <Switch checked={st.logging} label={tr("logging")} hint={tr("loggingHint")} onchange={(v) => store.set("logging", v)} />
      <div class="row">
        <div class="lbl"><b>{tr("aboutData")}</b><small class="mono path">{app.dataDir}</small></div>
        <button class="btn" onclick={() => store.run("open_data_folder")}><Icon name="folder" size={15} />{tr("openDataFolder")}</button>
      </div>
    </section>
  {:else if store.section === "update"}
    {#if update.offer}
      <UpdateCard leave={() => (store.view = "main")} />
    {/if}
    <section class="card">
      <h3 class="card-title"><Icon name="update" size={15} />{tr("groupUpdates")}</h3>
      <div class="row">
        <div class="lbl">
          <b>{trf("aboutVersion", { v: update.status?.current ?? app.version })}</b>
          {#if checkLine}<small class={checkLine.tone}>{checkLine.text}</small>{/if}
        </div>
        <button class="btn" disabled={update.check === "checking"} onclick={() => update.checkNow()}>
          {#if update.check === "checking"}<span class="spin" aria-hidden="true"></span>{:else}<Icon name="refresh" size={15} />{/if}
          {update.check === "checking" ? tr("checking") : tr("checkUpdates")}
        </button>
      </div>
      <Switch checked={st.autoUpdateCheck} label={tr("autoCheck")} hint={tr("autoCheckHint")} onchange={(v) => store.set("autoUpdateCheck", v)} />
      <Switch checked={st.autoUpdateInstall} disabled={!st.autoUpdateCheck} label={tr("autoInstall")} hint={tr("autoInstallHint")} onchange={(v) => store.set("autoUpdateInstall", v)} />
    </section>
  {:else}
    <AboutCard name="TransferTCP" icon="swap" version={app.version} />
  {/if}
</SettingsFrame>

{#if asking}
  {const all = $derived(asking === "trusted")}
  <Dialog title={tr(all ? "groupTrusted" : "resetSettings")} icon={all ? "shield" : "undo"} onClose={() => (asking = null)}>
    <p>{all ? trf("trustedClearAsk", { n: app.trusted.length }) : tr("resetAsk")}</p>
    {#if !all}<p class="hint">{tr("resetHint")}</p>{/if}
    {#snippet actions()}
      <button class="btn" onclick={() => (asking = null)}>{tr("cancel")}</button>
      <button class="btn danger" onclick={all ? forgetAll : reset}>{tr(all ? "trustedClear" : "resetYes")}</button>
    {/snippet}
  </Dialog>
{/if}

<style>
  .all {
    margin-left: auto;
  }
  .code {
    flex: none;
    letter-spacing: 0.04em;
    white-space: nowrap;
  }
  .card {
    gap: 2px;
  }
  .card-title {
    margin-bottom: 4px;
  }
  /* the on/off rows (Switch) breathe like the other rows */
  .card > :global(label.row) {
    padding: 8px 0;
  }
  .row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    flex-wrap: wrap;
    gap: 8px 16px;
    padding: 10px 0;
  }
  .row.col {
    flex-direction: column;
    flex-wrap: nowrap;
    align-items: stretch;
  }
  .row.col .lbl {
    flex: none;
  }
  .lbl {
    display: flex;
    flex-direction: column;
    gap: 2px;
    flex: 1 1 200px;
    min-width: 0;
  }
  .lbl b {
    font-weight: 600;
  }
  .lbl small,
  .note {
    font-size: 12px;
    color: var(--muted);
    line-height: 1.4;
  }
  .lbl small.tone-ok,
  .note.tone-ok {
    color: var(--ok-text);
  }
  .lbl small.tone-bad,
  .note.tone-bad {
    color: var(--bad-text);
  }
  .note.tone-warn {
    color: var(--warn-text);
  }
  .seg button {
    display: inline-flex;
    align-items: center;
  }
  .path {
    overflow-wrap: anywhere;
    font-size: 11.5px;
  }
  .btns {
    display: flex;
    gap: 8px;
  }

  .path-field {
    flex: 1;
    display: flex;
    align-items: center;
    overflow: hidden;
    white-space: nowrap;
    font-size: 11.5px;
  }
  .line {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .line .field {
    flex: 1 1 200px;
  }
  .line .ok {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    flex: 1 1 200px;
    font-size: 12.5px;
    color: var(--ok-text);
  }
  .num.field {
    flex: none;
    width: 92px;
    text-align: center;
    font-variant-numeric: tabular-nums;
  }
  .unit {
    align-self: center;
    font-size: 12px;
    color: var(--muted);
  }
  .step {
    display: inline-flex;
    align-items: center;
    gap: 10px;
  }
  .step b {
    min-width: 22px;
    text-align: center;
    font-size: 14px;
    font-variant-numeric: tabular-nums;
  }
  .trusted {
    list-style: none;
    padding: 0;
    margin-top: 6px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }
  .trusted li {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 8px 10px;
    border-radius: 13px;
    box-shadow: var(--inset-sm);
  }
  .trusted .plain {
    align-self: flex-start;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    margin-top: 4px;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 11px;
    color: var(--warn-text);
    background: color-mix(in srgb, var(--warn) 16%, transparent);
  }
  .trusted .plain:hover {
    background: color-mix(in srgb, var(--warn) 28%, transparent);
  }
  .trusted .who {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  .trusted b {
    font-weight: 650;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .trusted small {
    display: flex;
    align-items: center;
    gap: 5px;
    font-size: 11.5px;
    color: var(--muted);
  }
  .trusted small.warn {
    color: var(--warn-text);
  }
  .trusted .why {
    line-height: 1.4;
    white-space: normal;
  }
  .trusted small.ok,
  .trusted .pinned {
    color: var(--ok-text);
  }
  .auto {
    display: inline-flex;
    align-items: center;
    gap: 9px;
    font-size: 12px;
    color: var(--muted);
    cursor: pointer;
  }
  .quiet {
    box-shadow: none;
    background: transparent;
  }
</style>
