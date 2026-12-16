# API

The running app also serves interactive docs at `/docs` (Swagger) and `/redoc`.

## Endpoints

| Area | Endpoints |
|---|---|
| Auth | `POST /auth/register` (@virginia.edu only), `POST /auth/login`, `POST /auth/refresh`, `POST /auth/logout`, `GET /auth/me` |
| Browse | `GET /libraries`, `GET /libraries/{id}`, `GET /floors/{id}`, `GET /floors/{id}/seatmap?day=` |
| Holds | `POST /holds`, `GET /holds/current`, `DELETE /holds/{id}` |
| Bookings | `POST /bookings` (needs an `Idempotency-Key` header), `GET /bookings`, `GET /bookings/{id}`, `POST /bookings/{id}/cancel` |
| Live | `WS /ws/floors/{id}?token=` |
| Admin | `POST`/`PATCH`/`DELETE` under `/admin/libraries`, `/admin/floors` and `/admin/seats`, plus `GET /admin/metrics` |
| Ops | `GET /health` (checks Postgres and Redis), `GET /health/live` (process only; the ALB uses this one) |

Every booking endpoint needs a JWT access token in `Authorization: Bearer ...`.
Access tokens last 30 minutes and refresh tokens 7 days.

Errors are JSON like `{"detail": "...", "code": "seat_unavailable"}`. The `code` field
doesn't change between releases, so clients can branch on it. A 429 response includes
`Retry-After`.

## Booking rules

- Slots are 30 minutes and start on :00 or :30.
- A booking covers 30 minutes to 4 hours on one seat.
- Bookings open 14 days ahead.
- Each user can have one active booking (confirmed and not yet ended) at a time.
- A hold lasts 5 minutes. Only the user who placed it can confirm or release it.

## A full booking with curl

Start the app locally first (see the README), then:

```bash
API=http://localhost:8000
curl -s -X POST $API/auth/register -H 'content-type: application/json' \
  -d '{"email":"wahoo@virginia.edu","password":"correct horse battery"}'
TOKEN=$(curl -s -X POST $API/auth/login -H 'content-type: application/json' \
  -d '{"email":"wahoo@virginia.edu","password":"correct horse battery"}' \
  | python3 -c 'import sys,json;print(json.load(sys.stdin)["access_token"])')
AUTH="Authorization: Bearer $TOKEN"

DAY=$(python3 -c 'import datetime; print(datetime.date.today() + datetime.timedelta(days=1))')
curl -s $API/libraries -H "$AUTH"                              # find a floor
curl -s "$API/floors/1/seatmap?day=$DAY" -H "$AUTH"            # which seats are busy when

# Hold seat 1 from 15:00 to 17:00 UTC tomorrow.
HOLD=$(curl -s -X POST $API/holds -H "$AUTH" -H 'content-type: application/json' \
  -d "{\"seat_id\":1,\"slot_start\":\"${DAY}T15:00:00Z\",\"slot_end\":\"${DAY}T17:00:00Z\"}")
HOLD_TOKEN=$(echo "$HOLD" | python3 -c 'import sys,json;print(json.load(sys.stdin)["hold_token"])')

# Confirm it. Sending the same Idempotency-Key again returns the same booking.
curl -s -X POST $API/bookings -H "$AUTH" -H "Idempotency-Key: $(uuidgen)" \
  -H 'content-type: application/json' -d "{\"hold_token\":\"$HOLD_TOKEN\"}"
```

## Live updates

Connect a WebSocket to `ws://localhost:8000/ws/floors/1?token=$TOKEN`. The server sends a
message whenever a seat on that floor changes: `held`, `booked`, or `free` again after a
release, cancel or expired hold. Updates reach you no matter which API instance made the
change, because the instances share them through Redis pub/sub.
