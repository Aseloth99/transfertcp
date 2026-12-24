<script lang="ts">
  /** A short list of devices to choose one or several from (the dialogs). */
  import Avatar from "./Avatar.svelte";
  import Icon from "./Icon.svelte";
  import { tr } from "./tr";
  import type { DeviceView } from "./api";

  let {
    devices,
    value = $bindable([]),
    many = false,
    offline = false,
    none = "",
    onDouble,
  }: {
    devices: DeviceView[];
    value: string[];
    many?: boolean;
    /** Devices that are away can be chosen too (a folder in sync waits for them). */
    offline?: boolean;
    none?: string;
    onDouble?: () => void;
  } = $props();
  const shown = $derived(offline ? devices : devices.filter((d) => d.online));
  // the only one there is is the one that is meant
  $effect(() => {
    const left = value.filter((k) => shown.some((d) => d.key === k));
    if (left.length !== value.length) value = left;
    else if (!value.length && shown.length === 1) value = [shown[0].key];
  });
  function click(key: string) {
    if (!many) value = [key];
    else value = value.includes(key) ? value.filter((k) => k !== key) : [...value, key];
  }
  function double(key: string) {
    if (!value.includes(key)) value = [...value, key]; // its two clicks took it out again
    onDouble?.();
  }
</script>

<div class="pick" role={many ? "group" : "radiogroup"} aria-label={tr("devices")}>
  {#each shown as d (d.key)}
    {const on = $derived(value.includes(d.key))}
    <button class={{ on }} role={many ? "checkbox" : "radio"} aria-checked={on} onclick={() => click(d.key)} ondblclick={() => double(d.key)}>
      <Avatar name={d.name} online={d.online} size={32} />
      <span><b>{d.name}</b>{#if d.remote}<small>{tr(d.online ? "remotePlain" : "remoteAway")}</small>{:else}<small class="mono">{d.ip}</small>{/if}</span>
      {#if many && shown.length > 1}<i class="box">{#if on}<Icon name="check" size={13} />{/if}</i>{:else if on}<Icon name="check" size={16} />{/if}
    </button>
  {:else}
    <p class="hint">{none || tr("pickNoDevice")}</p>
  {/each}
</div>

<style>
  .pick {
    display: flex;
    flex-direction: column;
    gap: 8px;
    max-height: 236px;
    overflow-y: auto;
    padding: 4px;
    margin: 0 -4px;
  }
  button {
    display: flex;
    align-items: center;
    gap: 11px;
    padding: 8px 12px 8px 9px;
    border-radius: 13px;
    box-shadow: var(--raised-sm);
    text-align: left;
    flex: none;
  }
  button.on {
    box-shadow:
      var(--inset-sm),
      inset 0 0 0 2px color-mix(in srgb, var(--accent) 65%, transparent);
  }
  button > :global(svg) {
    color: var(--accent-text);
  }
  .box {
    flex: none;
    width: 20px;
    height: 20px;
    border-radius: 7px;
    display: grid;
    place-items: center;
    box-shadow: var(--inset-sm);
  }
  .on .box {
    color: var(--on-accent);
    background: var(--accent-fill);
    box-shadow: none;
  }
  span {
    flex: 1;
    min-width: 0;
    display: flex;
    flex-direction: column;
  }
  b {
    font-weight: 650;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  small {
    font-size: 11px;
    color: var(--muted);
  }
</style>
