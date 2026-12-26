import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { line, round } from "../components/Chart";
import { money } from "../features/Costs";
import { lasted } from "../features/Incidents";
import { arrange } from "../features/Monitoring";
import type { Quality } from "../features/Adoption";
import { old } from "../features/Security";
import { left, share } from "../features/Objectives";
import { App } from "./App";

const TEAM = { id: "t1", slug: "pay", name: "Payments", cost_center: null };
const APP = { id: "a1", slug: "shop", name: "Shop", description: "", owner_team_id: "t1", status: "active", version: 1, services: [] };
const DEVELOPER = {
  id: "u1", email: "dev@idp.test", name: "Dev", roles: ["developer"], team_ids: ["t1"], csrf_token: "csrf",
  permissions: { "catalog.read": "team", "catalog.write": "team" },
};

type Reply = { status?: number; body?: unknown; etag?: string } | "offline" | "damaged";
let replies: Record<string, Reply>;
let sent: { method: string; path: string; headers: Headers; body: unknown }[];
let client: QueryClient;

beforeEach(() => {
  sent = [];
  replies = {
    "GET /me": { body: DEVELOPER },
    "GET /teams": { body: { items: [TEAM], next_cursor: null } },
    "GET /applications": { body: { items: [APP], next_cursor: null } },
    "GET /applications/a1": { body: APP, etag: '"1"' },
    "GET /environments": { body: [] },
    "GET /dashboard": { body: { applications: { active: 2 } } },
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const path = new URL(url, "http://x").pathname.replace("/api/v1", "");
    sent.push({ method: init.method!, path, headers: new Headers(init.headers), body: init.body && JSON.parse(init.body as string) });
    const reply = replies[`${init.method} ${path}`];
    if (!reply) throw new Error(`unexpected ${init.method} ${path}`);
    if (reply === "offline") throw new TypeError("offline");
    if (reply === "damaged") return new Response("<html>Please sign in to the hotel network", { headers: { "content-type": "application/json" } });
    return Response.json(reply.body ?? null, { status: reply.status ?? 200, headers: { etag: reply.etag ?? "" } });
  });
});
afterEach(cleanup);

function open(path: string) {
  client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}><App /></MemoryRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}
const problem = (status: number, code: string, detail: string) => ({ status, body: { code, detail, correlation_id: "ref-1" } });

test("a visitor without a session is sent to the sign-in page", async () => {
  replies["GET /me"] = problem(401, "not_signed_in", "Sign in");
  open("/applications");
  expect((await screen.findByRole("link", { name: "Sign in" })).getAttribute("href")).toBe("/api/v1/auth/login");
});

test("an unknown error code in the address is never shown as text", async () => {
  replies["GET /me"] = problem(401, "not_signed_in", "Sign in");
  open("/login?error=Call+this+number");
  expect((await screen.findByRole("alert")).textContent).toContain("Sign-in failed");
});

test("the overview says unknown, not healthy, for what is not measured", async () => {
  open("/");
  await screen.findByText("2 registered applications");
  await waitFor(() => expect(screen.getAllByText("Unknown")).toHaveLength(6));
});

test("a failed refresh marks the data as out of date instead of hiding it", async () => {
  open("/applications");
  await screen.findByText("Shop");
  replies["GET /applications"] = "offline";
  await client.refetchQueries({ queryKey: ["applications"] });
  await screen.findByText(/may be out of date/);
  expect(screen.getByText("Shop")).toBeTruthy();
});

test("a failed first load shows the reason and a reference, never an empty list", async () => {
  replies["GET /applications"] = problem(503, "database_unavailable", "The platform database is unavailable.");
  open("/applications");
  expect((await screen.findByRole("alert")).textContent).toMatch(/database is unavailable.*ref-1/);
  expect(screen.queryByText(/No applications yet/)).toBeNull();
});

test("an answer that is no answer is never shown as an empty list", async () => {
  replies["GET /applications"] = "damaged";
  open("/applications");
  expect(await screen.findByText(/could not be read/)).toBeTruthy();
});

test("an administrator can sign a person out everywhere and disable them", async () => {
  replies["GET /me"] = { body: { ...DEVELOPER, permissions: { ...DEVELOPER.permissions, "access.manage": "any" } } };
  replies["GET /users"] = { body: { items: [{ id: "u2", name: "Ann", email: "ann@idp.test", active: true, roles: ["developer"] }], next_cursor: null } };
  replies["DELETE /users/u2/sessions"] = { body: {} };
  replies["PUT /users/u2/active"] = { body: {} };
  const user = open("/settings");
  await user.click(await screen.findByRole("button", { name: "Sign out Ann everywhere" }));
  await waitFor(() => expect(sent.some((r) => r.method === "DELETE")).toBe(true));
  await user.click(screen.getByRole("button", { name: "Disable Ann" }));
  await waitFor(() => expect(sent.find((r) => r.method === "PUT")?.body).toEqual({ active: false }));
});

