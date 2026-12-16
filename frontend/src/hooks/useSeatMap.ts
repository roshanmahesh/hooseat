/**
 * Seat map for one floor-day, kept live over the floor's WebSocket.
 *
 * Snapshot + deltas: the REST seat map is the source of truth, WebSocket
 * messages are deltas applied on top. Two races to handle:
 *  - A delta that arrives while a snapshot request is in flight may or may
 *    not be reflected in that snapshot. Deltas are idempotent "set these
 *    slots to X" operations, so we buffer them and replay them, in order,
 *    on top of the snapshot when it lands: the result is right either way.
 *  - Messages sent while the socket was down are lost (Redis pub/sub is
 *    fire-and-forget). So every (re)connect triggers a fresh snapshot.
 * A slow periodic refetch and a refetch when the tab becomes visible again
 * cover anything else (e.g. a laptop that slept through a reconnect).
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { getAccessToken, refreshAccessToken, request } from "../lib/api";
import { applySeatUpdate, occupancyFromSeatMap, type Occupancy } from "../lib/seats";
import type { FloorMessage, SeatMap, SeatUpdate } from "../lib/types";

export type LiveStatus = "connecting" | "live" | "reconnecting";

const RESYNC_MS = 60_000;
const MAX_BACKOFF_MS = 15_000;

interface SeatMapState {
  seatMap: SeatMap | null;
  occupancy: Occupancy;
  error: unknown;
  live: LiveStatus;
  refetch(): void;
}

function socketUrl(floorId: number, token: string): string {
  const proto = window.location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${window.location.host}/ws/floors/${floorId}?token=${encodeURIComponent(token)}`;
}

interface Snapshot {
  key: string;
  seatMap: SeatMap | null;
  occupancy: Occupancy;
  error: unknown;
}

const EMPTY: Occupancy = new Map();

export function useSeatMap(floorId: number, date: string): SeatMapState {
  // State is tagged with the floor/day it belongs to: after switching, the
  // old floor's data is simply not ours any more, with no reset step in
  // which stale seats could show up coloured wrong.
  const key = `${floorId}:${date}`;
  const [snap, setSnap] = useState<Snapshot>({ key: "", seatMap: null, occupancy: EMPTY, error: null });
  const [liveState, setLiveState] = useState<{ floorId: number; status: LiveStatus }>({ floorId, status: "connecting" });

  const pending = useRef<SeatUpdate[] | null>(null); // non-null while a snapshot is in flight
  const requestSeq = useRef(0);
  const [fetchTick, setFetchTick] = useState(0);
  const refetch = useCallback(() => setFetchTick((n) => n + 1), []);

  // Snapshot.
  useEffect(() => {
    const seq = ++requestSeq.current;
    const controller = new AbortController();
    const snapKey = `${floorId}:${date}`;
    pending.current = [];
    request<SeatMap>(`/floors/${floorId}/seatmap?day=${date}`, { signal: controller.signal })
      .then((map) => {
        if (seq !== requestSeq.current) return;
        let occ = occupancyFromSeatMap(map);
        for (const update of pending.current ?? []) occ = applySeatUpdate(occ, update);
        pending.current = null;
        setSnap({ key: snapKey, seatMap: map, occupancy: occ, error: null });
      })
      .catch((e: unknown) => {
        if (seq !== requestSeq.current || (e instanceof DOMException && e.name === "AbortError")) return;
        pending.current = null;
        // Keep showing the last good map for this floor/day if a resync fails.
        setSnap((prev) => (prev.key === snapKey ? { ...prev, error: e } : { key: snapKey, seatMap: null, occupancy: EMPTY, error: e }));
      });
    return () => controller.abort();
  }, [floorId, date, fetchTick]);

  // Live updates.
  useEffect(() => {
    let socket: WebSocket | null = null;
    let closed = false;
    let attempt = 0;
    let retryTimer: number | undefined;
    let everConnected = false;
    const setLive = (status: LiveStatus) => setLiveState({ floorId, status });

    const connect = async (forceRefresh = false) => {
      const token = forceRefresh ? await refreshAccessToken().catch(() => null) : await getAccessToken().catch(() => null);
      if (closed) return;
      if (!token) {
        scheduleRetry();
        return;
      }
      socket = new WebSocket(socketUrl(floorId, token));
      socket.onmessage = (event) => {
        let msg: FloorMessage;
        try {
          msg = JSON.parse(String(event.data)) as FloorMessage;
        } catch {
          return;
        }
        if (msg.type === "subscribed") {
          attempt = 0;
          setLive("live");
          // Anything published while we were disconnected is gone: resync.
          if (everConnected) refetch();
          everConnected = true;
        } else if (msg.type === "seat_update") {
          if (pending.current) pending.current.push(msg);
          setSnap((prev) => ({ ...prev, occupancy: applySeatUpdate(prev.occupancy, msg) }));
        } else if (msg.type === "floor_updated") {
          refetch();
        }
      };
      socket.onclose = (event) => {
        socket = null;
        if (closed) return;
        setLive("reconnecting");
        if (event.code === 4404) return; // floor deleted: nothing to reconnect to
        scheduleRetry(event.code === 4401);
      };
    };

    const scheduleRetry = (refreshToken = false) => {
      // Exponential backoff with jitter, so a deploy that drops every socket
      // doesn't get all clients reconnecting in the same instant.
      const delay = Math.min(MAX_BACKOFF_MS, 1000 * 2 ** attempt) * (0.75 + Math.random() * 0.5);
      attempt += 1;
      retryTimer = window.setTimeout(() => void connect(refreshToken), delay);
    };

    void connect();
    return () => {
      closed = true;
      window.clearTimeout(retryTimer);
      socket?.close(1000);
    };
  }, [floorId, refetch]);

  // Safety-net resyncs.
  useEffect(() => {
    const timer = window.setInterval(refetch, RESYNC_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") refetch();
    };
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [refetch]);

  const current = snap.key === key;
  return {
    seatMap: current ? snap.seatMap : null,
    occupancy: current ? snap.occupancy : EMPTY,
    error: current ? snap.error : null,
    live: liveState.floorId === floorId ? liveState.status : "connecting",
    refetch,
  };
}
