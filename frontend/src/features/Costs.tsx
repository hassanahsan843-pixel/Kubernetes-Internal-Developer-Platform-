import { useQuery } from "@tanstack/react-query";
import { useState, type FormEvent } from "react";
import { Link } from "react-router";
import { Empty, Field, Loaded, Problem, Table, Title } from "../components/ui";
import { get, type Me } from "../lib/api";
import { can } from "../lib/session";
import { useSubmit } from "../lib/useSubmit";

const PRICES = {
  cpu_core_hour: "One processor core for an hour", memory_gib_hour: "1 GiB of memory for an hour",
  storage_gib_month: "1 GiB of storage for a month", sent_gib: "1 GiB sent",
} as const;
type Rates = Record<keyof typeof PRICES, string> & { currency: string; valid_from: string; set_by: string | null };
type Use = {
  service_id: string; service: string; team: string; environment: string; cpu_used: number; cpu_requested: number;
  memory_used: number; memory_requested: number; storage: number; received: number; sent: number; cost: number; unused: number; beyond: number;
};
type Resources = {
  days: number; hours: number; measured: number | null; rates: Rates; mixed_currencies: boolean; items: Use[];
  by_day: { day: string; cost: number; measured: number }[];
  teams: { team: string; cost: number; unused: number }[];
  forecast: { expected: number; low: number | null; high: number | null; days: number } | null;
};
type Quotas = { known: boolean; items: { service_id: string; service: string; environment: string; resource: string; used: number; limit: number }[] };
type Advice = {
  id: string; service_id: string; service: string; environment: string; rule: string; evidence: string; suggestion: string;
  status: "open" | "accepted" | "dismissed" | "outdated"; decided_by: string | null; comment: string; config_version: number | null; can_accept: boolean; can_dismiss: boolean;
};

const LIMITS: Record<string, [string, (value: number) => string]> = {
  pods: ["Pods", String],
  "requests.cpu": ["Reserved processor", (value) => `${number(value)} cores`],
  "requests.memory": ["Reserved memory", (value) => `${number(value / 2 ** 20)} MiB`],
  "limits.memory": ["Memory at most", (value) => `${number(value / 2 ** 20)} MiB`],
};
const number = (value: number) => (value === 0 ? "0" : value < 0.01 ? "< 0.01" : value.toLocaleString([], { maximumFractionDigits: value < 10 ? 2 : 0 }));