test("resending after a lost connection reuses the key; corrected input gets a new one", async () => {
  const user = open("/applications/new");
  await user.type(await screen.findByLabelText("Name"), "Shop");
  await user.type(screen.getByLabelText("Identifier"), "shop");
  const button = screen.getByRole("button", { name: "Register application" });
  replies["POST /applications"] = "offline";
  await user.click(button);
  await screen.findByRole("alert");
  replies["POST /applications"] = problem(409, "slug_taken", "Already exists.");
  await user.click(button);
  await screen.findByText("Already exists.");
  await user.type(screen.getByLabelText("Identifier"), "-two");
  replies["POST /applications"] = { status: 202, body: APP };
  await user.click(button);
  await screen.findByRole("heading", { name: "Shop" });
  const posts = sent.filter((request) => request.method === "POST");
  const [first, second, third] = posts.map((request) => request.headers.get("Idempotency-Key"));
  expect(first).toBe(second);
  expect(third).not.toBe(first);
  expect(posts[2]!.headers.get("X-CSRF-Token")).toBe("csrf");
  expect(posts[2]!.body).toMatchObject({ slug: "shop-two", owner_team_id: "t1" });
});

test("an edit keeps the version it started from, so a conflict is reported", async () => {
  const user = open("/applications/a1");
  await user.click(await screen.findByRole("button", { name: "Edit details" }));
  replies["GET /applications/a1"] = { body: { ...APP, name: "Renamed", version: 2 }, etag: '"2"' };
  await client.refetchQueries({ queryKey: ["application"] });
  replies["PATCH /applications/a1"] = problem(412, "version_changed", "Someone else changed this.");
  await user.click(screen.getByRole("button", { name: "Save changes" }));
  await screen.findByText("Someone else changed this.");
  expect(sent.find((request) => request.method === "PATCH")!.headers.get("If-Match")).toBe('"1"');
});

test("people only see what their role allows", async () => {
  replies["GET /me"] = { body: { ...DEVELOPER, roles: ["sre"], permissions: { "catalog.read": "any" } } };
  open("/applications/a1");
  await screen.findByRole("heading", { name: "Shop" });
  expect(screen.queryByRole("button", { name: /Edit|Add/ })).toBeNull();
  expect(screen.queryByRole("link", { name: "Audit log" })).toBeNull();
});

test("someone without a role is told what to do", async () => {
  replies["GET /me"] = { body: { ...DEVELOPER, roles: [], permissions: {} } };
  open("/");
  await waitFor(() => expect(screen.getByRole("heading", { name: "You have no role yet" })).toBeTruthy());
});

const TEMPLATE = {
  id: "p1", slug: "fastapi", name: "FastAPI service", description: "An API",
  versions: [{ id: "v2", version: "1.1.0", commit_sha: "b".repeat(40), services: 0 }, { id: "v1", version: "1.0.0", commit_sha: "a".repeat(40), services: 3 }],
};
const MADE = {
  id: "c1", application_id: "a1", service_slug: "shop-api", template: "FastAPI service", template_version: "1.1.0",
  status: "running", step: "repository", error: null, repository_url: null,
};

test("the wizard keeps its input when going back and sends the newest version", async () => {
  replies["GET /templates"] = { body: [TEMPLATE] };
  replies["GET /creations/availability"] = { body: { available: true } };
  replies["POST /applications/a1/creations"] = { status: 202, body: MADE };
  replies["GET /creations/c1"] = { body: MADE };
  const user = open("/applications/a1/create");
  await user.click(await screen.findByRole("radio", { name: /FastAPI/ }));
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await user.type(screen.getByLabelText("Service identifier"), "shop-api");
  await user.click(screen.getByRole("button", { name: "Continue" }));
  await user.click(screen.getByRole("button", { name: "Back" }));
  expect((screen.getByLabelText("Service identifier") as HTMLInputElement).value).toBe("shop-api");
  await user.click(screen.getByRole("button", { name: "Continue" }));
  expect(sent.some((request) => request.method === "POST")).toBe(false);
  await user.click(screen.getByRole("button", { name: "Create service" }));
  await screen.findByRole("heading", { name: "shop-api" });
  expect(sent.find((request) => request.method === "POST")!.body).toEqual({
    slug: "shop-api", description: "", tier: 3, template_version_id: "v2",
  });
});

test("without GitHub the wizard explains itself and offers no form", async () => {
  replies["GET /templates"] = { body: [TEMPLATE] };
  replies["GET /creations/availability"] = { body: { available: false } };
  open("/applications/a1/create");
  await screen.findByText(/not connected to GitHub/);
  expect(screen.queryByRole("button", { name: "Continue" })).toBeNull();
});

test("a failed creation shows the step, the reason and a retry", async () => {
  replies["GET /creations/c1"] = { body: { ...MADE, status: "failed", error: "GitHub answered 502: unwell" } };
  replies["POST /creations/c1/retry"] = { status: 202, body: MADE };
  const user = open("/creations/c1");
  await screen.findByText("GitHub answered 502: unwell");
  expect(screen.getByText("Create the repository").textContent).toContain("Failed");
  expect(screen.getByText("Generate the code").textContent).toContain("Done");
  replies["GET /creations/c1"] = { body: MADE };
  await user.click(await screen.findByRole("button", { name: "Try again" }));
  await screen.findByText("In progress");
});

