/**
 * Where the API lives.
 *
 * In the browser the answer is always relative `/api`: requests go through the
 * Next rewrite, which keeps them same-origin (no CORS preflight, nothing for
 * CSP `connect-src` to object to) even when the backend runs on another port.
 * On the server there is no origin to be relative to, so the absolute
 * `NEXT_PUBLIC_API_URL` is used when it is configured.
 *
 * This lives on its own so `lib/auth-session.ts` can build the refresh URL
 * without importing the client (which imports the session for the 401 path).
 */
export const API_BASE =
  typeof window !== "undefined"
    ? "/api"
    : process.env.NEXT_PUBLIC_API_URL || "/api";