/** Amounts far below a cent still show, because one small service costs very little. */
export function money(value: number, currency: string): string {
  const digits = value !== 0 && value < 1 ? 4 : 2;
  if (value > 0 && value < 0.0001) return `under ${money(0.0001, currency)}`;
  return value.toLocaleString("en", { style: "currency", currency, minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export function Costs({ me }: { me: Me }) {
  const [days, setDays] = useState(7);
  const query = useQuery({ queryKey: ["resources", String(days)], queryFn: () => get<Resources>(`/analytics/resources?days=${days}`), refetchInterval: 300_000 });
  return (
    <>
      <Title>Resources and cost</Title>
      <Recommendations />
      <section className="mt-10" aria-labelledby="use">
        <h2 id="use" className="mb-3">Use and estimated cost</h2>
        <label className="mb-4 flex items-center gap-2">
          Last
          <select className="field w-auto" value={days} onChange={(event) => setDays(Number(event.target.value))}>
            {[1, 7, 30, 90].map((value) => <option key={value} value={value}>{value === 1 ? "24 hours" : `${value} days`}</option>)}
          </select>
        </label>
        <Loaded query={query}>{(data) => (data.items.length === 0 ? <Empty>Nothing was measured in this time. Numbers arrive after each full hour.</Empty> : <Amounts data={data} />)}</Loaded>
      </section>
      <QuotaTable />
      {query.data && <Prices rates={query.data.rates} change={can(me, "infrastructure.approve")} />}
    </>
  );
}

function Amounts({ data }: { data: Resources }) {
  const { currency } = data.rates;
  const total = data.items.reduce((sum, item) => sum + item.cost, 0);
  const unused = data.items.reduce((sum, item) => sum + item.unused, 0);
  const { forecast } = data;
  const highest = Math.max(...data.by_day.map((day) => day.cost));
  return (
    <div className="space-y-6">
      <p className="max-w-prose">
        <span className="text-xl font-semibold tabular-nums">{money(total, currency)}</span> as an estimate, not a bill. Each hour counts what was reserved or what was used, whichever is more.
        {unused > 0 && total > 0 && ` ${money(unused, currency)} of it (${Math.round((unused / total) * 100)}%) was reserved and never used.`}
      </p>
      <p className="max-w-prose">
        {forecast ? <>
          If it goes on like the last week, the next 30 days cost about <span className="font-medium tabular-nums">{money(forecast.expected, currency)}</span>
          {forecast.low !== null && forecast.high !== null && `, between ${money(forecast.low, currency)} and ${money(forecast.high, currency)} going by single weeks`}. Made from {forecast.days} well measured days.
        </> : <span className="text-muted">What the next month costs can be said after seven days that were measured well and have one currency.</span>}
      </p>
      {data.measured !== null && data.measured < 0.95 && (
        <p role="status" className="border-warn text-warn max-w-prose border-l-4 py-1 pl-3">
          Only {Math.round(data.measured * 100)}% of this time was measured, so the real use was higher.
        </p>
      )}
      {data.mixed_currencies && <p role="alert" className="text-bad">The currency changed during this time, so the sums mix two currencies. Choose a shorter time.</p>}
      <Table head={["Service", "Processor, core-hours", "Memory, GiB-hours", "Storage, GiB-hours", "Received and sent, GiB", "Estimate", "Reserved, never used"]}>
        {data.items.map((item) => (
          <tr key={item.service_id + item.environment}>
            <td><Link className="link" to={`/services/${item.service_id}/environments/${item.environment}`}>{item.service}</Link><div className="text-muted text-sm">{item.environment}, {item.team}</div></td>
            <Pair used={item.cpu_used} reserved={item.cpu_requested} />
            <Pair used={item.memory_used} reserved={item.memory_requested} />
            <td className="tabular-nums">{number(item.storage)}</td>
            <td className="tabular-nums">{number(item.received)} / {number(item.sent)}</td>
            <td className="tabular-nums">{money(item.cost, currency)}</td>
            <td className="tabular-nums">{money(item.unused, currency)}{item.beyond > 0 && <div className="text-muted text-sm">{money(item.beyond, currency)} used beyond</div>}</td>
          </tr>
        ))}
      </Table>
      {data.teams.length > 1 && (
        <div>
          <h3 className="mb-2">By team</h3>
          <Table head={["Team", "Estimate", "Share", "Reserved, never used"]}>
            {data.teams.map((team) => (
              <tr key={team.team}>
                <td>{team.team}</td>
                <td className="tabular-nums">{money(team.cost, currency)}</td>
                <td className="tabular-nums">{total ? Math.round((team.cost / total) * 100) : 0}%</td>
                <td className="tabular-nums">{money(team.unused, currency)}</td>
              </tr>
            ))}
          </Table>
        </div>
      )}
      {data.by_day.length > 1 && (
        <div>
          <h3 className="mb-2">Day by day (UTC)</h3>
          <Table head={["Day", "Estimate", "Measured"]}>
            {data.by_day.map((day) => (
              <tr key={day.day}>
                <td className="whitespace-nowrap">{day.day}</td>
                <td className="w-full">
                  <span className="flex items-center gap-3">
                    <span className="bg-accent h-2 rounded-r" style={{ width: `${highest ? (day.cost / highest) * 60 : 0}%` }} aria-hidden />
                    <span className="tabular-nums">{money(day.cost, currency)}</span>
                  </span>
                </td>
                <td className={`tabular-nums ${day.measured < 0.95 ? "text-warn" : ""}`}>{Math.round(day.measured * 100)}%</td>
              </tr>
            ))}
          </Table>
        </div>
      )}
    </div>
  );
}

function Pair({ used, reserved }: { used: number; reserved: number }) {
  return <td className="tabular-nums">{number(used)} used<div className="text-muted text-sm">{number(reserved)} reserved</div></td>;
}

function Recommendations() {
  const [all, setAll] = useState(false);
  const query = useQuery({ queryKey: ["advice", String(all)], queryFn: () => get<Advice[]>(`/analytics/recommendations?show=${all ? "all" : "open"}`) });
  return (
    <section aria-labelledby="advice">
      <h2 id="advice" className="mb-3">Suggestions</h2>
      <label className="mb-3 flex items-center gap-2"><input type="checkbox" checked={all} onChange={(event) => setAll(event.target.checked)} />Include past ones</label>
      <Loaded query={query}>
        {(items) => items.length === 0 ? <Empty>{all ? "There has never been one." : "None now. Most of them need a week of measurements."}</Empty> : (
          <ul className="divide-line border-line divide-y border-y">{items.map((item) => <One key={item.id} item={item} />)}</ul>
        )}
      </Loaded>
    </section>
  );
}

function One({ item }: { item: Advice }) {
  const [comment, setComment] = useState<string | null>(null);
  const submit = useSubmit([["advice"]]);
  const place = `/services/${item.service_id}/environments/${item.environment}`;
  return (
    <li className="space-y-1 py-4">
      <p><Link className="link" to={place}>{item.service} in {item.environment}</Link></p>
      <p className="max-w-prose">{item.evidence} <span className="font-medium">{item.suggestion}</span></p>
      {item.status === "accepted" && <p className="text-sm">Accepted by {item.decided_by} as version {item.config_version} of the settings. It applies with the <Link className="link" to={place}>next release</Link>.</p>}
      {item.status === "dismissed" && <p className="text-muted text-sm">Turned down by {item.decided_by}: {item.comment}</p>}
      {item.status === "outdated" && <p className="text-muted text-sm">No longer applies</p>}
      <div className="flex flex-wrap items-end gap-3 pt-1">
        {comment === null ? (
          <>
            {item.can_accept && <button className="button primary" disabled={submit.isPending} onClick={() => submit.mutate({ path: `/analytics/recommendations/${item.id}/accept`, method: "POST" })}>Change the settings</button>}
            {item.can_dismiss && <button className="button" onClick={() => setComment("")}>Turn it down</button>}
          </>
        ) : (
          <form className="flex flex-wrap items-end gap-3" onSubmit={(event) => { event.preventDefault(); submit.mutate({ path: `/analytics/recommendations/${item.id}/dismiss`, method: "POST", body: { comment } }); }}>
            <Field label="Why not?">{(id) => <input id={id} className="field" required minLength={5} maxLength={500} value={comment} onChange={(event) => setComment(event.target.value)} />}</Field>
            <button className="button primary" disabled={submit.isPending}>Turn it down</button>
            <button type="button" className="button" onClick={() => setComment(null)}>Back</button>
          </form>
        )}
      </div>
      <Problem error={submit.error} />
    </li>
  );
}

function QuotaTable() {
  const query = useQuery({ queryKey: ["quotas"], queryFn: () => get<Quotas>("/analytics/quotas"), refetchInterval: 60_000 });
  return (
    <section className="mt-10" aria-labelledby="quotas">
      <h2 id="quotas" className="mb-3">Limits of each environment, now</h2>
      <Loaded query={query}>
        {({ known, items }) => !known ? <p role="status" className="border-warn text-warn max-w-prose border-l-4 py-1 pl-3">The cluster does not answer, so nobody knows how much is used now.</p> : items.length === 0 ? <Empty>No service has an environment yet.</Empty> : (
          <Table head={["Service", "Limit on", "Used", "Of", ""]}>
            {items.map((item) => {
              const [label, show] = LIMITS[item.resource] ?? [item.resource, number];
              const share = item.used / item.limit;
              return (
                <tr key={item.service_id + item.environment + item.resource}>
                  <td>{item.service}<div className="text-muted text-sm">{item.environment}</div></td>
                  <td>{label}</td>
                  <td className="tabular-nums">{show(item.used)}</td>
                  <td className="tabular-nums">{show(item.limit)}</td>
                  <td className={`tabular-nums ${share >= 0.9 ? "text-bad" : share >= 0.7 ? "text-warn" : ""}`}>{Math.round(share * 100)}%{share >= 0.9 && ", nearly full"}</td>
                </tr>
              );
            })}
          </Table>
        )}
      </Loaded>
    </section>
  );
}

function Prices({ rates, change }: { rates: Rates; change: boolean }) {
  const [saved, setSaved] = useState<Rates>();
  const submit = useSubmit<Rates>([["resources"]], setSaved);
  const send = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    submit.mutate({ path: "/analytics/rates", method: "POST", body: Object.fromEntries(new FormData(event.currentTarget)) });
  };
  return (
    <section className="mt-10" aria-labelledby="prices">
      <h2 id="prices" className="mb-3">Prices</h2>
      <p className="mb-4 max-w-prose">{rates.set_by ? `Set by ${rates.set_by}, since ${new Date(rates.valid_from).toLocaleString()}.` : "These are examples of a usual size. Nobody has set real ones yet."}</p>
      {!change ? (
        <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
          {Object.entries(PRICES).map(([name, label]) => <div key={name} className="contents"><dt>{label}</dt><dd className="tabular-nums">{Number(rates[name as keyof typeof PRICES])} {rates.currency}</dd></div>)}
        </dl>
      ) : (
        <form onSubmit={send} className="max-w-lg space-y-4">
          <Field label="Currency">{(id) => <input id={id} name="currency" className="field" required pattern="[A-Z]{3}" defaultValue={rates.currency} />}</Field>
          {Object.entries(PRICES).map(([name, label]) => (
            <Field key={name} label={label}>{(id) => <input id={id} name={name} type="number" className="field" required min={0} max={10000} step="0.000001" defaultValue={Number(rates[name as keyof typeof PRICES])} />}</Field>
          ))}
          <Problem error={submit.error} />
          {saved && <p role="status">Saved. The new prices apply from {new Date(saved.valid_from).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}. Everything before keeps its cost.</p>}
          <button className="button" disabled={submit.isPending}>Set new prices</button>
        </form>
      )}
    </section>
  );
}
