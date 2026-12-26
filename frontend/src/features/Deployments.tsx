import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { ApiError, get } from "../lib/api";
import { useSubmit } from "../lib/useSubmit";
import { ApiUse, GoldenPath, RiskModel } from "./Adoption";
import { Delivery } from "./Delivery";

type State =
  | "validating" | "awaiting_approval" | "committing" | "syncing" | "progressing" | "verifying" | "rolling_back"
  | "succeeded" | "failed" | "rolled_back" | "rollback_failed" | "rejected" | "cancelled";
export type Summary = {
  id: string;
  service_id: string;
  service: string;
  application_id: string;
  environment: string;
  state: State;
  strategy: string;
  commit_sha: string;
  requested_by: string;
  created_at: string;
  finished_at: string | null;
  reason: string | null;
  is_rollback: boolean;
  known_good: boolean;
};
type Gate = { stage: string; name: string; result: string; value: number | string | null; limit: number | null };
type Detail = Summary & {
  image: string;
  note: string;
  override_reason: string | null;
  observation: string | null;
  git_commit: string | null;
  rollback_git_commit: string | null;
  config_version: number | null;
  url: string | null;
  gates: Gate[];
  events: { at: string; state: State; message: string }[];
  approval: { id: string; decision: string | null; decided_by: string | null; comment: string; decided_at: string | null } | null;
  actions: ("cancel" | "decide" | "rollback" | "promote")[];
  next_environment: string | null;
};
type Waiting = { id: string; deployment: Summary; mine: boolean };

const STATES: Record<State, [string, string]> = {
  validating: ["text-warn", "Checking"],
  awaiting_approval: ["text-warn", "Waiting for approval"],
  committing: ["text-warn", "Writing to Git"],
  syncing: ["text-warn", "Applying"],
  progressing: ["text-warn", "Releasing"],
  verifying: ["text-warn", "Final check"],
  rolling_back: ["text-bad", "Rolling back"],
  succeeded: ["text-good", "Succeeded"],
  failed: ["text-bad", "Failed"],
  rolled_back: ["text-bad", "Rolled back"],
  rollback_failed: ["text-bad", "Rollback failed"],
  rejected: ["text-bad", "Rejected"],
  cancelled: ["text-muted", "Cancelled"],
};
const GATES: Record<string, [string, string]> = {
  pass: ["text-good", "Passed"],
  fail: ["text-bad", "Failed"],
  running: ["text-warn", "Measuring"],
  unknown: ["text-warn", "No data"],
};
export const STRATEGIES: Record<string, string> = { canary: "Canary", bluegreen: "Blue-green", rolling: "Rolling", recreate: "Recreate" };

export function DeploymentState({ state }: { state: State }) {
  const [color, label] = STATES[state];
  return <span className={`${color} font-medium`}>{label}</span>;
}

export function DeploymentTable({ items }: { items: Summary[] }) {
  return (
    <Table head={["Deployment", "Environment", "Result", "Strategy", "Requested by", "Started"]}>
      {items.map((item) => (
        <tr key={item.id}>
          <td>
            <Link to={`/deployments/${item.id}`} className="link">{item.service}</Link>
            <div className="text-muted font-mono text-xs">{item.commit_sha.slice(0, 7)}{item.is_rollback && " · return to an earlier version"}</div>
          </td>
          <td>{item.environment}</td>
          <td>
            <DeploymentState state={item.state} />
            {item.known_good && <div className="text-muted text-sm">Current version</div>}
            {item.reason && <div className="text-muted max-w-xs text-sm break-words">{item.reason}</div>}
          </td>
          <td>{STRATEGIES[item.strategy]}</td>
          <td className="break-all">{item.requested_by}</td>
          <td className="whitespace-nowrap">{new Date(item.created_at).toLocaleString()}</td>
        </tr>
      ))}
    </Table>
  );
}

