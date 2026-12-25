import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { ServicePicker } from "../components/ServicePicker";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

const LEVELS = ["critical", "high", "medium", "low", "unknown"] as const;
type Level = (typeof LEVELS)[number];
type Violation = { policy: string; about: string; message: string };
type Place = {
  service_id: string; service: string; environment: string; artifact_id: string; commit_sha: string;
  vulnerabilities: Partial<Record<Level, number>>; scanned_at: string | null; violations: Violation[] | null; can_edit: boolean;
};
type Overview = { policies: "checked" | "not_installed" | "unknown"; places: Place[] };
type Findings = {
  total: number;
  items: { id: string; vulnerability: string; severity: Level; package: string; installed: string; fixed: string; title: string; url: string;
    service: string; commit_sha: string; environments: string[]; first_seen_at: string }[];
};
type Exception = {
  id: string; service_id: string; service: string; environment: string; policy: string; reason: string; state: "waiting" | "active" | "rejected" | "ended";
  requested_by: string; created_at: string; expires_at: string; decided_by: string | null; comment: string; in_cluster: boolean; can_decide: boolean; can_end: boolean;
};

const RULES: Record<string, string> = {
  "require-non-root": "Never runs as root", "deny-privileged": "No special rights on the machine", "require-resources": "Has limits for memory and processor",
  "require-probes": "Can be asked whether it works", "allowed-registries": "Image from an approved place, named by digest", "verify-signature": "Built and signed by the platform's pipeline",
  "verify-scan": "Scanned, without a critical vulnerability that has a fix", "restrict-public-routes": "Public only under the platform's own address", "restrict-public-services": "Reached only through the gateway",
};
const EXCEPTIONS = ["require-resources", "require-probes", "allowed-registries", "restrict-public-routes", "restrict-public-services", "verify-scan"];
const COLORS: Record<Level, string> = { critical: "text-bad", high: "text-bad", medium: "text-warn", low: "", unknown: "text-warn" };
const STATES: Record<Exception["state"], [string, string]> = {
  waiting: ["text-warn", "Waits for a decision"], active: ["text-warn", "Allowed"], rejected: ["text-muted", "Rejected"], ended: ["text-muted", "Ended"],
};
const DAY = 86_400_000;
const PAGE = 50;

export const old = (scanned: string | null, now = Date.now()) => !scanned || now - Date.parse(scanned) > 2 * DAY;

export function Security({ me }: { me: Me }) {
  const overview = useQuery({ queryKey: ["security"], queryFn: () => get<Overview>("/security/overview"), refetchInterval: 30_000 });
  return (
    <>
      <Title action={can(me, "catalog.write") && <Link to="/security/exceptions/new" className="button">Ask for an exception</Link>}>Security</Title>
      <Loaded query={overview}>{(data) => <Places data={data} />}</Loaded>
      <Exceptions />
      <Vulnerabilities />
    </>
  );
}

function Places({ data }: { data: Overview }) {
  const scan = useSubmit([["security"], ["findings"]]);
  return (
    <>
      {data.policies !== "checked" && (
        <p role="status" className="border-warn text-warn mb-4 border-l-4 py-1 pl-3">
          {data.policies === "unknown" ? "The cluster does not answer, so nobody knows whether policies are broken." : "The cluster does not check any policies yet."}
        </p>
      )}
      <Problem error={scan.error} />
      {data.places.length === 0 ? <Empty>None of your services is running yet.</Empty> : (
        <Table head={["Running service", "Policies", "Vulnerabilities", "Last scan"]}>
          {data.places.map((item) => (
            <tr key={`${item.service_id}-${item.environment}`}>
              <td><Link to={`/services/${item.service_id}/environments/${item.environment}`} className="link">{item.service}</Link><div className="text-muted text-sm">{item.environment}</div></td>
              <td>
                {item.violations === null ? <span className="text-warn">Unknown</span>
                  : item.violations.length === 0 ? <span className="text-good font-medium">All kept</span>
                  : <Broken items={item.violations} />}
              </td>
              <td><Counts of={item.vulnerabilities} scanned={item.scanned_at !== null} /></td>
              <td>
                {item.scanned_at ? <span className={old(item.scanned_at) ? "text-warn" : ""}>{new Date(item.scanned_at).toLocaleString()}</span> : <span className="text-warn">Never</span>}
                {item.can_edit && (
                  <div>
                    <button className="link text-sm" disabled={scan.isPending} onClick={() => scan.mutate({ path: `/security/scans/${item.artifact_id}`, method: "POST" })}>
                      Scan again<span className="sr-only"> {item.service} in {item.environment}</span>
                    </button>
                  </div>
                )}
              </td>
            </tr>
          ))}
        </Table>
      )}
      {scan.isSuccess && <p role="status" className="text-muted mt-2 text-sm">The scan has started. New results appear here by themselves.</p>}
    </>
  );
}

