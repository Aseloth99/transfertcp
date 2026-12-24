<script lang="ts">
  /** A device's own tile: a colour that always belongs to its name (so devices are told apart at a glance), its first letters and a light for "online". */
  import { ACCENTS, ACCENT_ORDER } from "./prefs";
  import { store } from "./store.svelte";
  import { initials, nameHue } from "./format";

  let { name, online, size = 36 }: { name: string; online: boolean; size?: number } = $props();
  /** Counts the times it came while we were looking: each one sends a ring out. */
  let came = $state(0);
  let before: boolean | null = null;
  $effect(() => {
    if (online && before === false) came += 1;
    before = online;
  });
  const colour = $derived(ACCENTS[ACCENT_ORDER[nameHue(name) % ACCENT_ORDER.length]][store.theme]);
</script>

<span class={["ava", { online }]} style:--c={colour.accent} style:--ct={colour.text} style:width="{size}px" style:height="{size}px" style:font-size="{Math.round(size * 0.36)}px" aria-hidden="true">
  {#key came}{#if came}<i class="came"></i>{/if}{/key}
  {initials(name)}
  <i class={["led", { on: online }]}></i>
</span>

<style>
  .ava {
    position: relative;
    flex: none;
    display: grid;
    place-items: center;
    border-radius: 32%;
    font-weight: 700;
    letter-spacing: 0.01em;
    color: var(--muted);
    background: color-mix(in srgb, var(--text) 7%, transparent);
    transition:
      color 400ms ease,
      background-color 400ms ease;
  }
  .came {
    position: absolute;
    inset: 0;
    border-radius: inherit;
    border: 2px solid var(--c);
    pointer-events: none;
    opacity: 0;
    animation: came 1100ms cubic-bezier(0.2, 0.7, 0.3, 1) 2;
  }
  @keyframes came {
    0% {
      transform: scale(1);
      opacity: 0.85;
    }
    100% {
      transform: scale(1.7);
      opacity: 0;
    }
  }
  .ava.online {
    color: var(--ct);
    background: color-mix(in srgb, var(--c) 20%, transparent);
  }
  .led {
    position: absolute;
    right: -2px;
    bottom: -2px;
    width: 10px;
    height: 10px;
    border: 2px solid var(--ring, var(--bg));
    background-clip: padding-box;
    box-shadow: none;
  }
  :global(:root[data-style="glass"]) .led {
    border-color: transparent;
  }
</style>
