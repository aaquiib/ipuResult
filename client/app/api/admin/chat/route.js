/* Dedicated proxy for /api/admin/chat, bypassing next.config.mjs's generic
   /api/:path* rewrite. The SQL Academic Assistant is a fixed workflow (not an
   open-ended agent loop): at most 2 LLM calls per attempt and at most 3 SQL
   attempts, plus DB round-trips for checking and running the query. In the
   worst case (retries, slow LLM responses) that can still take well over 30
   seconds — Next.js's built-in rewrite proxy
   has its own hard ~30s timeout and returns a plain-text "Internal Server
   Error" (not JSON) once it gives up, aborting an otherwise-successful
   backend request. This route forwards the request itself with an explicit,
   much longer timeout instead. Every other /api/* path is unaffected. */
import { NextResponse } from "next/server";

const API_URL = process.env.API_URL ?? "http://localhost:8000";

// Comfortably above the workflow's worst case: up to 3 SQL attempts, each
// with at most 2 LLM calls plus the DB checks and the query itself.
const TIMEOUT_MS = 180_000;

export async function POST(request) {
  const body = await request.text();
  const cookie = request.headers.get("cookie") ?? "";

  let upstream;
  try {
    upstream = await fetch(`${API_URL}/api/admin/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json", cookie },
      body,
      cache: "no-store",
      signal: AbortSignal.timeout(TIMEOUT_MS),
    });
  } catch (e) {
    const timedOut = e?.name === "TimeoutError" || e?.name === "AbortError";
    return NextResponse.json(
      { error: timedOut ? "The assistant took too long to respond — try a more specific question." : "Couldn't reach the backend server." },
      { status: 502 },
    );
  }

  const text = await upstream.text();
  return new NextResponse(text, {
    status: upstream.status,
    headers: { "Content-Type": upstream.headers.get("content-type") ?? "application/json" },
  });
}