function Broken({ items }: { items: Violation[] }) {
  const names = [...new Set(items.map((item) => item.policy))];
  return (
    <details>
      <summary className="text-bad font-medium">{names.length} broken</summary>
      <ul className="mt-1 text-sm">
        {items.map((item, i) => <li key={i} className="mb-1">{RULES[item.policy] ?? item.policy}: {item.about}<div className="text-muted">{item.message}</div></li>)}
      </ul>
    </details>
  );
}

function Counts({ of, scanned }: { of: Place["vulnerabilities"]; scanned: boolean }) {
  if (!scanned) return <span className="text-warn">Unknown</span>;
  const found = LEVELS.filter((level) => of[level]);
  if (!found.length) return <span className="text-good font-medium">None known</span>;
  return <ul>{found.map((level) => <li key={level} className={`${COLORS[level]} tabular-nums`}>{of[level]} {level}</li>)}</ul>;
}

function Vulnerabilities() {
  const [search, setSearch] = useSearchParams();
  const severity = search.get("severity") ?? "", fixable = search.get("fixable") === "true";
  const [offset, setOffset] = useState(0);
  const query = useQuery({
    queryKey: ["findings", severity, String(fixable), String(offset)],
    queryFn: () => get<Findings>(`/security/findings?${new URLSearchParams({ ...(severity && { severity }), fixable: String(fixable), offset: String(offset) })}`),
  });
  const filter = (change: Record<string, string>) => {
    const next = Object.fromEntries(Object.entries({ severity, fixable: String(fixable), ...change }).filter(([, value]) => value && value !== "false"));
    setOffset(0);
    setSearch(next, { replace: true });
  };
  return (
    <section className="mt-10">
      <h2 className="mb-1">Vulnerabilities in running images</h2>
      <p className="text-muted mb-3 max-w-prose">Running images are compared with the newest list of vulnerabilities every day.</p>
      <div className="mb-4 flex flex-wrap items-end gap-6">
        <Field label="Severity">
          {(id) => <select id={id} className="field" value={severity} onChange={(event) => filter({ severity: event.target.value })}><option value="">All</option>{LEVELS.map((level) => <option key={level}>{level}</option>)}</select>}
        </Field>
        <label className="flex items-center gap-2 py-2"><input type="checkbox" checked={fixable} onChange={(event) => filter({ fixable: String(event.target.checked) })} />Only with a fix</label>
      </div>
      <Loaded query={query}>
        {(page) => page.items.length === 0 ? <Empty>{severity || fixable ? "None match." : "None are known. An image that was never scanned is not listed here."}</Empty> : (
          <>
            <Table head={["Vulnerability", "Severity", "Package", "Fixed in", "Service", "Known since"]}>
              {page.items.map((item) => (
                <tr key={item.id}>
                  <td>
                    {item.url.startsWith("https://") ? <a href={item.url} className="link" target="_blank" rel="noreferrer">{item.vulnerability}</a> : item.vulnerability}
                    <div className="text-muted max-w-xs text-sm">{item.title}</div>
                  </td>
                  <td className={`${COLORS[item.severity]} font-medium`}>{item.severity}</td>
                  <td className="break-all">{item.package}<div className="text-muted text-sm">{item.installed}</div></td>
                  <td className="break-all">{item.fixed || <span className="text-muted">No fix yet</span>}</td>
                  <td>{item.service}<div className="text-muted text-sm">{item.environments.join(", ")}, {item.commit_sha.slice(0, 7)}</div></td>
                  <td className="whitespace-nowrap">{new Date(item.first_seen_at).toLocaleDateString()}</td>
                </tr>
              ))}
            </Table>
            <div className="mt-3 flex items-center gap-4">
              <span className="text-muted text-sm tabular-nums">{offset + 1} to {offset + page.items.length} of {page.total}</span>
              {offset > 0 && <button className="button" onClick={() => setOffset(offset - PAGE)}>Previous</button>}
              {offset + PAGE < page.total && <button className="button" onClick={() => setOffset(offset + PAGE)}>Next</button>}
            </div>
          </>
        )}
      </Loaded>
    </section>
  );
}

