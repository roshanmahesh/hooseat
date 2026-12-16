/**
 * Slot math and formatting. Every time is shown in campus time
 * (America/New_York), whatever the device's own time zone, because that's
 * when the student will actually be at the library. Internally times are
 * epoch milliseconds; the API speaks ISO 8601 with an offset.
 */

export const CAMPUS_TZ = "America/New_York";
export const SLOT_MS = 30 * 60 * 1000;
export const MAX_SLOTS = 8; // 4 hours
export const HORIZON_DAYS = 14; // booking_horizon_days in app/core/config.py

/** Round down to a slot boundary. Same as floor_to_slot() on the server. */
export function floorToSlot(ms: number): number {
  return ms - (((ms % SLOT_MS) + SLOT_MS) % SLOT_MS);
}

export function ceilToSlot(ms: number): number {
  const floored = floorToSlot(ms);
  return floored === ms ? ms : floored + SLOT_MS;
}

const dateKeyFormat = new Intl.DateTimeFormat("en-CA", {
  timeZone: CAMPUS_TZ,
  year: "numeric",
  month: "2-digit",
  day: "2-digit",
});

/** Campus calendar date (YYYY-MM-DD) for an instant. */
export function campusDate(ms: number): string {
  return dateKeyFormat.format(ms);
}

/** Pure calendar arithmetic on YYYY-MM-DD (no time zone involved). */
export function addDays(date: string, days: number): string {
  const [y, m, d] = date.split("-").map(Number) as [number, number, number];
  return new Date(Date.UTC(y, m - 1, d + days)).toISOString().slice(0, 10);
}

/** Dates a booking can start on: campus today through the booking horizon. */
export function bookableDates(nowMs: number): string[] {
  const today = campusDate(nowMs);
  const last = campusDate(nowMs + HORIZON_DAYS * 86_400_000);
  const out: string[] = [];
  for (let d = today; d <= last; d = addDays(d, 1)) out.push(d);
  return out;
}

/** Slot start times between the seat map's day bounds (48 slots; 46/50 on DST days). */
export function daySlots(dayStart: string, dayEnd: string): number[] {
  const out: number[] = [];
  for (let t = Date.parse(dayStart), end = Date.parse(dayEnd); t < end; t += SLOT_MS) out.push(t);
  return out;
}

/** Mirrors the server's validate_range: the slot in progress is still bookable. */
export function isSlotBookable(startMs: number, nowMs: number): boolean {
  return startMs >= floorToSlot(nowMs) && startMs <= nowMs + HORIZON_DAYS * 86_400_000;
}

export function overlaps(aStart: number, aEnd: number, bStart: number, bEnd: number): boolean {
  return aStart < bEnd && bStart < aEnd;
}

// --- Formatting ----------------------------------------------------------------

const timeFormat = new Intl.DateTimeFormat("en-US", {
  timeZone: CAMPUS_TZ,
  hour: "numeric",
  minute: "2-digit",
});
const hourFormat = new Intl.DateTimeFormat("en-US", { timeZone: CAMPUS_TZ, hour: "numeric" });

/** "2:30 PM" */
export function formatTime(ms: number): string {
  return timeFormat.format(ms);
}

/** "2 PM" for the timeline's hour ticks. */
export function formatHour(ms: number): string {
  return hourFormat.format(ms);
}

/** "2:00 – 3:30 PM", or "11:30 AM – 1:00 PM" across noon. */
export function formatRange(startMs: number, endMs: number): string {
  const start = formatTime(startMs);
  const end = formatTime(endMs);
  const startSuffix = start.slice(-2);
  return startSuffix === end.slice(-2) ? `${start.slice(0, -3)} – ${end}` : `${start} – ${end}`;
}

function utcNoon(date: string): Date {
  const [y, m, d] = date.split("-").map(Number) as [number, number, number];
  return new Date(Date.UTC(y, m - 1, d, 12));
}

/** "Wed, Dec 16" */
export function formatDate(date: string): string {
  return utcNoon(date).toLocaleDateString("en-US", {
    timeZone: "UTC",
    weekday: "short",
    month: "short",
    day: "numeric",
  });
}

/** Chip label: "Today", "Tomorrow", else "Fri". */
export function relativeDayLabel(date: string, nowMs: number): string {
  const today = campusDate(nowMs);
  if (date === today) return "Today";
  if (date === addDays(today, 1)) return "Tomorrow";
  return utcNoon(date).toLocaleDateString("en-US", { timeZone: "UTC", weekday: "short" });
}

/** "1h 30m", "30m", "4h" */
export function formatDuration(ms: number): string {
  const minutes = Math.round(ms / 60_000);
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h && m) return `${h}h ${m}m`;
  return h ? `${h}h` : `${m}m`;
}

/** "4:05" for the hold countdown; never negative. */
export function formatCountdown(ms: number): string {
  const total = Math.max(0, Math.ceil(ms / 1000));
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

const hour24Format = new Intl.DateTimeFormat("en-US", { timeZone: CAMPUS_TZ, hour: "numeric", hourCycle: "h23" });

/** Campus-local hour (0-23) of an instant. */
export function campusHour(ms: number): number {
  return Number(hour24Format.format(ms)) % 24;
}