test("an outdated service offers an upgrade, then links to its pull request", async () => {
  const service = {
    id: "s1", slug: "shop-api", runtime: "python", tier: 2, repository_url: null, creation_id: null, upgrade: null,
    template: { name: "FastAPI service", version: "1.0.0", newest_version: "1.1.0", newest_version_id: "v2" },
  };
  replies["GET /applications/a1"] = { body: { ...APP, services: [service] }, etag: '"1"' };
  replies["POST /services/s1/template-upgrade"] = { status: 202, body: {} };
  const user = open("/applications/a1");
  const button = await screen.findByRole("button", { name: "Upgrade shop-api to 1.1.0" });
  const upgrade = { to_version: "1.1.0", status: "opened", error: null, pull_request_url: "https://github.com/x/pull/1", conflicts: ["app/main.py"] };
  replies["GET /applications/a1"] = { body: { ...APP, services: [{ ...service, upgrade }] }, etag: '"1"' };
  await user.click(button);
  expect((await screen.findByRole("link", { name: "Review upgrade to 1.1.0" })).getAttribute("href")).toBe("https://github.com/x/pull/1");
  expect(screen.getByText("Conflicts in app/main.py")).toBeTruthy();
  expect(sent.find((request) => request.method === "POST")!.body).toEqual({ template_version_id: "v2" });
});

const RUN = {
  id: "r1", service_id: "s1", service: "shop-api", application_id: "a1", attempt: 1, event: "push", branch: "main",
  commit_sha: "c".repeat(40), title: "Add checkout", url: "https://github.com/x/actions/runs/1", status: "completed",
  conclusion: "failure", started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:02:05Z", artifact_status: null,
};

test("a failed pipeline opens at the log of the job that failed", async () => {
  const job = { status: "completed", started_at: RUN.started_at, finished_at: RUN.finished_at, failed_step: null };
  replies["GET /pipelines"] = { body: { items: [RUN], next_cursor: null } };
  replies["GET /pipelines/r1"] = {
    body: { ...RUN, artifact: null, jobs: [{ ...job, id: 1, name: "ci / verify", conclusion: "success" }, { ...job, id: 2, name: "ci / secure", conclusion: "failure", failed_step: "Insecure code" }] },
  };
  replies["GET /pipelines/r1/logs"] = { body: { text: "eval is dangerous", truncated: true } };
  const user = open("/pipelines");
  expect(await screen.findByText("2 min 5 s")).toBeTruthy();
  await user.click(screen.getByRole("link", { name: "Add checkout" }));
  expect(await screen.findByText("eval is dangerous")).toBeTruthy();
  expect(screen.getByText("Failed at: Insecure code")).toBeTruthy();
  expect(screen.getByText(/Only the end of this log/)).toBeTruthy();
});

test("a rejected image says why and that it cannot be deployed", async () => {
  const artifact = { status: "rejected", reason: "The image has no valid signature.", image: "x", digest: null, signer: null, components: null, vulnerabilities: null, scanned_at: null, verified_at: null };
  replies["GET /pipelines/r1"] = { body: { ...RUN, conclusion: "success", artifact_status: "rejected", artifact, jobs: [] } };
  open("/pipelines/r1");
  expect(await screen.findByText("The image has no valid signature.")).toBeTruthy();
  expect(screen.getByText("This image cannot be deployed.")).toBeTruthy();
});

const RESOURCES = {
  service: "shop-api", application_id: "a1", state: "running", observed_at: "2026-01-01T00:00:00Z", namespace: "shop-api-dev",
  workload: { kind: "Rollout", phase: "degraded", message: "", desired: 2, ready: 1, image: "ghcr.io/x" },
  pods: [{ name: "pod-1", node: "n1", phase: "Running", ready: false, restarts: 3, problem: "Last stop: OOMKilled", started_at: null }],
  autoscaler: null, quotas: [{ resource: "requests.cpu", used: "100m", limit: "1" }], warnings: [], sync: { status: "OutOfSync", health: "Degraded", revision: "" },
};

test("the resource explorer names what is wrong", async () => {
  replies["GET /services/s1/environments/dev/resources"] = { body: RESOURCES };
  open("/services/s1/environments/dev");
  expect(await screen.findByText("Not healthy")).toBeTruthy();
  expect(screen.getByText("1 of 2")).toBeTruthy();
  expect(screen.getByText("Last stop: OOMKilled")).toBeTruthy();
  expect(screen.getByText("No, it differs from Git")).toBeTruthy();
});

test("an unreachable cluster is shown as unknown, never as broken", async () => {
  replies["GET /services/s1/environments/dev/resources"] = { body: { ...RESOURCES, state: "unknown", workload: null, pods: [] } };
  open("/services/s1/environments/dev");
  expect(await screen.findByText("Unknown")).toBeTruthy();
  expect(screen.getByText(/may be working normally/)).toBeTruthy();
  expect(screen.queryByText("Not deployed")).toBeNull();
});

const SUMMARY = {
  id: "d1", service_id: "s1", service: "shop-api", application_id: "a1", environment: "production", state: "awaiting_approval", strategy: "canary",
  commit_sha: "a".repeat(40), requested_by: "dev@idp.test", created_at: "2026-01-01T00:00:00Z", finished_at: null, reason: null, is_rollback: false, known_good: false,
};
const DEPLOYMENT = {
  ...SUMMARY, image: "ghcr.io/x", note: "", override_reason: null, observation: null, git_commit: null, rollback_git_commit: null, config_version: 2, url: null,
  gates: [], events: [], approval: { id: "p1", decision: null, decided_by: null, comment: "", decided_at: null }, actions: ["decide"], next_environment: null,
};

