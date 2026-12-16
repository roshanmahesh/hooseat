import { useState, type FormEvent } from "react";
import { Link, Navigate, useLocation, useNavigate } from "react-router";

import { Wordmark } from "../components/Wordmark";
import { useAuth } from "../context/AuthContext";
import { friendlyError } from "../lib/errors";
import { isVirginiaEmail } from "../lib/links";

export function AuthPage({ mode }: { mode: "login" | "signup" }) {
  const { status, login, register, sessionExpired } = useAuth();
  const navigate = useNavigate();
  const location = useLocation();
  const from = (location.state as { from?: string } | null)?.from ?? "/";

  const [fullName, setFullName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  if (status === "authenticated") return <Navigate to={from} replace />;
  const signup = mode === "signup";

  const onSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (signup && !isVirginiaEmail(email)) return setError("Use your @virginia.edu email address.");
    if (signup && password.length < 8) return setError("Password must be at least 8 characters.");
    setSubmitting(true);
    setError(null);
    try {
      if (signup) await register(fullName, email.trim(), password);
      else await login(email.trim(), password);
      navigate(from, { replace: true });
    } catch (err) {
      setError(friendlyError(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="flex min-h-dvh items-center justify-center bg-navy-800 px-4">
      <div className="w-full max-w-sm rounded-2xl bg-white p-8 shadow-xl">
        <Wordmark />
        <h1 className="mt-6 text-xl font-bold text-navy-900">{signup ? "Create your account" : "Log in"}</h1>
        {sessionExpired && !error && <p className="mt-2 text-sm text-slate-600">Your session ended. Log in again.</p>}

        <form className="mt-5 space-y-4" onSubmit={onSubmit} noValidate>
          {signup && (
            <div>
              <label htmlFor="name" className="label">
                Full name <span className="font-normal text-slate-400">(optional)</span>
              </label>
              <input id="name" className="input" autoComplete="name" value={fullName} onChange={(e) => setFullName(e.target.value)} />
            </div>
          )}
          <div>
            <label htmlFor="email" className="label">
              UVA email
            </label>
            <input
              id="email"
              type="email"
              className="input"
              autoComplete="email"
              placeholder="abc2de@virginia.edu"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="password" className="label">
              Password
            </label>
            <input
              id="password"
              type="password"
              className="input"
              autoComplete={signup ? "new-password" : "current-password"}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>
          {error && (
            <p className="rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">
              {error}
            </p>
          )}
          <button type="submit" className="btn-primary w-full" disabled={submitting}>
            {submitting ? "Please wait…" : signup ? "Create account" : "Log in"}
          </button>
        </form>

        <p className="mt-5 text-center text-sm text-slate-600">
          {signup ? "Already have an account? " : "New here? "}
          <Link to={signup ? "/login" : "/signup"} className="font-semibold text-orange-600">
            {signup ? "Log in" : "Sign up"}
          </Link>
        </p>
      </div>
    </div>
  );
}
