import type { SeatState } from "../lib/seats";
import type { SeatInfo } from "../lib/types";
import { OutletIcon, QuietIcon, WindowIcon } from "./icons";

const SEAT_STYLE: Record<SeatState, string> = {
  free: "border-emerald-400 bg-white text-navy-900 hover:bg-emerald-50",
  taken: "border-slate-300 bg-slate-200 text-slate-500",
  mine: "border-orange-600 bg-orange-500 text-white",
};

const LABEL: Record<SeatState, string> = { free: "Free", taken: "Taken", mine: "Mine" };

interface SeatMapProps {
  seats: SeatInfo[];
  stateOf(seatId: number): SeatState;
  selectedId: number | null;
  onSelect(id: number): void;
}

/** Seats drawn on a grid at their (x, y) positions from the floor plan. */
export function SeatMap({ seats, stateOf, selectedId, onSelect }: SeatMapProps) {
  if (seats.length === 0) return <p className="py-10 text-center text-sm text-slate-500">No seats on this floor.</p>;
  const columns = Math.max(...seats.map((s) => s.x)) + 1;
  return (
    <div className="overflow-x-auto">
      <div className="grid w-fit gap-3" style={{ gridTemplateColumns: `repeat(${columns}, 4.5rem)` }}>
        {seats.map((seat) => {
          const state = stateOf(seat.id);
          return (
            <button
              key={seat.id}
              type="button"
              data-seat={seat.label}
              data-state={state}
              aria-label={`Seat ${seat.label}, ${LABEL[state].toLowerCase()}`}
              aria-pressed={seat.id === selectedId}
              onClick={() => onSelect(seat.id)}
              style={{ gridColumn: seat.x + 1, gridRow: seat.y + 1 }}
              className={`flex aspect-square flex-col items-center justify-center gap-1 rounded-lg border-2 text-sm font-bold ${SEAT_STYLE[state]} ${
                seat.id === selectedId ? "ring-4 ring-orange-300" : ""
              }`}
            >
              {seat.label}
              <span className="flex h-3.5 gap-0.5 opacity-75">
                {seat.has_outlet && <OutletIcon className="size-3.5" />}
                {seat.is_window && <WindowIcon className="size-3.5" />}
                {seat.is_quiet_zone && <QuietIcon className="size-3.5" />}
              </span>
            </button>
          );
        })}
      </div>
    </div>
  );
}

export function Legend() {
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs text-slate-600">
      {(Object.keys(SEAT_STYLE) as SeatState[]).map((s) => (
        <span key={s} className="inline-flex items-center gap-1.5">
          <span className={`size-3.5 rounded border-2 ${SEAT_STYLE[s]}`} />
          {LABEL[s]}
        </span>
      ))}
      <span className="inline-flex items-center gap-1">
        <OutletIcon className="size-3.5" /> Outlet
      </span>
      <span className="inline-flex items-center gap-1">
        <WindowIcon className="size-3.5" /> Window
      </span>
      <span className="inline-flex items-center gap-1">
        <QuietIcon className="size-3.5" /> Quiet
      </span>
    </div>
  );
}