test("an approver decides with a comment", async () => {
  replies["GET /deployments/d1"] = { body: DEPLOYMENT };
  replies["POST /approvals/p1/decision"] = { body: { ...SUMMARY, state: "committing" } };
  const user = open("/deployments/d1");
  await user.type(await screen.findByLabelText("Comment"), "checked");
  await user.click(screen.getByRole("button", { name: "Reject" }));
  await waitFor(() => expect(sent.find((r) => r.method === "POST")?.body).toEqual({ decision: "rejected", comment: "checked" }));
});

test("only actions the platform allows are offered", async () => {
  replies["GET /deployments/d1"] = { body: { ...DEPLOYMENT, actions: [] } };
  open("/deployments/d1");
  await screen.findByText("Waiting for approval");
  for (const name of ["Approve", "Roll back", "Cancel request"]) expect(screen.queryByRole("button", { name })).toBeNull();
});

test("missing measurements are never shown as passed", async () => {
  const gate = { stage: "Final check", name: "error rate", result: "unknown", value: null, limit: 0.01 };
  replies["GET /deployments/d1"] = { body: { ...DEPLOYMENT, state: "verifying", actions: [], gates: [gate] } };
  open("/deployments/d1");
  expect(await screen.findByText("No data")).toBeTruthy();
  expect(screen.queryByText("Passed")).toBeNull();
});

const RISK = { enabled: true, level: "high", probability: 0.614, missing: [], trained_on: "synthetic", shadow: true };

test("a risk estimate says that it is an experiment and offers nothing to do", async () => {
  replies["GET /deployments/d1"] = { body: { ...DEPLOYMENT, actions: [] } };
  replies["GET /deployments/d1/risk"] = { body: RISK };
  open("/deployments/d1");
  expect(await screen.findByText("High, 61% sure")).toBeTruthy();
  expect(screen.getByText(/made-up releases.*No decision uses it/)).toBeTruthy();
});

test("an estimate that lacks something is not shown as low risk", async () => {
  replies["GET /deployments/d1"] = { body: { ...DEPLOYMENT, actions: [] } };
  replies["GET /deployments/d1/risk"] = { body: { ...RISK, level: null, probability: null, missing: ["changed_files"] } };
  open("/deployments/d1");
  expect(await screen.findByText("Not estimated. Not known: changed files.")).toBeTruthy();
});

test("a release is shown and approved the same way when the estimate fails", async () => {
  replies["GET /deployments/d1"] = { body: DEPLOYMENT };
  replies["GET /deployments/d1/risk"] = problem(500, "error", "Broken");
  open("/deployments/d1");
  expect(await screen.findByRole("button", { name: "Approve" })).toBeTruthy();
  expect(screen.queryByText(/Estimated risk/)).toBeNull();
  expect(screen.queryByText("Broken")).toBeNull();
});

const PLACE = {
  service: "shop-api", can_deploy: true, halted_reason: null, active: null, known_good: null, drift: [], warning: null,
  builds: [{ id: "b1", commit_sha: "b".repeat(40), title: "New prices", verified_at: null }],
};
const CONFIG = {
  version: 0, values: { replicas: 3 }, note: "", created_by: null, created_at: null,
  effective: { strategy: "canary", replicas: 3, autoscaling: { enabled: false, min: 2, max: 4, cpu_percent: 70 }, memory_mb: 192, check: { path: "/", expect: null }, env: {} },
};
function openPlace(place: object = {}) {
  replies["GET /services/s1/environments/dev/resources"] = { body: { ...RESOURCES, state: "not_deployed", workload: null } };
  replies["GET /services/s1/environments/dev/deployment"] = { body: { ...PLACE, ...place } };
  replies["GET /services/s1/environments/dev/config"] = { body: { can_edit: true, current: CONFIG, history: [] } };
  return open("/services/s1/environments/dev");
}

test("a version that failed before asks for a reason", async () => {
  const user = openPlace();
  replies["POST /deployments"] = problem(409, "not_deployable", "This image failed here with the same settings.");
  await user.click(await screen.findByRole("button", { name: "Deploy to dev" }));
  await user.type(await screen.findByLabelText("Reason to try a failed version again"), "database was down");
  await user.click(screen.getByRole("button", { name: "Deploy to dev" }));
  await waitFor(() => expect(sent.filter((r) => r.method === "POST").at(-1)?.body).toMatchObject({ artifact_id: "b1", override_reason: "database was down" }));
});

test("a stopped environment offers no deployment", async () => {
  openPlace({ halted_reason: "The rollback did not recover the service" });
  await screen.findByText("Deployments are stopped here.");
  expect(screen.queryByRole("button", { name: "Deploy to dev" })).toBeNull();
});

test("settings keep what the form does not show and parse variables", async () => {
  const user = openPlace();
  await user.click(await screen.findByRole("button", { name: "Change settings" }));
  await user.type(screen.getByLabelText("Variables"), "URL=http://x?a=b");
  replies["POST /services/s1/environments/dev/config"] = { status: 201, body: CONFIG };
  await user.click(screen.getByRole("button", { name: "Save settings" }));
  await waitFor(() => expect(sent.find((r) => r.method === "POST")?.body).toMatchObject({ values: { replicas: 3, env: { URL: "http://x?a=b" }, check: { path: "/", expect: null } } }));
});

