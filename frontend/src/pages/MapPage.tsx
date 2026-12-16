import { useCallback, useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";

import { Legend, SeatMap } from "../components/SeatMap";
import { DatePicker, SlotPicker } from "../components/TimePicker";
import { Wordmark } from "../components/Wordmark";
import { useAuth } from "../context/AuthContext";
import { useReservations } from "../context/ReservationContext";
import { useNow } from "../hooks/useNow";
import { useSeatMap } from "../hooks/useSeatMap";
import { ApiError, request } from "../lib/api";
import { friendlyError } from "../lib/errors";
import { seatState, type TimeRange } from "../lib/seats";
import {
  SLOT_MS,
  bookableDates,
  campusDate,
  campusHour,
  ceilToSlot,
  daySlots,
  formatCountdown,
  formatDate,
  formatRange,
} from "../lib/time";
import type { Library } from "../lib/types";

interface FloorOption {
  id: number;
  label: string;
}

/** Default block: the next slot today (1 hour), or 10:00-11:00 on other days. */
function defaultRange(slots: number[], date: string, now: number): TimeRange | null {
  const last = slots[slots.length - 1];
  if (last === undefined) return null;
  const start =
    date === campusDate(now)
      ? ceilToSlot(now)
      : (slots.find((s) => campusHour(s) === 10 && new Date(s).getUTCMinutes() === 0) ?? slots[0]!);
  if (start > last) return null;
  return { start, end: Math.min(start + 2 * SLOT_MS, last + SLOT_MS) };
}

export function MapPage() {
  const { user, logout } = useAuth();
  const [params, setParams] = useSearchParams();
  const now = useNow(1000);
  const today = campusDate(now);
  // eslint-disable-next-line react-hooks/exhaustive-deps -- recompute only when the campus day changes
  const dates = useMemo(() => bookableDates(now), [today]);
  const [floors, setFloors] = useState<FloorOption[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    request<Library[]>("/libraries")
      .then((libs) => setFloors(libs.flatMap((l) => l.floors.map((f) => ({ id: f.id, label: `${l.name} · ${f.name}` })))))
      .catch((e: unknown) => setLoadError(friendlyError(e)));
  }, []);

  const requestedFloor = Number(params.get("floor"));
  const floorId = floors?.some((f) => f.id === requestedFloor) ? requestedFloor : floors?.[0]?.id;
  const requestedDate = params.get("date");
  const date = requestedDate && dates.includes(requestedDate) ? requestedDate : dates[0]!;
  const go = (next: { floor?: number; date?: string }) =>
    setParams({ floor: String(next.floor ?? floorId ?? ""), date: next.date ?? date }, { replace: true });

  return (
    <div className="min-h-dvh">
      <header className="bg-navy-800">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-4">
          <Wordmark light />
          <div className="flex items-center gap-3 text-sm text-navy-100">
            <span className="hidden sm:inline">{user?.email}</span>
            <button type="button" onClick={() => void logout()} className="rounded-lg px-2 py-1 hover:bg-white/10">
              Log out
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-4 px-4 py-6">
        <div className="flex flex-wrap gap-3">
          {floors && floors.length > 0 && (
            <select className="input w-auto" value={floorId} onChange={(e) => go({ floor: Number(e.target.value) })} aria-label="Floor">
              {floors.map((f) => (
                <option key={f.id} value={f.id}>
                  {f.label}
                </option>
              ))}
            </select>
          )}
          <DatePicker dates={dates} value={date} now={now} onChange={(d) => go({ date: d })} />
        </div>

        {loadError && <p className="text-sm text-red-700">{loadError}</p>}
        {floors && floors.length === 0 && <p className="text-sm text-slate-600">No libraries have been set up yet.</p>}
        {!floors && !loadError && <p className="text-sm text-slate-500">Loading…</p>}
        {floorId !== undefined && <FloorView key={`${floorId}:${date}`} floorId={floorId} date={date} now={now} />}
      </main>
    </div>
  );
}

