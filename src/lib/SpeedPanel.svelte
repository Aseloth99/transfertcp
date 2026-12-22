<script lang="ts">
  /**
   * The last minute in one picture: bytes per second sent and received (one scale, two lines), with the time and the
   * amount left. It is there while files move and for a minute afterwards.
   */
  import { slide } from "svelte/transition";
  import { store } from "./store.svelte";
  import { tr, trf } from "./tr";
  import { duration, rate, size } from "./format";
  import { graph, remaining } from "./speed";

  /** Seconds between two points (appstate.rs samples every half second). */
  const STEP = 0.5;
  let w = $state(400);
  const h = 74;

  const s = $derived(store.speed);
  const live = $derived(store.active.some((t) => t.status === "transferring"));
  const shown = $derived(live || s.sent.some((v) => v > 0) || s.received.some((v) => v > 0));
  const g = $derived(graph(s, w, h));
  const left = $derived(remaining(store.active));
  const last = (a: number[]) => a[a.length - 1] ?? 0;

  let at = $state<number | null>(null);
  const hover = $derived(at === null ? null : { x: g.x(at), sent: s.sent[at] ?? 0, received: s.received[at] ?? 0, s: Math.round((g.n - 1 - at) * STEP) });
  function move(e: PointerEvent) {
    const r = (e.currentTarget as SVGElement).getBoundingClientRect();
    at = Math.max(0, Math.min(g.n - 1, Math.round(((e.clientX - r.left) / r.width) * (g.n - 1))));
  }
</script>

{#if shown}
  <section class="card speed" transition:slide={{ duration: 200 }} aria-label={tr("speedNow")}>
    <div class="nums">
      <div class="num"><span class="lab"><i style:background="var(--sent)"></i>{tr("speedSent")}</span><b>{rate(last(s.sent), store.lang)}</b></div>
      <div class="num"><span class="lab"><i style:background="var(--received)"></i>{tr("speedReceived")}</span><b>{rate(last(s.received), store.lang)}</b></div>
    </div>
    <div class="plot" bind:clientWidth={w}>
      <svg width={w} height={h} role="img" aria-label={tr("speedGraph")} onpointermove={move} onpointerleave={() => (at = null)}>
        <line class="grid" x1="0" x2={w} y1={h - 1} y2={h - 1} />
        <line class="grid" x1="0" x2={w} y1="12" y2="12" />
        <path d={g.receivedArea} fill="var(--received)" opacity="0.1" />
        <path d={g.sentArea} fill="var(--sent)" opacity="0.1" />
        <path d={g.received} stroke="var(--received)" class="ln" />
        <path d={g.sent} stroke="var(--sent)" class="ln" />
        {#if hover}
          <line class="cross" x1={hover.x} x2={hover.x} y1="0" y2={h} />
          <circle cx={hover.x} cy={g.y(hover.received)} r="4" fill="var(--received)" class="dot" />
          <circle cx={hover.x} cy={g.y(hover.sent)} r="4" fill="var(--sent)" class="dot" />
        {/if}
      </svg>
      <span class="max">{rate(g.max, store.lang)}</span>
      {#if hover}
        <div class="read" style:left="{Math.max(74, Math.min(w - 74, hover.x))}px">
          <span>{hover.s ? trf("speedAgo", { s: hover.s }) : tr("speedNowPoint")}</span>
          <span><i style:background="var(--sent)"></i>{rate(hover.sent, store.lang)}</span>
          <span><i style:background="var(--received)"></i>{rate(hover.received, store.lang)}</span>
        </div>
      {/if}
    </div>
    <div class="nums end">
      <div class="num"><span class="lab">{tr("speedLeft")}</span><b>{left.eta === null ? tr("speedLeftNone") : duration(left.eta, store.lang)}</b></div>
      <div class="num"><span class="lab">{tr("speedQueue")}</span><b>{left.bytes ? size(left.bytes, store.lang) : tr("speedLeftNone")}</b></div>
    </div>
  </section>
{/if}

<style>
  .speed {
    flex: none;
    flex-direction: row;
    align-items: stretch;
    gap: 18px;
    padding: 12px 16px;
  }
  .nums {
    flex: none;
    width: 104px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
    gap: 8px;
  }
  .num {
    display: flex;
    flex-direction: column;
    gap: 1px;
  }
  .lab {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 11.5px;
    color: var(--muted);
  }
  .lab i,
  .read i {
    width: 8px;
    height: 8px;
    border-radius: 3px;
    flex: none;
  }
  .num b {
    font-size: 15px;
    font-weight: 650;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .plot {
    position: relative;
    flex: 1;
    min-width: 0;
    height: 74px;
  }
  svg {
    display: block;
    overflow: visible;
  }
  .grid {
    stroke: color-mix(in srgb, var(--text) 12%, transparent);
    stroke-width: 1;
  }
  .ln {
    fill: none;
    stroke-width: 2;
    stroke-linejoin: round;
    stroke-linecap: round;
  }
  .cross {
    stroke: color-mix(in srgb, var(--text) 40%, transparent);
    stroke-width: 1;
  }
  .dot {
    stroke: var(--dot-ring, var(--bg));
    stroke-width: 2;
  }
  .max {
    position: absolute;
    right: 0;
    top: -4px;
    font-size: 10.5px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    pointer-events: none;
  }
  .read {
    position: absolute;
    top: 16px;
    translate: -50% 0;
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 6px 9px;
    border-radius: 9px;
    font-size: 11.5px;
    white-space: nowrap;
    font-variant-numeric: tabular-nums;
    background: var(--read-bg, color-mix(in srgb, var(--bg) 92%, var(--text)));
    box-shadow: 0 4px 14px rgba(0, 0, 0, 0.28);
    pointer-events: none;
    z-index: 2;
  }
  .read span {
    display: flex;
    align-items: center;
    gap: 6px;
  }
  .read span:first-child {
    color: var(--muted);
  }
  :global(:root[data-style="glass"]) .speed {
    --dot-ring: transparent;
    --read-bg: var(--g-base);
  }
</style>