const SIZE = { name: "size", title: "Size", description: "Memory", default: "small", options: ["small", "large"], minimum: null, maximum: null };
const DISK = { name: "storage_gb", title: "Disk in GB", description: "Grows only", default: 1, options: null, minimum: 1, maximum: 20 };
const MODULES = { available: true, items: [{ id: "postgres-database", name: "PostgreSQL database", description: "A database", fields: [SIZE, DISK] }] };
const REQUEST = {
  id: "r1", resource_id: "i1", service_id: "s1", service: "shop-api", environment: "dev", module: "postgres-database", name: "orders-db",
  action: "delete", status: "awaiting_approval", inputs: { size: "small", storage_gb: 1 }, old_inputs: null,
  plan: [{ resource: "manifest cluster", action: "delete", fields: [] }], destructive: true, message: null, note: "", comment: "",
  requested_by: "dev@idp.test", decided_by: null, created_at: "2026-01-01T00:00:00Z", finished_at: null, replaces_id: null, actions: ["decide"],
};

test("an infrastructure request sends numbers as numbers", async () => {
  replies["GET /infrastructure/modules"] = { body: MODULES };
  replies["GET /applications/a1"] = { body: { ...APP, services: [{ id: "s1", slug: "shop-api" }] } };
  const user = open("/infrastructure/new");
  await user.selectOptions(await screen.findByLabelText("Application"), await screen.findByRole("option", { name: "Shop" }));
  await screen.findByRole("option", { name: "shop-api" });
  await user.type(screen.getByLabelText("Name"), "orders-db");
  replies["POST /infrastructure/requests"] = { status: 202, body: REQUEST };
  replies["GET /infrastructure/requests/r1"] = { body: REQUEST };
  await user.click(screen.getByRole("button", { name: "Make a plan" }));
  await waitFor(() => expect(sent.find((r) => r.method === "POST")?.body).toEqual({
    action: "create", service_id: "s1", environment: "dev", module: "postgres-database", name: "orders-db", inputs: { size: "small", storage_gb: 1 }, note: "",
  }));
});

test("a plan that deletes something asks for its name", async () => {
  replies["GET /infrastructure/modules"] = { body: MODULES };
  replies["GET /infrastructure/requests/r1"] = { body: REQUEST };
  replies["POST /infrastructure/requests/r1/decision"] = { body: { ...REQUEST, status: "approved", actions: [] } };
  const user = open("/infrastructure/requests/r1");
  await user.type(await screen.findByLabelText("Type orders-db to confirm"), "orders-db");
  await user.click(screen.getByRole("button", { name: "Approve this plan" }));
  await waitFor(() => expect(sent.find((r) => r.method === "POST")?.body).toEqual({ decision: "approved", comment: "", confirm: "orders-db" }));
});

test("a requester sees no approval button", async () => {
  replies["GET /infrastructure/modules"] = { body: MODULES };
  replies["GET /infrastructure/requests/r1"] = { body: { ...REQUEST, actions: ["cancel"] } };
  open("/infrastructure/requests/r1");
  await screen.findByRole("button", { name: "Cancel request" });
  expect(screen.queryByRole("button", { name: "Approve this plan" })).toBeNull();
});

const SEEN = "/services/s1/environments/dev";
const TIMES = Array.from({ length: 5 }, (_, i) => 1_800_000_000 + i * 30);
const NUMBERS = {
  service: "shop-api", application_id: "a1", step: 30, window: 60, times: TIMES,
  rate: [1, 1, 1, 1, 1], errors: [0, 0, 0.5, 0, null], p95: [0.01, 0.01, 0.02, 0.01, null], memory: [null, null, null, null, null], releases: [],
};
const LINE = { id: "1", at: "2027-01-15T08:01:00Z", level: "error", message: "GET /stock answered 500", exception: "ValueError: no stock", trace_id: "ab", version: "v1", pod: "p" };

test("an error spike leads to the failed trace and its log line in three clicks", async () => {
  replies[`GET ${SEEN}/metrics`] = { body: NUMBERS };
  replies[`GET ${SEEN}/traces`] = { body: [{ trace_id: "ab", at: LINE.at, name: "GET /stock", seconds: 0.02, failed: true }] };
  replies[`GET ${SEEN}/logs`] = { body: [] };
  replies[`GET ${SEEN}/traces/ab`] = { body: {
    trace_id: "ab", at: LINE.at, logs: [LINE],
    spans: [{ id: "1", parent: null, name: "GET /stock", service: "shop-api", offset: 0, seconds: 0.02, failed: true, message: "ValueError: no stock", attributes: {}, hidden: false }],
  } };
  const user = open(`${SEEN}/monitoring`);
  const chart = await screen.findByRole("slider", { name: /Failed requests/ });
  chart.focus();
  await user.keyboard("{ArrowLeft}{ArrowLeft}{Enter}");
  expect(chart.getAttribute("aria-valuetext")).toContain("50%");
  await screen.findByText(/^Showing/);
  expect((screen.getByLabelText("Only failed") as HTMLInputElement).checked).toBe(true);
  await user.click(await screen.findByRole("link", { name: "GET /stock" }));
  expect((await screen.findByText("GET /stock answered 500")).parentElement!.textContent).toContain("ValueError: no stock");
});

