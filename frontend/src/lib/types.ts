// Shapes of the HooSeat API (app/schemas and app/services/seatmap.py).

export type Role = "student" | "admin";

export interface User {
  id: number;
  email: string;
  full_name: string | null;
  role: Role;
}

export interface TokenPair {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
}

export interface Floor {
  id: number;
  library_id: number;
  name: string;
  level: number;
}

export interface Library {
  id: number;
  name: string;
  address: string | null;
  floors: Floor[];
}

export type BusyStatus = "held" | "booked";

export interface BusyRange {
  start: string;
  end: string;
  status: BusyStatus;
}

export interface SeatInfo {
  id: number;
  label: string;
  x: number;
  y: number;
  has_outlet: boolean;
  is_window: boolean;
  is_quiet_zone: boolean;
  busy: BusyRange[];
}

export interface SeatMap {
  floor_id: number;
  library_id: number;
  name: string;
  date: string;
  day_start: string;
  day_end: string;
  generated_at: string;
  degraded: boolean;
  seats: SeatInfo[];
}

export interface Hold {
  hold_id: string;
  hold_token: string;
  seat_id: number;
  floor_id: number;
  slot_start: string;
  slot_end: string;
  expires_at: string;
}

export type BookingStatus = "CONFIRMED" | "CANCELLED" | "EXPIRED";

export interface BookingLocation {
  id: number;
  label: string;
  floor_id: number;
  floor_name: string;
  library_id: number;
  library_name: string;
}

export interface Booking {
  id: number;
  seat_id: number;
  slot_start: string;
  slot_end: string;
  status: BookingStatus;
  created_at: string;
  cancelled_at: string | null;
  location: BookingLocation | null;
}

export interface SeatUpdate {
  type: "seat_update";
  floor_id: number;
  seat_id: number;
  slot_start: string;
  slot_end: string;
  status: "held" | "booked" | "free";
}

export type FloorMessage =
  | { type: "subscribed"; floor_id: number }
  | SeatUpdate
  | { type: "floor_updated"; floor_id: number };
