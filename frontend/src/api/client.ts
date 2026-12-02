// A small typed fetch wrapper for /api. It will be replaced by a client generated
// from the backend's OpenAPI schema (/api/openapi.json) as endpoints move across.

export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
    readonly body: unknown,
  ) {
    super(message);
  }
}

/**
 * Calls the API and returns the parsed JSON. Errors carry the server's message:
 * {"error": "..."} from the Next.js routes, {"detail": ...} from FastAPI.
 * `acceptStatuses` lists non-2xx statuses whose body is a normal answer (e.g. 503 from /health).
 */
export async function api<T>(path: string, init: RequestInit & { acceptStatuses?: number[] } = {}): Promise<T> {
  const { acceptStatuses = [], ...rest } = init;
  const res = await fetch(`/api${path}`, {
    ...rest,
    headers: { ...(rest.body ? { "content-type": "application/json" } : {}), ...rest.headers },
  });
  const body: unknown = await res.json().catch(() => null);
  if (res.ok || acceptStatuses.includes(res.status)) return body as T;
  const b = body as { error?: string; detail?: unknown } | null;
  const message =
    b?.error ?? (typeof b?.detail === "string" ? b.detail : null) ?? `The request failed (HTTP ${res.status}).`;
  throw new ApiError(message, res.status, body);
}

export type Health = { ok: boolean; db: boolean; build: string };

export type GraphSmoke = { reply: string; steps: string[]; trace_id: string | null; trace_url: string | null };