test("missing numbers and silent monitoring are never shown as healthy", async () => {
  replies["GET /environments"] = { body: [{ slug: "production", name: "Production", description: "", requires_approval: true }] };
  replies["GET /monitoring"] = { body: [{ service_id: "s1", service: "shop-api", application: "Shop", rate: null, errors: null, p95: null }] };
  replies["GET /monitoring/missing"] = { body: ["idp-platform"] };
  replies["GET /monitoring/alerts"] = { body: ["Images in use have not been scanned for three days"] };
  open("/monitoring");
  await screen.findByText("No data");
  await screen.findByText(/Not measured for at least 5 minutes: idp-platform/);
  expect(screen.queryByText("No errors")).toBeNull();
  replies["GET /monitoring"] = problem(503, "monitoring_unavailable", "Monitoring does not answer.");
  await client.refetchQueries({ queryKey: ["monitoring"] });
  await screen.findByText(/may be out of date/);
});

test("logs that cannot be read do not hide the charts", async () => {
  replies[`GET ${SEEN}/metrics`] = { body: NUMBERS };
  replies[`GET ${SEEN}/traces`] = { body: [] };
  replies[`GET ${SEEN}/logs`] = problem(503, "monitoring_unavailable", "Monitoring does not answer.");
  open(`${SEEN}/monitoring`);
  await screen.findByRole("slider", { name: /Traffic/ });
  expect((await screen.findByRole("alert")).textContent).toContain("Monitoring does not answer");
});

test("a chart leaves a gap where nothing was measured", () => {
  expect(line([0, null, 1, 1], 1)).toBe("M0.0 100.0h0M666.7 0.0h0L1000.0 0.0");
  expect([0.013, 0.05, 7, 120].map(round)).toEqual([0.02, 0.05, 10, 200]);
});

test("steps are placed under their parent, also when a parent is missing or a trace is damaged", () => {
  const spans = [{ id: "c", parent: "b" }, { id: "a", parent: "lost" }, { id: "b", parent: "a" }, { id: "x", parent: "y" }, { id: "y", parent: "x" }];
  expect(arrange(spans).map(({ span, depth }) => `${span.id}${depth}`)).toEqual(["a0", "b1", "c2"]);
});

const OBJECTIVE = {
  id: "o1", service_id: "s1", service: "shop-api", environment: "production", kind: "availability", objective: 99.9, threshold_ms: null, window_days: 30,
  good: 0, total: 0, compliance: null, remaining: null, policy: "unknown", measured_at: null, alerts_published: false, can_edit: true,
};
const INCIDENT = {
  id: "i1", number: 7, title: "shop-api: no pod is ready", severity: 2, state: "detected", source: "alert", service_id: "s1", service: "shop-api", environment: "production",
  firing: ["down"], deployment_id: "d1", lead: null, started_at: "2027-01-15T08:00:00Z", detected_at: "2027-01-15T08:02:00Z", recovered_at: null, resolved_at: null,
  acknowledged_at: null, closed_at: null, has_report: false, can_edit: true, next_states: ["acknowledged"],
  events: [{ at: "2027-01-15T07:58:00Z", kind: "deployment", message: "Release of abc1234 was started", actor: "system", deployment_id: "d1" }],
};

test("numbers about an objective never look better than they are", () => {
  expect(share(0.99996)).toBe("99.996%");
  expect(share(0.999999)).toBe("99.999%");
  expect([left(0.999), left(0), left(-0.001), left(null)]).toEqual(["99%", "0%", "Overspent by 1%", "–"]);
  expect(lasted("2027-01-15T08:00:00Z", "2027-01-15T09:05:00Z")).toBe("1 h 5 min");
});

test("an objective without requests is not on target", async () => {
  replies["GET /slos"] = { body: [OBJECTIVE] };
  open("/objectives");
  await screen.findByText("No requests measured");
  expect(screen.queryByText("On target")).toBeNull();
  expect(screen.queryByRole("link", { name: "Add an objective" })).toBeNull(); // this person may not
});

test("an incident is taken on, and its likely cause is one click away", async () => {
  replies["GET /incidents/i1"] = { body: INCIDENT };
  replies["POST /incidents/i1/transition"] = { body: INCIDENT };
  const user = open("/incidents/i1");
  await user.type(await screen.findByLabelText("What did you find or do?"), "Looking");
  expect(screen.getByRole("link", { name: "The release shortly before it" }).getAttribute("href")).toBe("/deployments/d1");
  expect(screen.getByText(/still firing/).textContent).toContain("down");
  await user.click(screen.getByRole("button", { name: "Take it on" }));
  await waitFor(() => expect(sent.find((r) => r.method === "POST")?.body).toEqual({ state: "acknowledged", message: "Looking" }));
});

test("a serious incident offers its report before it can be closed", async () => {
  replies["GET /incidents/i1"] = { body: { ...INCIDENT, state: "resolved", firing: [], recovered_at: "2027-01-15T08:10:00Z", next_states: ["investigating", "closed"] } };
  replies["GET /incidents/i1/report"] = { body: { text: "# Incident 7\n\nTODO\n", saved: false } };
  replies["PUT /incidents/i1/report"] = problem(422, "report_unfinished", "Some sections still say TODO.");
  const user = open("/incidents/i1");
  await user.click(await screen.findByRole("button", { name: "Write report" }));
  await screen.findByDisplayValue(/TODO/);
  await user.click(screen.getByRole("button", { name: "Save report" }));
  await screen.findByText("Some sections still say TODO.");
});

