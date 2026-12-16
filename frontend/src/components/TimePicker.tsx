import { useEffect, useRef } from "react";

import type { TimeRange } from "../lib/seats";
import { MAX_SLOTS, SLOT_MS, formatDuration, formatHour, formatRange, isSlotBookable, relativeDayLabel } from "../lib/time";

export function DatePicker({ dates, value, now, onChange }: { dates: string[]; value: string; now: number; onChange(date: string): void }) {
  return (
    <select className="input w-auto" value={value} onChange={(e) => onChange(e.target.value)} aria-label="Date">
      {dates.map((d) => (
        <option key={d} value={d}>
          {relativeDayLabel(d, now)} · {d}
        </option>
      ))}
    </select>
  );
}

/**
 * A row of 30-minute slots. Tap a start time, then tap an end time (up to 4
 * hours later); tapping anywhere else starts a new block.
 */
export function SlotPicker({
  slots,
  value,
  now,
  onChange,
}: {
  slots: number[];
  value: TimeRange | null;
  now: number;
  onChange(range: TimeRange): void;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  // On first render, scroll the selected block into view (the row starts at midnight).
  useEffect(() => {
    scroller.current?.querySelector('[aria-pressed="true"]')?.scrollIntoView({ block: "nearest", inline: "center" });
  }, []);

  const count = value ? Math.round((value.end - value.start) / SLOT_MS) : 0;
  const pick = (slot: number) => {
    if (value && count === 1 && slot > value.start && slot - value.start < MAX_SLOTS * SLOT_MS) {
      onChange({ start: value.start, end: slot + SLOT_MS });
    } else {
      onChange({ start: slot, end: slot + SLOT_MS });
    }
  };

  return (
    <div>
      <p className="mb-2 text-sm text-slate-600">
        <strong className="text-navy-900">{value ? formatRange(value.start, value.end) : "Pick a time"}</strong>
        {value && ` · ${formatDuration(value.end - value.start)}`}
        <span className="ml-2 text-slate-400">Tap a start time, then an end time (max 4h)</span>
      </p>
      <div ref={scroller} className="overflow-x-auto pt-4 pb-1">
        <div className="flex">
          {slots.map((slot) => {
            const selected = !!value && slot >= value.start && slot < value.end;
            const bookable = isSlotBookable(slot, now);
            const onHour = new Date(slot).getUTCMinutes() === 0;
            return (
              <div key={slot} className="relative w-9 shrink-0">
                {onHour && <span className="absolute -top-4 left-0 text-[10px] whitespace-nowrap text-slate-500">{formatHour(slot)}</span>}
                <button
                  type="button"
                  aria-pressed={selected}
                  aria-label={formatRange(slot, slot + SLOT_MS)}
                  disabled={!bookable}
                  onClick={() => pick(slot)}
                  className={`block h-9 w-full border-y border-l border-slate-200 ${
                    selected ? "border-orange-500 bg-orange-500" : bookable ? "bg-white hover:bg-orange-50" : "bg-slate-100"
                  }`}
                />
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
