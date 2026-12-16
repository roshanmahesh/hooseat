/**
 * Seat occupancy for a floor-day, and what colour each seat should be.
 *
 * The seat map gives busy *ranges* per seat; live updates arrive as ranges
 * too. Both are expanded into a per-slot map (seat -> slot start -> status)
 * so an update can flip exactly the slots it names, and a selected block of
 * any length can be checked slot by slot.
 */

import type { Booking, BusyStatus, Hold, SeatMap, SeatUpdate } from "./types";
import { SLOT_MS, overlaps } from "./time";

export type Occupancy = ReadonlyMap<number, ReadonlyMap<number, BusyStatus>>;

export type SeatState = "free" | "taken" | "mine";

export interface TimeRange {
  start: number;
  end: number;
}

export function occupancyFromSeatMap(map: SeatMap): Occupancy {
  const occ = new Map<number, Map<number, BusyStatus>>();
  for (const seat of map.seats) {
    const slots = new Map<number, BusyStatus>();
    for (const range of seat.busy) {
      for (let t = Date.parse(range.start), end = Date.parse(range.end); t < end; t += SLOT_MS) {
        slots.set(t, range.status);
      }
    }
    occ.set(seat.id, slots);
  }
  return occ;
}

/** Apply one live update; returns a new map (only the touched seat is copied). */
export function applySeatUpdate(occ: Occupancy, update: SeatUpdate): Occupancy {
  const current = occ.get(update.seat_id);
  if (!current) return occ;
  const slots = new Map(current);
  for (let t = Date.parse(update.slot_start), end = Date.parse(update.slot_end); t < end; t += SLOT_MS) {
    if (update.status === "free") slots.delete(t);
    else slots.set(t, update.status);
  }
  const next = new Map(occ);
  next.set(update.seat_id, slots);
  return next;
}

function covers(seatId: number, range: TimeRange, r: Hold | Booking | null): boolean {
  return !!r && r.seat_id === seatId && overlaps(range.start, range.end, Date.parse(r.slot_start), Date.parse(r.slot_end));
}

/**
 * "mine" if my hold or booking covers the seat in this range (it also shows
 * as held/booked in the seat map), "taken" if any slot is held or booked by
 * anyone else, else "free".
 */
export function seatState(seatId: number, range: TimeRange, occ: Occupancy, hold: Hold | null, booking: Booking | null): SeatState {
  if (covers(seatId, range, hold) || covers(seatId, range, booking)) return "mine";
  const slots = occ.get(seatId);
  for (let t = range.start; t < range.end; t += SLOT_MS) {
    if (slots?.has(t)) return "taken";
  }
  return "free";
}

/** "Active" per the domain rules: CONFIRMED and not yet ended (past is decided by time, not status). */
export function isActiveBooking(b: Booking, nowMs: number): boolean {
  return b.status === "CONFIRMED" && Date.parse(b.slot_end) > nowMs;
}