test("the overview calls what it cannot know unknown", async () => {
  replies["GET /incidents"] = { body: { items: [INCIDENT], next_cursor: null } };
  replies["GET /slos"] = { body: [{ ...OBJECTIVE, policy: "blocked" }] };
  open("/");
  await screen.findByText("1 open, the worst has severity 2");
  await screen.findByText("1 of 1 missed");
  expect((await screen.findAllByText("Unknown")).length).toBe(4);
});

const RUNNING = {
  service_id: "s1", service: "shop-api", environment: "dev", artifact_id: "b1", commit_sha: "abcdef0123", vulnerabilities: {},
  scanned_at: new Date().toISOString(), violations: [], can_edit: false,
};
const EXCEPTION = {
  id: "x1", service_id: "s1", service: "shop-api", environment: "dev", policy: "require-probes", reason: "The probe comes next week", state: "waiting",
  requested_by: "dev@idp.test", created_at: "2027-01-15T08:00:00Z", expires_at: "2027-01-22T08:00:00Z", decided_by: null, comment: "", in_cluster: false,
  can_decide: false, can_end: false,
};
function security(place: object, policies = "checked", exceptions: object[] = []) {
  replies["GET /security/overview"] = { body: { policies, places: [{ ...RUNNING, ...place }] } };
  replies["GET /security/findings"] = { body: { items: [], total: 0 } };
  replies["GET /security/exceptions"] = { body: exceptions };
}

test("a service is called safe only when somebody looked", async () => {
  security({ violations: null, scanned_at: null }, "unknown");
  open("/security");
  await screen.findByText(/nobody knows/);
  expect(screen.getAllByText("Unknown")).toHaveLength(2);
  expect(screen.getByText("Never")).toBeTruthy();
  expect(screen.queryByText("All kept")).toBeNull();
  expect(screen.queryByText("None known")).toBeNull();
  expect(old(null)).toBe(true);
  expect(old("2027-01-15T08:00:00Z", Date.parse("2027-01-18T08:00:00Z"))).toBe(true);
  expect(old("2027-01-15T08:00:00Z", Date.parse("2027-01-16T08:00:00Z"))).toBe(false);
});
test("broken policies and vulnerabilities are shown", async () => {
  security({ violations: [{ policy: "require-probes", about: "Pod p", message: "No probe" }], vulnerabilities: { critical: 2, low: 1 } });
  open("/security");
  await screen.findByText("1 broken");
  expect(screen.getByText("No probe")).toBeTruthy();
  expect(screen.getByText("2 critical")).toBeTruthy();
});
test("only a person who may decide on an exception gets the buttons", async () => {
  security({}, "checked", [EXCEPTION]);
  open("/security");
  await screen.findByText("The probe comes next week");
  expect(screen.queryByRole("button", { name: "Allow it" })).toBeNull();
  cleanup();
  security({}, "checked", [{ ...EXCEPTION, can_decide: true }]);
  replies["POST /security/exceptions/x1/decision"] = { body: { ...EXCEPTION, state: "active" } };
  const user = open("/security");
  await user.type(await screen.findByLabelText("Comment"), "Fine");
  await user.click(screen.getByRole("button", { name: "Allow it" }));
  await waitFor(() => expect(sent.find((s) => s.method === "POST")?.body).toEqual({ decision: "approved", comment: "Fine" }));
});

test("a secret is sent once and never shown again", async () => {
  const path = "/services/s1/environments/dev/secrets";
  const secret = { name: "API_KEY", version: 2, changed_by: "dev@idp.test", changed_at: "2027-01-15T08:00:00Z", in_use: 1 };
  replies[`GET ${path}`] = { body: { service: "shop-api", can_change: true, items: [secret] } };
  replies[`PUT ${path}/API_KEY`] = { body: {} };
  const user = open(path);
  await screen.findByText("Still version 1");
  await user.type(screen.getByLabelText("Name"), "API_KEY");
  await user.type(screen.getByLabelText("Value"), "hush");
  await user.click(screen.getByRole("button", { name: "Save" }));
  await waitFor(() => expect(screen.getByLabelText<HTMLTextAreaElement>("Value").value).toBe(""));
  expect(sent.find((s) => s.method === "PUT")?.body).toEqual({ value: "hush" });
  expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state))).not.toContain("hush");
  cleanup();
  replies[`GET ${path}`] = { body: { service: "shop-api", can_change: false, items: [secret] } };
  open(path);
  await screen.findByText("Still version 1");
  expect(screen.queryByRole("button")?.textContent).not.toBe("Remove");
  expect(screen.queryByLabelText("Value")).toBeNull();
});

const RATES = { currency: "USD", cpu_core_hour: "0.03", memory_gib_hour: "0.004", storage_gib_month: "0.1", sent_gib: "0.09", valid_from: "2000-01-01T00:00:00Z", set_by: null };
const USE = {
  service_id: "s1", service: "shop-api", team: "Payments", environment: "dev", cpu_used: 1, cpu_requested: 8.4, memory_used: 12, memory_requested: 16,
  storage: 0, received: 0.1, sent: 0.2, cost: 0.316, unused: 0, beyond: 0,
};
const ADVICE = {
  id: "r1", service_id: "s1", service: "shop-api", environment: "dev", rule: "memory-risk", evidence: "Uses 180 MB.", suggestion: "Raise the memory limit to 288 MB.",
  status: "open", decided_by: null, comment: "", config_version: null, can_accept: true, can_dismiss: true,
};
function costs(resources: object, advice: object[] = [], quotas: object = { known: true, items: [] }) {
  replies["GET /analytics/resources"] = { body: { days: 7, hours: 168, measured: 1, rates: RATES, mixed_currencies: false, items: [USE], by_day: [], teams: [], forecast: null, ...resources } };
  replies["GET /analytics/recommendations"] = { body: advice };
  replies["GET /analytics/quotas"] = { body: quotas };
}

