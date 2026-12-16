import type { ReactNode } from "react";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router";

import { AuthProvider, useAuth } from "./context/AuthContext";
import { ReservationProvider } from "./context/ReservationContext";
import { AuthPage } from "./pages/AuthPage";
import { MapPage } from "./pages/MapPage";

// Client routes must not start with an API prefix (see app/core/frontend.py).

function RequireAuth({ children }: { children: ReactNode }) {
  const { status } = useAuth();
  const location = useLocation();
  if (status === "loading") return <p className="p-8 text-center text-sm text-slate-500">Loading…</p>;
  if (status === "anonymous") return <Navigate to="/login" replace state={{ from: location.pathname + location.search }} />;
  return children;
}

function PerUserReservations({ children }: { children: ReactNode }) {
  const { user } = useAuth();
  // Remount per user: logging out (or in as someone else) never shows the
  // previous user's hold or booking.
  return <ReservationProvider key={user?.id ?? "anonymous"}>{children}</ReservationProvider>;
}

export default function App() {
  return (
    <BrowserRouter>
      <AuthProvider>
        <PerUserReservations>
          <Routes>
            <Route path="/login" element={<AuthPage mode="login" />} />
            <Route path="/signup" element={<AuthPage mode="signup" />} />
            <Route
              path="/"
              element={
                <RequireAuth>
                  <MapPage />
                </RequireAuth>
              }
            />
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </PerUserReservations>
      </AuthProvider>
    </BrowserRouter>
  );
}