export function Deployments() {
  const [params, setParams] = useSearchParams();
  const active = params.get("show") === "active";
  const service = params.get("service");
  const approvals = useQuery({ queryKey: ["approvals"], queryFn: () => get<Waiting[]>("/approvals"), refetchInterval: 15_000 });
  const query = useInfiniteQuery({
    queryKey: ["deployments", active, service],
    queryFn: ({ pageParam }) => {
      const search = new URLSearchParams({ active: String(active) });
      if (service) search.set("service_id", service);
      if (pageParam) search.set("cursor", pageParam);
      return get<{ items: Summary[]; next_cursor: string | null }>(`/deployments?${search}`);
    },
    initialPageParam: "",
    getNextPageParam: (last) => last.next_cursor,
    refetchInterval: 10_000,
  });
  return (
    <>
      <Title>Deployments</Title>
      {(approvals.error || !!approvals.data?.length) && (
        <section aria-labelledby="approvals" className="mb-8">
          <h2 id="approvals" className="mb-3">Waiting for approval</h2>
          <Problem error={approvals.error} />
          <ul className="space-y-2">
            {approvals.data?.map(({ id, deployment, mine }) => (
              <li key={id}>
                <Link to={`/deployments/${deployment.id}`} className="link">{deployment.service} to {deployment.environment}</Link>, requested by{" "}
                {mine ? "you. Someone else must decide" : deployment.requested_by}
              </li>
            ))}
          </ul>
        </section>
      )}
      <div className="mb-4 flex flex-wrap items-center gap-4">
        <label className="flex items-center gap-2">
          <input
            type="checkbox"
            checked={active}
            onChange={(event) => {
              const next = new URLSearchParams(params);
              if (event.target.checked) next.set("show", "active");
              else next.delete("show");
              setParams(next);
            }}
          />
          Only in progress
        </label>
        {service && <Link to="/deployments" className="link">Show all services</Link>}
      </div>
      <Loaded query={query}>
        {({ pages }) => {
          const items = pages.flatMap((page) => page.items);
          if (!items.length) return <Empty>{active ? "Nothing is being deployed." : "Nothing has been deployed yet. Open a service's environment to start."}</Empty>;
          return (
            <>
              <DeploymentTable items={items} />
              {query.hasNextPage && (
                <button className="button mt-4" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show older deployments</button>
              )}
            </>
          );
        }}
      </Loaded>
      <Delivery />
      <GoldenPath />
      <RiskModel />
      <ApiUse />
    </>
  );
}

export function DeploymentDetails() {
  const { id = "" } = useParams();
  const query = useQuery({
    queryKey: ["deployment", id],
    queryFn: () => get<Detail>(`/deployments/${id}`),
    refetchInterval: (q) => (q.state.data?.finished_at ? 30_000 : 3_000),
  });
  return (
    <Loaded query={query}>
      {(item) => (
        <>
          <Title>{item.service} to {item.environment}</Title>
          <p className="mb-2" role="status">
            <DeploymentState state={item.state} />
            {item.observation && !item.finished_at && ` · ${item.observation}`}
          </p>
          {item.reason && <p className="border-bad mb-4 max-w-prose border-l-4 py-1 pl-3 break-words">{item.reason}</p>}
          <Actions key={item.state} item={item} />
          <dl className="[&_dt]:text-muted mt-6 grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
            <dt>Service</dt><dd><Link to={`/services/${item.service_id}/environments/${item.environment}`} className="link">What is running now</Link></dd>
            <dt>Commit</dt><dd className="font-mono text-sm">{item.commit_sha}</dd>
            <dt>Image</dt><dd className="font-mono text-sm break-all">{item.image}</dd>
            <dt>Strategy</dt><dd>{STRATEGIES[item.strategy]}</dd>
            <dt>Settings</dt><dd>{item.config_version ? `Version ${item.config_version}` : "Defaults"}</dd>
            <dt>Requested by</dt><dd>{item.requested_by}{item.note && `: ${item.note}`}</dd>
            {item.override_reason && <><dt>Exception</dt><dd>{item.override_reason}</dd></>}
            {item.approval?.decided_by && (
              <><dt>{item.approval.decision === "approved" ? "Approved by" : "Rejected by"}</dt><dd>{item.approval.decided_by}{item.approval.comment && `: ${item.approval.comment}`}</dd></>
            )}
            {item.url && <><dt>Address</dt><dd><a href={item.url} className="link">{item.url}</a></dd></>}
          </dl>
          {item.gates.length > 0 && (
            <section className="mt-8">
              <h2 className="mb-3">Checks</h2>
              <Table head={["When", "Check", "Result", "Measured", "Limit"]}>
                {item.gates.map((gate, i) => (
                  <tr key={i}>
                    <td>{gate.stage}</td>
                    <td>{gate.name}</td>
                    <td className={(GATES[gate.result] ?? GATES.unknown!)[0]}>{(GATES[gate.result] ?? GATES.unknown!)[1]}</td>
                    <td>{gate.value ?? "–"}</td>
                    <td>{gate.limit ?? "–"}</td>
                  </tr>
                ))}
              </Table>
            </section>
          )}
          <section className="mt-8">
            <h2 className="mb-3">History</h2>
            <Table head={["Time", "State", "What happened"]}>
              {item.events.map((event, i) => (
                <tr key={i}>
                  <td className="whitespace-nowrap">{new Date(event.at).toLocaleTimeString()}</td>
                  <td><DeploymentState state={event.state} /></td>
                  <td className="break-words">{event.message}</td>
                </tr>
              ))}
            </Table>
          </section>
          <Risk id={item.id} />
        </>
      )}
    </Loaded>
  );
}