function Exceptions() {
  const [all, setAll] = useState(false);
  const query = useQuery({ queryKey: ["exceptions", String(all)], queryFn: () => get<Exception[]>(`/security/exceptions?show=${all ? "all" : "open"}`), refetchInterval: 15_000 });
  return (
    <section className="mt-10">
      <h2 className="mb-3">Exceptions</h2>
      <label className="mb-3 flex items-center gap-2"><input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} />Include past ones</label>
      <Loaded query={query}>
        {(items) => items.length === 0 ? <Empty>{all ? "There has never been one." : "Every policy applies to every service."}</Empty> : (
          <ul className="divide-line border-line divide-y border-y">{items.map((item) => <One key={item.id} item={item} />)}</ul>
        )}
      </Loaded>
    </section>
  );
}

function One({ item }: { item: Exception }) {
  const [comment, setComment] = useState("");
  const submit = useSubmit([["exceptions"], ["security"]]);
  const [color, label] = STATES[item.state];
  const send = (path: string, body?: object) => submit.mutate({ path: `/security/exceptions/${item.id}/${path}`, method: "POST", ...(body && { body }) });
  return (
    <li className="space-y-1 py-4">
      <p><span className="font-medium">{item.service} in {item.environment}</span> without the rule “{RULES[item.policy] ?? item.policy}”</p>
      <p className="max-w-prose">{item.reason}</p>
      <p className="text-sm">
        <span className={`${color} font-medium`}>{label}</span>
        {(item.state === "waiting" || item.state === "active") && <> until {new Date(item.expires_at).toLocaleString()}</>}
        {item.state === "active" && !item.in_cluster && <span className="text-warn">. On its way to the cluster</span>}
      </p>
      <p className="text-muted text-sm">Asked by {item.requested_by}{item.decided_by && <>, decided by {item.decided_by}</>}{item.comment && <>: {item.comment}</>}</p>
      <div className="flex flex-wrap items-end gap-3 pt-1">
        {item.can_decide && (
          <>
            <Field label="Comment">{(id) => <input id={id} className="field" maxLength={500} value={comment} onChange={(event) => setComment(event.target.value)} />}</Field>
            <button className="button primary" disabled={submit.isPending} onClick={() => send("decision", { decision: "approved", comment })}>Allow it</button>
            <button className="button" disabled={submit.isPending} onClick={() => send("decision", { decision: "rejected", comment })}>Reject</button>
          </>
        )}
        {item.can_end && <button className="button" disabled={submit.isPending} onClick={() => send("end")}>{item.state === "waiting" ? "Withdraw" : "End it now"}</button>}
      </div>
      <Problem error={submit.error} />
    </li>
  );
}

export function NewException() {
  const navigate = useNavigate();
  const submit = useSubmit<Exception>([["exceptions"]], () => void navigate("/security"));
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = Object.fromEntries(new FormData(event.currentTarget)) as Record<string, string>;
    submit.mutate({
      path: "/security/exceptions", method: "POST",
      body: { service_id: form.service, environment: form.environment, policy: form.policy, reason: form.reason, days: Number(form.days) },
    });
  };
  return (
    <>
      <Title>Ask for an exception</Title>
      <p className="mb-6 max-w-prose">
        Someone from security decides. The exception ends by itself. There are none for unsigned images, for
        running as root or for special rights on the machine.
      </p>
      <form onSubmit={send} className="max-w-lg space-y-5">
        <ServicePicker />
        <Field label="Which rule can the service not keep?">
          {(id) => <select id={id} name="policy" className="field">{EXCEPTIONS.map((name) => <option key={name} value={name}>{RULES[name]}</option>)}</select>}
        </Field>
        <Field label="Why, and what happens until it can?">{(id) => <textarea id={id} name="reason" className="field" rows={3} required minLength={10} maxLength={500} />}</Field>
        <Field label="For how many days?" hint="90 at most.">{(id, hint) => <input id={id} aria-describedby={hint} name="days" type="number" className="field" required min={1} max={90} defaultValue={14} />}</Field>
        <Problem error={submit.error} />
        <button className="button primary" disabled={submit.isPending}>Ask</button>
      </form>
    </>
  );
}