test("money is readable, however little it is", () => {
  expect([money(0, "USD"), money(12.345, "USD"), money(0.0123, "EUR"), money(0.00001, "USD")]).toEqual(["$0.00", "$12.35", "€0.0123", "under $0.0001"]);
});

test("an estimate says when part of the time was not measured", async () => {
  costs({ measured: 0.4 }, [], { known: false, items: [] });
  open("/costs");
  await screen.findByText(/Only 40% of this time was measured/);
  expect(screen.getByText(/an estimate, not a bill/)).toBeTruthy();
  await screen.findByText(/nobody knows how much is used now/);
  expect(screen.getByText(/Nobody has set real ones yet/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Set new prices" })).toBeNull(); // this person may not
});

test("a suggestion is accepted, or turned down with a reason", async () => {
  costs({}, [ADVICE], { known: true, items: [{ service_id: "s1", service: "shop-api", environment: "dev", resource: "pods", used: 9, limit: 10 }] });
  replies["POST /analytics/recommendations/r1/accept"] = { body: ADVICE };
  replies["POST /analytics/recommendations/r1/dismiss"] = { body: ADVICE };
  const user = open("/costs");
  await screen.findByText("90%, nearly full");
  await user.click(await screen.findByRole("button", { name: "Turn it down" }));
  await user.type(screen.getByLabelText("Why not?"), "Only a test");
  await user.click(screen.getByRole("button", { name: "Turn it down" }));
  await waitFor(() => expect(sent.find((s) => s.path.endsWith("/dismiss"))?.body).toEqual({ comment: "Only a test" }));
  await user.click(screen.getByRole("button", { name: "Back" }));
  await user.click(screen.getByRole("button", { name: "Change the settings" }));
  await waitFor(() => expect(sent.some((s) => s.path.endsWith("/accept"))).toBe(true));
});

test("the next month, the teams and what was reserved for nothing", async () => {
  costs({
    items: [{ ...USE, cost: 8, unused: 2, beyond: 1 }, { ...USE, service_id: "s2", service: "books", team: "Library", cost: 2, unused: 0, beyond: 0 }],
    teams: [{ team: "Payments", cost: 8, unused: 2 }, { team: "Library", cost: 2, unused: 0 }],
    forecast: { expected: 40, low: 30, high: 50, days: 20 },
  });
  open("/costs");
  await screen.findByText(/\$2.00 of it \(20%\) was reserved and never used/);
  expect(screen.getByText("$40.00")).toBeTruthy();
  expect(screen.getByText(/between \$30.00 and \$50.00/)).toBeTruthy();
  expect(screen.getByText("80%")).toBeTruthy();
});

test("without a week of measurements nothing is said about the next month", async () => {
  costs({});
  open("/costs");
  await screen.findByText(/can be said after seven days/);
});

const QUALITY: Quality = {
  enabled: true, trained_on: "synthetic", model_version: "abc", outcomes: { low: 8, high: 2 }, enough: false, needed: 300, needed_each: 50,
  judged: 10, right: 6, right_without_model: 8, high: 2, high_found: 1, calibration_error: 0.25,
  drift: [{ input: "changed_files", index: 0.5, changed: true }, { input: "incidents", index: 0, changed: false }], overrides: { releases: 3, went_wrong: 1 },
};

function delivery(quality: object) {
  replies["GET /deployments"] = { body: { items: [], next_cursor: null } };
  replies["GET /approvals"] = { body: [] };
  replies["GET /analytics/dora"] = { body: { days: 30, changes: 0, incidents: 0 } };
  replies["GET /analytics/golden-path"] = { body: {
    days: 90, started: 4, created: 3, failed: 1, released: 3, production: 1, first_release_median: 600, first_release_p90: 1200, first_production_median: null,
    templates: [{ template: "FastAPI service", services: 5, newest: 4 }], without_template: 2,
  } };
  replies["GET /analytics/api-usage"] = { body: { known: false, days: 7, items: [] } };
  replies["GET /analytics/risk-model"] = { body: quality };
}

test("the way to production and an honest word about the risk estimates", async () => {
  delivery(QUALITY);
  open("/deployments");
  await screen.findByText("3 of 4 (75%)");
  expect(screen.getByText("4 of 5 (80%)")).toBeTruthy();
  expect(await screen.findByText(/10 releases with a known end of the 300 it takes/)).toBeTruthy();
  expect(screen.getByText(/Always saying what happens most often is right for 8/)).toBeTruthy();
  expect(screen.getByText("changed files")).toBeTruthy();
  expect(screen.getByText("3, of which 1 went wrong")).toBeTruthy();
});

test("risk estimates that are switched off are not mentioned", async () => {
  delivery({ enabled: false });
  open("/deployments");
  await screen.findByText("3 of 4 (75%)");
  await waitFor(() => expect(screen.queryByText("How good the risk estimates are")).toBeNull());
});
