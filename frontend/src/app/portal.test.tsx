import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { App } from "./App";

const TEAM = { id: "t1", slug: "pay", name: "Payments", cost_center: null };
const APP = { id: "a1", slug: "shop", name: "Shop", description: "", owner_team_id: "t1", status: "active", version: 1, services: [] };
const DEVELOPER = {
  id: "u1", email: "dev@idp.test", name: "Dev", roles: ["developer"], team_ids: ["t1"], csrf_token: "csrf",
  permissions: { "catalog.read": "team", "catalog.write": "team" },
};

type Reply = { status?: number; body?: unknown; etag?: string } | "offline";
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
    "GET /dashboard": { body: { applications: { active: 2 } } },
  };
  vi.stubGlobal("fetch", async (url: string, init: RequestInit) => {
    const path = new URL(url, "http://x").pathname.replace("/api/v1", "");
    sent.push({ method: init.method!, path, headers: new Headers(init.headers), body: init.body && JSON.parse(init.body as string) });
    const reply = replies[`${init.method} ${path}`];
    if (!reply) throw new Error(`unexpected ${init.method} ${path}`);
    if (reply === "offline") throw new TypeError("offline");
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
  expect(screen.getAllByText("Unknown")).toHaveLength(7);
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