const INPUTS: Record<string, string> = {
  changed_files: "changed files", changed_lines: "changed lines", dependency_changes: "changed dependencies", failure_rate: "earlier failures here",
  rollback_rate: "earlier rollbacks here", build_seconds: "build time", memory_share: "memory in use",
};

/** An estimate beside the release. If it is off, late or broken, this page is the same without it. */
function Risk({ id }: { id: string }) {
  const { data } = useQuery({
    queryKey: ["risk", id], retry: false, refetchInterval: (q) => (q.state.data?.level || q.state.data?.missing.length ? false : 30_000),
    queryFn: () => get<{ enabled: boolean; level: string | null; probability: number | null; missing: string[]; trained_on: string }>(`/deployments/${id}/risk`),
  });
  if (!data?.enabled || (!data.level && !data.missing.length)) return null;
  return (
    <section className="mt-8 max-w-prose">
      <h2 className="mb-3">Estimated risk (experiment)</h2>
      {data.level
        ? <p>{data.level[0]!.toUpperCase() + data.level.slice(1)}, {Math.round((data.probability ?? 0) * 100)}% sure</p>
        : <p>Not estimated. Not known: {data.missing.map((name) => INPUTS[name] ?? name).join(", ")}.</p>}
      <p className="text-muted mt-1">
        {data.trained_on === "synthetic" && "The model learned from made-up releases, so this says little about real ones. "}
        No decision uses it.
      </p>
    </section>
  );
}

function Actions({ item }: { item: Detail }) {
  const navigate = useNavigate();
  const [undoing, setUndoing] = useState(false);
  const submit = useSubmit<Summary>([["deployment", item.id], ["deployments"], ["approvals"]], (next) => {
    if (next.id !== item.id) void navigate(`/deployments/${next.id}`);
  });
  const post = (path: string, body?: unknown) => submit.mutate({ path, method: "POST", body });
  const may = (action: Detail["actions"][number]) => item.actions.includes(action);
  const decide = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const button = (event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement;
    const comment = new FormData(event.currentTarget).get("comment");
    post(`/approvals/${item.approval!.id}/decision`, { decision: button.value, comment });
  };
  const budget = submit.error instanceof ApiError && submit.error.code.startsWith("error_budget");
  const except = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    post(`/deployments/${item.id}/promote`, { override_reason: new FormData(event.currentTarget).get("reason") });
  };
  const undo = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    post(`/deployments/${item.id}/rollback`, { reason: new FormData(event.currentTarget).get("reason") });
  };
  return (
    <div className="space-y-4">
      {may("decide") && (
        <form onSubmit={decide} className="max-w-lg space-y-3">
          <Field label="Comment">{(id) => <input id={id} name="comment" className="field" maxLength={500} />}</Field>
          <div className="flex gap-3">
            <button className="button primary" value="approved" disabled={submit.isPending}>Approve</button>
            <button className="button" value="rejected" disabled={submit.isPending}>Reject</button>
          </div>
        </form>
      )}
      {undoing ? (
        <form onSubmit={undo} className="max-w-lg space-y-3">
          <Field label="Why?">{(id) => <input id={id} name="reason" className="field" required minLength={3} maxLength={500} />}</Field>
          <div className="flex gap-3">
            <button className="button primary" disabled={submit.isPending}>Return to the version before</button>
            <button type="button" className="button" onClick={() => setUndoing(false)}>Keep this one</button>
          </div>
        </form>
      ) : (
        <div className="flex flex-wrap gap-3 empty:hidden">
          {may("promote") && !budget && <button className="button primary" disabled={submit.isPending} onClick={() => post(`/deployments/${item.id}/promote`, {})}>Deploy this image to {item.next_environment}</button>}
          {may("rollback") && <button className="button" onClick={() => setUndoing(true)}>{item.finished_at ? "Roll back" : "Stop and roll back"}</button>}
          {may("cancel") && <button className="button" disabled={submit.isPending} onClick={() => post(`/deployments/${item.id}/cancel`)}>Cancel request</button>}
        </div>
      )}
      <Problem error={submit.error} />
      {budget && (
        <form onSubmit={except} className="max-w-lg space-y-3">
          <Field label="Reason for an exception" hint="Only a site reliability engineer can allow one. It is recorded in the audit log.">
            {(id, hint) => <input id={id} aria-describedby={hint} name="reason" className="field" required minLength={3} maxLength={500} />}
          </Field>
          <button className="button" disabled={submit.isPending}>Deploy to {item.next_environment} anyway</button>
        </form>
      )}
    </div>
  );
}
