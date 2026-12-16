import { ApiError } from "./api";

/**
 * Turn an API error into a sentence for students. Keyed on the stable `code`
 * the backend returns (app/core/errors.py), not on message text.
 */
export function friendlyError(err: unknown): string {
  if (!(err instanceof ApiError)) return "Something went wrong. Please try again.";
  switch (err.code) {
    case "seat_unavailable":
      return "Someone just grabbed that seat for this time. Pick another seat or time.";
    case "user_has_hold":
      return "You're already holding a seat. Confirm or release it first.";
    case "active_booking_exists":
      return "You already have an upcoming booking. Cancel it if you want a different seat.";
    case "hold_expired":
      return "Your 5-minute hold ran out, so the seat was released. You can try again.";
    case "hold_not_found":
      return "That hold is no longer active.";
    case "rate_limited":
      return `You're going a bit fast. Try again in ${err.retryAfter ?? 60}s.`;
    case "holds_unavailable":
      return "Holds are briefly unavailable. Try again in a moment.";
    case "in_past":
      return "That time has already passed. Pick a later slot.";
    case "too_far_ahead":
      return "Bookings open 14 days ahead. Pick an earlier date.";
    case "too_long":
      return "Bookings can be at most 4 hours.";
    case "invalid_credentials":
      return "That email and password don't match. Try again.";
    case "email_taken":
      return "An account with this email already exists. Try logging in.";
    case "email_domain_not_allowed":
      return "HooSeat is for UVA students. Use your @virginia.edu email.";
    case "not_cancellable":
      return "This booking has already ended, so it can't be cancelled.";
    case "booking_not_found":
      return "We couldn't find that booking.";
    case "not_authenticated":
    case "invalid_refresh_token":
      return "Your session ended. Please log in again.";
    default:
      return err.message;
  }
}
