"use client";

import { type KeyboardEvent, type ReactNode, useId, useRef, useState } from "react";
import type { ScreenerPreset } from "@/lib/api/types";
import { presetZones } from "./screener-model";

/** One labelled radiogroup of chips; arrows move and select within it. */
function PresetZone({
  label,
  presets,
  selected,
  onSelect,
}: {
  label: string;
  presets: ScreenerPreset[];
  selected: string | null;
  onSelect: (key: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const index = presets.findIndex((p) => p.key === selected);

  const onKeyDown = (event: KeyboardEvent) => {
    const last = presets.length - 1;
    const current = Math.max(index, 0);
    let next: number | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowDown") next = current === last ? 0 : current + 1;
    else if (event.key === "ArrowLeft" || event.key === "ArrowUp") next = current === 0 ? last : current - 1;
    else if (event.key === "Home") next = 0;
    else if (event.key === "End") next = last;
    if (next === null) return;
    event.preventDefault();
    onSelect(presets[next].key);
    ref.current?.querySelectorAll<HTMLButtonElement>("button")[next]?.focus();
  };

  if (presets.length === 0) return null;
  return (
    <div className="sc-preset-zone">
      <span className="sc-preset-zone-label" aria-hidden="true">{label}</span>
      <div ref={ref} className="sc-presets" role="radiogroup" aria-label={label} onKeyDown={onKeyDown}>
        {presets.map((preset, i) => (
          <button
            key={preset.key}
            type="button"
            role="radio"
            aria-checked={preset.key === selected}
            tabIndex={preset.key === selected || (index < 0 && i === 0) ? 0 : -1}
            className="sc-preset"
            onClick={() => onSelect(preset.key)}
          >
            {preset.label}
          </button>
        ))}
      </div>
    </div>
  );
}

/**
 * 策略快選: the presets that did better in the study on top, the rest behind 更多條件 (open by itself when the
 * selected preset is one of them, so a deep link shows its chip). Single choice across zones.
 */
export function PresetRow({
  presets,
  selected,
  onSelect,
  children,
}: {
  presets: ScreenerPreset[];
  selected: string | null;
  onSelect: (key: string) => void;
  /** Extra content inside the section, after the description (the preset's past record). */
  children?: ReactNode;
}) {
  const zones = presetZones(presets);
  const rest = [...zones.other, ...zones.data];
  /** null = the user has not opened or closed it. */
  const [userOpen, setUserOpen] = useState<boolean | null>(null);
  const open = userOpen ?? (zones.recommended.length === 0 || rest.some((p) => p.key === selected));
  const moreId = useId();

  const description = presets.find((p) => p.key === selected)?.description;
  return (
    <section className="sc-presets-wrap" aria-labelledby="sc-presets-title">
      <h2 id="sc-presets-title" className="sr-only">策略快選</h2>
      <PresetZone label="研究中表現較好" presets={zones.recommended} selected={selected} onSelect={onSelect} />
      {rest.length > 0 && (
        <>
          <button
            type="button"
            className="button small sc-preset-more"
            aria-expanded={open}
            aria-controls={moreId}
            onClick={() => setUserOpen(!open)}
          >
            {open ? "收起更多條件" : `更多條件（${rest.length}）`}
          </button>
          <div id={moreId} className="sc-preset-rest" hidden={!open}>
            <PresetZone label="其他條件" presets={zones.other} selected={selected} onSelect={onSelect} />
            <PresetZone label="僅陳列資料" presets={zones.data} selected={selected} onSelect={onSelect} />
          </div>
        </>
      )}
      {description && <p className="sc-preset-desc">{description}</p>}
      {children}
    </section>
  );
}
