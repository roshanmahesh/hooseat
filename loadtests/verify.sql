-- Post-run integrity checks. Every count labelled "must be 0" must be 0.

\echo '1. Slots claimed by more than one CONFIRMED booking (must be 0)'
SELECT count(*) AS double_booked_slots FROM (
  SELECT rs.seat_id, rs.slot_start
  FROM reservation_slots rs
  JOIN reservations r ON r.id = rs.reservation_id
  WHERE r.status = 'CONFIRMED'
  GROUP BY rs.seat_id, rs.slot_start
  HAVING count(*) > 1
) d;

\echo '2. Overlapping CONFIRMED reservations on the same seat, by time range (must be 0)'
-- Independent of reservation_slots: compares the reservations' own ranges,
-- so it would catch a bug that skipped writing slot rows.
SELECT count(*) AS overlapping_reservation_pairs
FROM reservations a
JOIN reservations b
  ON a.seat_id = b.seat_id AND a.id < b.id
 AND a.status = 'CONFIRMED' AND b.status = 'CONFIRMED'
 AND tstzrange(a.slot_start, a.slot_end) && tstzrange(b.slot_start, b.slot_end);

\echo '3. Users with more than one active CONFIRMED booking (must be 0)'
SELECT count(*) AS users_with_multiple_active FROM (
  SELECT user_id FROM reservations
  WHERE status = 'CONFIRMED' AND slot_end > now()
  GROUP BY user_id HAVING count(*) > 1
) m;

\echo '4. CONFIRMED reservations missing slot rows (must be 0)'
SELECT count(*) AS confirmed_without_slots
FROM reservations r
WHERE r.status = 'CONFIRMED'
  AND (SELECT count(*) FROM reservation_slots rs WHERE rs.reservation_id = r.id)
      <> extract(epoch FROM r.slot_end - r.slot_start) / 1800;

\echo '5. Load-test floor: bookings and distinct seats booked'
SELECT count(*) AS confirmed_bookings, count(DISTINCT r.seat_id) AS distinct_seats_booked,
       count(DISTINCT r.user_id) AS distinct_winners
FROM reservations r
JOIN seats s ON s.id = r.seat_id
JOIN floors f ON f.id = s.floor_id
JOIN libraries l ON l.id = f.library_id
WHERE l.name = 'Load Test Library' AND r.status = 'CONFIRMED';

\echo '6. Reservation rows by status (load-test floor)'
SELECT r.status, count(*)
FROM reservations r
JOIN seats s ON s.id = r.seat_id
JOIN floors f ON f.id = s.floor_id
JOIN libraries l ON l.id = f.library_id
WHERE l.name = 'Load Test Library'
GROUP BY r.status ORDER BY r.status;