function FloorView({ floorId, date, now }: { floorId: number; date: string; now: number }) {
  const { seatMap, occupancy, error, live, refetch } = useSeatMap(floorId, date);
  const { hold, booking, expiredHold, dismissExpired, placeHold, confirmHold, releaseHold, cancelBooking } = useReservations();
  const [picked, setPicked] = useState<TimeRange | null>(null);
  const [selectedSeat, setSelectedSeat] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionError, setActionError] = useState<string | null>(null);

  const slots = useMemo(() => (seatMap ? daySlots(seatMap.day_start, seatMap.day_end) : []), [seatMap]);
  const dayStart = slots[0] ?? 0;
  const dayEnd = (slots[slots.length - 1] ?? 0) + SLOT_MS;
  const inDay = (r: TimeRange | null): r is TimeRange => !!r && r.start >= dayStart && r.end <= dayEnd;

  // An open hold on this floor pins the time block and seat to it.
  const holdHere = hold?.floor_id === floorId ? hold : null;
  const holdRange = holdHere ? { start: Date.parse(holdHere.slot_start), end: Date.parse(holdHere.slot_end) } : null;
  const range = inDay(holdRange) ? holdRange : inDay(picked) ? picked : defaultRange(slots, date, now);
  const activeSeat = holdHere?.seat_id ?? selectedSeat;

  const stateOf = useCallback(
    (seatId: number) => (range ? seatState(seatId, range, occupancy, hold, booking) : "free"),
    [range, occupancy, hold, booking],
  );

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setActionError(null);
    try {
      await action();
    } catch (e) {
      setActionError(friendlyError(e));
      if (e instanceof ApiError && e.code === "seat_unavailable") refetch();
    } finally {
      setBusy(false);
    }
  };

  if (error && !seatMap) return <p className="text-sm text-red-700">{friendlyError(error)}</p>;
  if (!seatMap) return <p className="text-sm text-slate-500">Loading floor map…</p>;

  const seatLabel = (id: number) => seatMap.seats.find((s) => s.id === id)?.label ?? `#${id}`;
  const seat = seatMap.seats.find((s) => s.id === activeSeat) ?? null;

  let panel;
  if (booking) {
    const start = Date.parse(booking.slot_start);
    panel = (
      <>
        <h2 className="font-bold text-navy-900">Your booking</h2>
        <p className="text-sm text-slate-700">
          Seat <strong>{booking.location?.label ?? booking.seat_id}</strong>
          {booking.location && ` · ${booking.location.library_name}, ${booking.location.floor_name}`}
          <br />
          {formatDate(campusDate(start))}, {formatRange(start, Date.parse(booking.slot_end))}
        </p>
        <button type="button" className="btn-ghost w-full" disabled={busy} onClick={() => run(() => cancelBooking(booking.id))}>
          {busy ? "Cancelling…" : "Cancel booking"}
        </button>
      </>
    );
  } else if (hold) {
    const remaining = Date.parse(hold.expires_at) - now;
    panel = (
      <>
        <h2 className="font-bold text-navy-900">
          Seat {holdHere ? seatLabel(hold.seat_id) : "(another floor)"} on hold
        </h2>
        <p className="text-sm text-slate-700">
          {formatRange(Date.parse(hold.slot_start), Date.parse(hold.slot_end))} ·{" "}
          <strong className={remaining < 60_000 ? "text-red-600" : "text-orange-600"} role="timer">
            {formatCountdown(remaining)} left
          </strong>{" "}
          to confirm
        </p>
        <button type="button" className="btn-primary w-full" disabled={busy} onClick={() => run(confirmHold)}>
          {busy ? "Working…" : "Confirm booking"}
        </button>
        <button type="button" className="btn-ghost w-full" disabled={busy} onClick={() => run(releaseHold)}>
          Release
        </button>
      </>
    );
  } else if (seat && range) {
    const state = stateOf(seat.id);
    panel = (
      <>
        <h2 className="font-bold text-navy-900">Seat {seat.label}</h2>
        <p className="text-sm text-slate-700">
          {formatRange(range.start, range.end)} · {state === "free" ? "Free" : "Taken for part of this time"}
        </p>
        <button
          type="button"
          className="btn-primary w-full"
          disabled={busy || state !== "free"}
          onClick={() => run(() => placeHold(seat.id, range.start, range.end))}
        >
          {busy ? "Holding…" : "Hold for 5 minutes"}
        </button>
      </>
    );
  } else {
    panel = <p className="text-sm text-slate-600">Pick a time block, then tap a free seat.</p>;
  }

  return (
    <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_18rem]">
      <section className="card min-w-0 space-y-5 p-4">
        <div className="flex items-center justify-between">
          <h1 className="text-lg font-bold text-navy-900">{seatMap.name}</h1>
          <span className={`text-xs font-semibold ${live === "live" ? "text-emerald-600" : "text-amber-600"}`} role="status">
            ● {live === "live" ? "Live" : "Reconnecting…"}
          </span>
        </div>
        <SlotPicker
          slots={slots}
          value={range}
          now={now}
          onChange={(r) => {
            setPicked(r);
            setActionError(null);
          }}
        />
        <SeatMap
          seats={seatMap.seats}
          stateOf={stateOf}
          selectedId={activeSeat}
          onSelect={(id) => {
            if (holdHere) return;
            setActionError(null);
            setSelectedSeat((cur) => (cur === id ? null : id));
          }}
        />
        <Legend />
      </section>

      <aside className="card h-fit space-y-3 p-4 lg:sticky lg:top-4">
        {expiredHold && !hold && (
          <p className="rounded-lg bg-amber-50 px-3 py-2 text-sm text-amber-800">
            Your hold expired before you confirmed.{" "}
            <button type="button" className="underline" onClick={dismissExpired}>
              OK
            </button>
          </p>
        )}
        {panel}
        {actionError && (
          <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">
            {actionError}
          </p>
        )}
      </aside>
    </div>
  );
}
