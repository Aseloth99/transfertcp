<script lang="ts">
  /**
   * The devices on the network, on the left. A click makes one the target of the send bar (with Ctrl or Shift: several
   * of them); files dropped on a card go to that device at once; the right click (and ⋯) has the rest. While something moves to or from a device its card
   * shows how far it is.
   */
  import { flip } from "svelte/animate";
  import { fade } from "svelte/transition";
  import Icon from "./Icon.svelte";
  import Avatar from "./Avatar.svelte";
  import { frame, tip } from "./tip.svelte";
  import { isActive, PHONE, store } from "./store.svelte";
  import { tr, trf } from "./tr";
  import { ago, percent, rate } from "./format";
  import { remoteLine } from "./remote";
  import type { DeviceView, Transfer } from "./api";

  const devices = $derived(store.app?.devices ?? []);
  const online = $derived(devices.filter((d) => d.online).length);
  const web = $derived(store.app?.web ?? null);
  const code = $derived(store.app?.remote.pairing?.error ? "" : (store.app?.remote.pairing?.code ?? ""));
  const far = (d: DeviceView) => (d.remote ? store.app?.remote.devices.find((r) => r.key === d.key) : undefined);
  let scanning = $state(false);
  let menu = $state<{ d: DeviceView; x: number; y: number } | null>(null);
  let menuEl = $state<HTMLDivElement | null>(null);

  async function scan() {
    if (scanning) return;
    scanning = true;
    const n = await store.run<number>("scan");
    scanning = false;
    if (n !== undefined) store.say("info", n ? trf("scanned", { n }) : tr("scannedNone"));
  }

  /** What moves between this computer and the device now. */
  function moving(d: DeviceView): { done: number; size: number; speed: number; send: boolean } | null {
    let done = 0;
    let size = 0;
    let speed = 0;
    let send = false;
    for (const t of (store.app?.transfers ?? []) as Transfer[]) {
      if (t.ip !== d.ip || !isActive(t.status) || t.awaiting || t.status === "waiting") continue;
      done += t.done;
      size += t.size;
      speed += t.speed;
      send ||= t.direction === "send";
    }
    return size ? { done, size, speed, send } : null;
  }

  function openMenu(e: MouseEvent, d: DeviceView) {
    e.preventDefault();
    e.stopPropagation();
    menu = { d, x: e.clientX, y: e.clientY };
  }
  // kept inside the window's frame
  $effect(() => {
    if (!menu || !menuEl) return;
    const f = frame();
    const r = menuEl.getBoundingClientRect();
    const x = Math.max(f.left + 8, Math.min(menu.x, f.right - r.width - 8));
    const y = Math.max(f.top + 8, Math.min(menu.y, f.bottom - r.height - 8));
    menuEl.style.left = `${x}px`;
    menuEl.style.top = `${y}px`;
    menuEl.style.visibility = "visible";
    menuEl.querySelector<HTMLButtonElement>("button")?.focus({ preventScroll: true });
  });
  function choose(run: (d: DeviceView) => void) {
    const d = menu?.d;
    menu = null;
    if (d) run(d);
  }
  function menuKeys(e: KeyboardEvent) {
    if (!menu) return;
    if (e.key === "Escape") menu = null;
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
    e.preventDefault();
    const all = [...(menuEl?.querySelectorAll<HTMLButtonElement>("button") ?? [])];
    const at = all.indexOf(document.activeElement as HTMLButtonElement);
    all[(at + (e.key === "ArrowDown" ? 1 : -1) + all.length) % all.length]?.focus();
  }
</script>

<svelte:window onkeydown={menuKeys} onblur={() => (menu = null)} />

