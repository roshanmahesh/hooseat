/**
 * The signed-in user's open hold and active booking, shared app-wide (the
 * floor map colours them, the nav shows a hold countdown, My booking lists them).
 *
 * Idempotency: the key for confirming a hold is created once per hold and
 * kept in sessionStorage until the confirm succeeds. If the confirm request
 * times out or the tab reloads mid-request, the retry sends the same key, so
 * the server returns the booking it already made instead of failing with
 * "hold already confirmed" or, worse, booking twice.
 */

import { createContext, use, useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";

import { ApiError, request, serverNow } from "../lib/api";
import { isActiveBooking } from "../lib/seats";
import type { Booking, Hold } from "../lib/types";
import { useAuth } from "./AuthContext";

const idemKey = (holdId: string) => `hooseat.idem.${holdId}`;

/**
 * Random v4 UUID. Not crypto.randomUUID(): browsers only expose that on
 * secure origins (HTTPS or localhost), and the ALB serves plain HTTP until
 * there's a domain + certificate. getRandomValues works everywhere.
 */
function uuid4(): string {
  const b = crypto.getRandomValues(new Uint8Array(16));
  b[6] = (b[6]! & 0x0f) | 0x40; // version 4
  b[8] = (b[8]! & 0x3f) | 0x80; // RFC 4122 variant
  const hex = Array.from(b, (x) => x.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

function idempotencyKeyFor(holdId: string): string {
  const existing = sessionStorage.getItem(idemKey(holdId));
  if (existing) return existing;
  const key = uuid4();
  sessionStorage.setItem(idemKey(holdId), key);
  return key;
}

async function fetchReservations(): Promise<{ current: Hold | null; list: Booking[] }> {
  const [current, list] = await Promise.all([
    request<Hold>("/holds/current").catch((e: unknown) => {
      if (e instanceof ApiError && e.status === 404) return null;
      throw e;
    }),
    request<Booking[]>("/bookings"),
  ]);
  return { current, list };
}

interface ReservationValue {
  hold: Hold | null;
  /** The upcoming or in-progress CONFIRMED booking, if any. */
  booking: Booking | null;
  bookings: Booking[];
  loaded: boolean;
  /** The last hold that ran out before it was confirmed (for the "expired" notice). */
  expiredHold: Hold | null;
  dismissExpired(): void;
  placeHold(seatId: number, start: number, end: number): Promise<Hold>;
  confirmHold(): Promise<Booking>;
  releaseHold(): Promise<void>;
  cancelBooking(id: number): Promise<Booking>;
  reload(): Promise<void>;
}

const ReservationContext = createContext<ReservationValue | null>(null);

export function ReservationProvider({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const [hold, setHold] = useState<Hold | null>(null);
  const [bookings, setBookings] = useState<Booking[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [expiredHold, setExpiredHold] = useState<Hold | null>(null);
  const [now, setNow] = useState(() => serverNow());
  const holdRef = useRef<Hold | null>(null);
  useEffect(() => {
    holdRef.current = hold;
  }, [hold]);

  const apply = useCallback(({ current, list }: { current: Hold | null; list: Booking[] }) => {
    setHold(current);
    setBookings(list);
    setLoaded(true);
  }, []);

  const reload = useCallback(async () => apply(await fetchReservations()), [apply]);

  // The provider is keyed by user (see App.tsx), so a different user or a
  // logout starts from empty state; here we only need the first load.
  useEffect(() => {
    if (status !== "authenticated") return;
    let cancelled = false;
    fetchReservations()
      .then((data) => !cancelled && apply(data))
      .catch(() => !cancelled && setLoaded(true));
    return () => {
      cancelled = true;
    };
  }, [status, apply]);

  // Expire the hold locally at its server-side expiry. The server's sweeper
  // frees the seat at the same moment and announces it over the WebSocket.
  useEffect(() => {
    if (!hold) return;
    const ms = Date.parse(hold.expires_at) - serverNow();
    const timer = window.setTimeout(() => {
      if (holdRef.current?.hold_id === hold.hold_id) {
        setHold(null);
        setExpiredHold(hold);
        sessionStorage.removeItem(idemKey(hold.hold_id));
      }
    }, Math.max(0, ms));
    return () => window.clearTimeout(timer);
  }, [hold]);

  // A booking stops being "active" when it ends; re-evaluate each minute.
  useEffect(() => {
    const timer = window.setInterval(() => setNow(serverNow()), 60_000);
    return () => window.clearInterval(timer);
  }, []);

  const placeHold = useCallback(async (seatId: number, start: number, end: number) => {
    const created = await request<Hold>("/holds", {
      method: "POST",
      body: { seat_id: seatId, slot_start: new Date(start).toISOString(), slot_end: new Date(end).toISOString() },
    });
    setExpiredHold(null);
    holdRef.current = created;
    setHold(created);
    return created;
  }, []);

  const confirmHold = useCallback(async () => {
    const current = holdRef.current;
    if (!current) throw new ApiError(404, "hold_not_found", "No hold to confirm.");
    try {
      const booking = await request<Booking>("/bookings", {
        method: "POST",
        body: { hold_token: current.hold_token },
        headers: { "Idempotency-Key": idempotencyKeyFor(current.hold_id) },
      });
      sessionStorage.removeItem(idemKey(current.hold_id));
      setHold(null);
      setBookings((list) => [booking, ...list.filter((b) => b.id !== booking.id)]);
      return booking;
    } catch (e) {
      if (e instanceof ApiError && (e.code === "hold_expired" || e.code === "hold_not_found")) {
        sessionStorage.removeItem(idemKey(current.hold_id));
        setHold(null);
        if (e.code === "hold_expired") setExpiredHold(current);
      }
      throw e;
    }
  }, []);

  const releaseHold = useCallback(async () => {
    const current = holdRef.current;
    if (!current) return;
    try {
      await request(`/holds/${current.hold_id}`, { method: "DELETE" });
    } catch (e) {
      // Already expired or gone: the outcome the user wanted anyway.
      if (!(e instanceof ApiError && e.status === 404)) throw e;
    }
    sessionStorage.removeItem(idemKey(current.hold_id));
    setHold(null);
  }, []);

  const cancelBooking = useCallback(async (id: number) => {
    const updated = await request<Booking>(`/bookings/${id}/cancel`, { method: "POST" });
    setBookings((list) => list.map((b) => (b.id === id ? updated : b)));
    return updated;
  }, []);

  const booking = useMemo(() => bookings.find((b) => isActiveBooking(b, now)) ?? null, [bookings, now]);

  const value = useMemo<ReservationValue>(
    () => ({
      hold,
      booking,
      bookings,
      loaded,
      expiredHold,
      dismissExpired: () => setExpiredHold(null),
      placeHold,
      confirmHold,
      releaseHold,
      cancelBooking,
      reload,
    }),
    [hold, booking, bookings, loaded, expiredHold, placeHold, confirmHold, releaseHold, cancelBooking, reload],
  );
  return <ReservationContext value={value}>{children}</ReservationContext>;
}

// eslint-disable-next-line react-refresh/only-export-components
export function useReservations(): ReservationValue {
  const ctx = use(ReservationContext);
  if (!ctx) throw new Error("useReservations outside ReservationProvider");
  return ctx;
}
