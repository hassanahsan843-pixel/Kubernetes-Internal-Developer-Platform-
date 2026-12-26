export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    message: string,
    readonly correlationId = "",
  ) {
    super(message);
  }
}

let csrfToken = "";
export const setCsrfToken = (token: string) => void (csrfToken = token);

type Options = { method?: string; body?: unknown; headers?: Record<string, string> };

export async function call<T>(path: string, options: Options = {}): Promise<{ data: T; etag: string }> {
  const { method = "GET", body, headers = {} } = options;
  let reply: Response;
  try {
    reply = await fetch(`/api/v1${path}`, {
      method,
      headers: {
        ...(method === "GET" ? {} : { "X-CSRF-Token": csrfToken }),
        ...(body === undefined ? {} : { "Content-Type": "application/json" }),
        ...headers,
      },
      body: body === undefined ? null : JSON.stringify(body),
      signal: AbortSignal.timeout(20_000),
    });
  } catch {
    throw new ApiError(0, "unreachable", "The platform could not be reached. Check your connection.");
  }
  let json = null;
  try {
    if (reply.status !== 204) json = await reply.json();
  } catch {
    // Something between the browser and the platform answered, or the answer was cut off. An
    // empty page would look as if there were nothing.
    if (reply.ok) throw new ApiError(reply.status, "unreadable", "The answer could not be read. Try again.");
  }
  if (!reply.ok) {
    const fields = (json?.errors ?? []) as { field: string; message: string }[];
    const details = fields.map((f) => `${f.field.replace(/^body\./, "")}: ${f.message}`).join("; ");
    const message = details || json?.detail || "The platform is not responding correctly.";
    throw new ApiError(reply.status, json?.code ?? "unknown", message, json?.correlation_id);
  }
  return { data: json as T, etag: reply.headers.get("etag") ?? "" };
}

export const get = async <T>(path: string) => (await call<T>(path)).data;

export type Page<T> = { items: T[]; next_cursor: string | null };
export type Permission =
  | "catalog.read" | "catalog.write" | "audit.read" | "access.manage" | "infrastructure.approve" | "jobs.manage" | "template.manage" | "reliability.manage";
export type Me = {
  id: string;
  email: string;
  name: string;
  roles: string[];
  team_ids: string[];
  csrf_token: string;
  permissions: Partial<Record<Permission, "team" | "any">>;
};
export type Application = {
  id: string;
  slug: string;
  name: string;
  description: string;
  owner_team_id: string;
  status: "registering" | "active" | "retired";
  version: number;
};
export type Upgrade = {
  to_version: string;
  status: "running" | "failed" | "opened";
  error: string | null;
  pull_request_url: string | null;
  conflicts: string[];
};
export type Service = { id: string; slug: string; runtime: string; tier: number; repository_url: string | null; creation_id: string | null;
  template: { name: string; version: string; newest_version: string; newest_version_id: string } | null;
  upgrade: Upgrade | null;
};
export type Team = { id: string; slug: string; name: string; cost_center: string | null };
export type Person = { id: string; name: string; email: string };
export type User = Person & { active: boolean; roles: string[] };

export const ROLES: Record<string, string> = {
  developer: "Developer",
  platform_engineer: "Platform engineer",
  devops_engineer: "DevOps engineer",
  sre: "Site reliability engineer",
  security_engineer: "Security engineer",
  administrator: "Administrator",
};