<section class="devices" aria-label={tr("devices")}>
  <header>
    <h2>{tr("devices")}</h2>
    {#if online}<span class="badge ok">{online}</span>{/if}
    <span class="grow"></span>
    <button class={["icon-btn sm", { busy: scanning }]} {@attach tip(() => tr("devicesScan"))} aria-label={tr("devicesScan")} onclick={scan}><Icon name="radar" size={15} /></button>
    <button class="icon-btn sm" {@attach tip(() => tr("devicesAdd"))} aria-label={tr("devicesAdd")} onclick={() => (store.panel = { kind: "add" })}><Icon name="plus" size={15} /></button>
  </header>

  <div class="list">
    {#each devices as d (d.key)}
      {const m = $derived(moving(d))}
      <div
        class={["card dev", { picked: store.targets.includes(d.key), over: store.over === d.key, away: !d.online }]}
        data-device={d.key}
        animate:flip={{ duration: 220 }}
        in:fade={{ duration: 180 }}
        role="presentation"
        oncontextmenu={(e) => openMenu(e, d)}
      >
        <button class="main" aria-pressed={store.targets.includes(d.key)} onclick={(e) => store.choose(d.key, e.ctrlKey ? "too" : e.shiftKey ? "upto" : "only")} ondblclick={(e) => !e.ctrlKey && !e.shiftKey && store.pickAndSend(false, [d.key])}>
          <Avatar name={d.name} online={d.online} />
          <span class="txt">
            <b>{d.name}</b>
            <small>
              {#if store.over === d.key}
                {d.online ? tr("dropHere") : tr("dropAway")}
              {:else if m}
                <Icon name={m.send ? "arrowUp" : "arrowDown"} size={11} /> {rate(m.speed, store.lang)}
              {:else if far(d)}
                {const line = $derived(remoteLine(far(d)!))}
                <span class={line.tone} {@attach tip(() => line.tip && tr(line.tip))}>{tr(line.key)}{line.delay ? ` · ${trf("remoteDelay", { ms: line.delay })}` : ""}</span>
              {:else if d.online}
                <span class="mono">{d.ip}</span>
              {:else if d.lastSeen}
                {trf("lastSeen", { ago: ago(d.lastSeen, store.now, store.lang) })}
              {:else}
                {tr("offline")}
              {/if}
            </small>
          </span>
        </button>
        <span class="side">
          <button
            class={["mini", { on: d.favorite }]}
            {@attach tip(() => tr(d.favorite ? "starOff" : "starOn"))}
            aria-label={tr(d.favorite ? "starOff" : "starOn")}
            onclick={() => store.run("star_device", { key: d.key, on: !d.favorite })}><Icon name={d.favorite ? "starFilled" : "star"} size={14} /></button>
          <button class="mini" {@attach tip(() => tr("more"))} aria-label={tr("more")} aria-haspopup="menu" onclick={(e) => openMenu(e, d)}><Icon name="more" size={14} /></button>
        </span>
        {#if m}<span class="move" style:width="{percent(m.done, m.size)}%" aria-hidden="true"></span>{/if}
      </div>
    {:else}
      <div class="empty">
        <span class="rings living" aria-hidden="true"><i></i><i></i><i></i><Icon name="laptop" size={24} /></span>
        <b>{tr("devicesNone")}</b>
        <p>{tr("devicesNoneHint")}</p>
        <button class="btn sm" onclick={() => (store.panel = { kind: "add" })}><Icon name="plus" size={14} />{tr("devicesAdd")}</button>
      </div>
    {/each}
  </div>

  {#if code}
    <button class="card phone code" in:fade={{ duration: 180 }} onclick={() => (store.panel = { kind: "add" })}>
      <span class="pic"><Icon name="key" size={18} /></span>
      <span class="txt"><b class="mono">{code}</b><small>{tr("remoteOpenHint")}</small></span>
      <span class="spin" aria-hidden="true"></span>
    </button>
  {/if}
  <button class={["card phone", { over: store.over === PHONE, on: web }]} data-device={PHONE} onclick={() => (store.panel = { kind: "phone" })}>
    <span class="pic"><Icon name="phone" size={19} /></span>
    <span class="txt">
      <b>{tr("phoneTitle")}</b>
      <small>{store.over === PHONE ? tr("phoneDrop") : web?.visitors.length ? trf("phoneHere", { name: web.visitors.map((v) => v.name).join(", ") }) : web ? tr("phoneSubOn") : tr("phoneSub")}</small>
    </span>
    {#if web}<span class="badge ok">{tr("phoneOn")}</span>{/if}
  </button>
</section>

{#if menu}
  <div class="ctx-back" role="presentation" onmousedown={() => (menu = null)} oncontextmenu={(e) => { e.preventDefault(); menu = null; }}></div>
  <div class="ctx" role="menu" tabindex="-1" bind:this={menuEl} style:visibility="hidden">
    <button role="menuitem" onclick={() => choose((d) => store.pickAndSend(false, [d.key]))}><Icon name="file" size={15} hued />{tr("deviceSendFiles")}</button>
    <button role="menuitem" onclick={() => choose((d) => store.pickAndSend(true, [d.key]))}><Icon name="folder" size={15} hued />{tr("deviceSendFolder")}</button>
    <button role="menuitem" onclick={() => choose((d) => (store.panel = { kind: "text", devices: [d.key] }))}><Icon name="text" size={15} hued />{tr("deviceSendText")}</button>
    <button role="menuitem" onclick={() => choose((d) => (store.panel = { kind: "sync", folder: "", device: d.key }))}><Icon name="sync" size={15} hued />{tr("deviceSync")}</button>
    <hr />
    {#if devices.length > 1}
      {const on = $derived(store.targets.includes(menu.d.key))}
      <button role="menuitem" onclick={() => choose((d) => store.choose(d.key, "too"))}><Icon name={on ? "minus" : "check"} size={15} hued />{tr(on ? "deviceUnselect" : "deviceSelect")}</button>
    {/if}
    {#if !menu.d.remote}
      <button role="menuitem" onclick={() => choose((d) => void store.copy(d.ip))}><Icon name="copy" size={15} hued />{tr("deviceCopyIp")}</button>
    {:else if !menu.d.online}
      <button role="menuitem" onclick={() => choose((d) => void store.run("remote_retry", { fingerprint: far(d)?.fingerprint ?? "" }))}><Icon name="refresh" size={15} hued />{tr("remoteRetry")}</button>
    {/if}
    <button role="menuitem" onclick={() => choose((d) => (store.panel = { kind: "rename", device: d.key }))}><Icon name="edit" size={15} hued />{tr("deviceRename")}</button>
    <button class="danger" role="menuitem" onclick={() => choose((d) => void store.run("forget_device", { key: d.key }))}><Icon name="trash" size={15} hued />{tr(menu.d.remote ? "remoteRemove" : "deviceForget")}</button>
  </div>
{/if}

<style>
  .devices {
    flex: none;
    width: 292px;
    display: flex;
    flex-direction: column;
    min-height: 0;
    border-radius: 20px;
    box-shadow: var(--inset-sm);
    padding: 12px 4px 4px;
  }
  header {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 0 12px 8px 14px;
  }
  h2 {
    font-size: 13px;
    font-weight: 650;
  }
  .grow {
    flex: 1;
  }
  .icon-btn.sm {
    width: 28px;
    height: 28px;
    border-radius: 9px;
  }
  .icon-btn.busy {
    color: var(--accent-text);
  }
  .icon-btn.busy :global(svg) {
    animation: spin 1.3s linear infinite;
  }
  .list {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 6px 8px 14px 10px;
  }
  .dev {
    position: relative;
    flex-direction: row;
    align-items: center;
    gap: 0;
    padding: 0 6px 0 0;
    border-radius: 16px;
    box-shadow: var(--raised-sm);
    flex: none;
    overflow: hidden;
    transition:
      box-shadow 0.16s,
      transform 0.16s;
  }
  .dev.picked {
    box-shadow:
      var(--raised-sm),
      inset 0 0 0 2px color-mix(in srgb, var(--accent) 60%, transparent);
  }
  .dev.over {
    transform: scale(1.025);
    box-shadow:
      var(--raised-sm),
      inset 0 0 0 2px var(--accent),
      0 0 18px color-mix(in srgb, var(--accent) 45%, transparent);
  }
  /* always there, under the list: a phone needs no app */
  .phone {
    flex: none;
    flex-direction: row;
    align-items: center;
    gap: 11px;
    margin: 2px 10px 10px;
    padding: 10px;
    border-radius: 16px;
    box-shadow: var(--raised-sm);
    text-align: left;
    transition:
      box-shadow 0.16s,
      transform 0.16s;
  }
  .phone .txt {
    flex: 1;
  }
  .phone.code {
    margin-bottom: 8px;
  }
  .phone.code b {
    font-size: 12px;
    letter-spacing: 0.02em;
  }
  small .warn {
    color: var(--warn-text);
  }
  small .ok {
    color: var(--ok-text);
  }
  .phone small {
    overflow: hidden;
    text-overflow: ellipsis;
    display: block;
  }
  .phone.on .pic {
    color: var(--on-accent);
    background: var(--accent-fill);
  }
  .phone.over {
    transform: scale(1.025);
    box-shadow:
      var(--raised-sm),
      inset 0 0 0 2px var(--accent),
      0 0 18px color-mix(in srgb, var(--accent) 45%, transparent);
  }
  .pic {
    flex: none;
    width: 36px;
    height: 36px;
    border-radius: 32%;
    display: grid;
    place-items: center;
    color: var(--accent-text);
    background: color-mix(in srgb, var(--accent) 16%, transparent);
  }
  .main {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 11px;
    padding: 10px 4px 10px 10px;
    background: transparent;
    text-align: left;
    border-radius: 16px;
  }
  .main:focus-visible {
    outline-offset: -3px;
  }
  .txt {
    min-width: 0;
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  .txt b {
    font-size: 13px;
    font-weight: 650;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .away .txt b {
    color: var(--muted);
  }
  small {
    display: flex;
    align-items: center;
    gap: 3px;
    font-size: 11.5px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  small .mono {
    font-size: 11px;
  }
  .over small {
    color: var(--accent-text);
    font-weight: 600;
  }
  .side {
    display: flex;
    flex: none;
  }
  .mini {
    width: 24px;
    height: 28px;
    border-radius: 8px;
    display: grid;
    place-items: center;
    background: transparent;
    color: var(--muted);
    opacity: 0;
    transition: opacity 0.12s;
  }
  .mini.on {
    opacity: 1;
    color: var(--warn);
  }
  .dev:hover .mini,
  .mini:focus-visible {
    opacity: 1;
  }
  .mini:hover {
    color: var(--text);
  }
  .mini.on:hover {
    color: var(--warn);
  }
  .move {
    position: absolute;
    left: 0;
    bottom: 0;
    height: 3px;
    background: var(--accent);
    border-radius: 0 2px 2px 0;
    transition: width 0.45s linear;
  }
  .ctx-back {
    position: fixed;
    inset: 0;
    z-index: 55;
  }
  .empty {
    flex: 1;
    padding: 18px 14px;
  }
  /* searching: rings go out from this computer */
  .rings {
    position: relative;
    width: 96px;
    height: 96px;
    display: grid;
    place-items: center;
    color: var(--accent-text);
    margin-bottom: 8px;
  }
  .rings i {
    position: absolute;
    inset: 0;
    border-radius: 50%;
    border: 2px solid var(--accent);
    opacity: 0;
    animation: ring 3s ease-out infinite;
  }
  .rings i:nth-child(2) {
    animation-delay: 1s;
  }
  .rings i:nth-child(3) {
    animation-delay: 2s;
  }
  @keyframes ring {
    0% {
      transform: scale(0.35);
      opacity: 0.75;
    }
    100% {
      transform: scale(1);
      opacity: 0;
    }
  }
</style>
