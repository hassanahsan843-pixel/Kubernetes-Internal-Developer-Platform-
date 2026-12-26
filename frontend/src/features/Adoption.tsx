import { useQuery } from "@tanstack/react-query";
import { Empty, Loaded, Table } from "../components/ui";
import { get } from "../lib/api";
import { span } from "./Delivery";

type Path = {
  days: number; started: number; created: number; failed: number; released: number; production: number;
  first_release_median: number | null; first_release_p90: number | null; first_production_median: number | null;
  templates: { template: string; services: number; newest: number }[]; without_template: number;
};
type Calls = { known: boolean; days: number; items: { method: string; route: string; requests: number; failed: number }[] };
export type Quality = {
  enabled: boolean; trained_on: string; model_version: string; outcomes: Record<string, number>; enough: boolean; needed: number; needed_each: number;
  judged: number; right: number; right_without_model: number; high: number; high_found: number; calibration_error: number | null;
  drift: { input: string; index: number; changed: boolean }[]; overrides: { releases: number; went_wrong: number };
};

const TERMS = "[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]";
const of = (part: number, all: number) => `${part} of ${all}${all ? ` (${Math.round((part / all) * 100)}%)` : ""}`;

/** From a template to production, and which templates are in use. */
export function GoldenPath() {
  const query = useQuery({ queryKey: ["golden-path"], queryFn: () => get<Path>("/analytics/golden-path?days=90") });
  return (
    <section aria-labelledby="path" className="mt-10">
      <h2 id="path" className="mb-3">From a template to production</h2>
      <Loaded query={query}>
        {(seen) => (
          <div className="space-y-6">
            {seen.started === 0 ? <Empty>No service was started from a template in the last {seen.days} days.</Empty> : (
              <dl className={TERMS}>
                <dt>Services started in the last {seen.days} days</dt><dd>{seen.started}{seen.failed > 0 && <span className="text-warn">, {seen.failed} could not be created</span>}</dd>
                <dt>Released somewhere until now</dt><dd>{of(seen.released, seen.started)}</dd>
                <dt>Reached production until now</dt><dd>{of(seen.production, seen.started)}</dd>
                <dt>From the start to the first release</dt><dd>{span(seen.first_release_median)}{seen.first_release_median !== null && ` for half of those released, ${span(seen.first_release_p90)} for 9 of 10`}</dd>
                <dt>From the start to production</dt><dd>{span(seen.first_production_median)}{seen.first_production_median !== null && " for half of those that got there"}</dd>
              </dl>
            )}
            <Table head={["Template", "Services", "With the newest version"]}>
              {seen.templates.map((one) => (
                <tr key={one.template}><td>{one.template}</td><td className="tabular-nums">{one.services}</td><td className="tabular-nums">{one.services ? of(one.newest, one.services) : "–"}</td></tr>
              ))}
              {seen.without_template > 0 && <tr><td className="text-muted">None</td><td className="tabular-nums">{seen.without_template}</td><td>–</td></tr>}
            </Table>
          </div>
        )}
      </Loaded>
    </section>
  );
}

export function ApiUse() {
  const query = useQuery({ queryKey: ["api-usage"], queryFn: () => get<Calls>("/analytics/api-usage") });
  return (
    <details className="mt-10">
      <summary className="cursor-pointer font-medium">What of the platform's interface is used</summary>
      <div className="mt-3">
        <Loaded query={query}>
          {({ known, days, items }) => !known ? <p role="status" className="border-warn text-warn max-w-prose border-l-4 py-1 pl-3">The monitoring does not answer, so this is not known now.</p> : items.length === 0 ? <Empty>Nothing was counted yet.</Empty> : (
            <Table head={["Address", `Requests in ${days} days`, "Failed"]}>
              {items.map((one) => (
                <tr key={one.method + one.route}><td><code>{one.method} {one.route}</code></td><td className="tabular-nums">{one.requests.toLocaleString()}</td><td className={`tabular-nums ${one.failed ? "text-bad" : ""}`}>{one.failed}</td></tr>
              ))}
            </Table>
          )}
        </Loaded>
      </div>
    </details>
  );
}

/** Whether anybody should believe the risk estimates. Hidden while they are switched off. */
export function RiskModel() {
  const query = useQuery({ queryKey: ["risk-model"], queryFn: () => get<Quality>("/analytics/risk-model") });
  if (query.data && !query.data.enabled) return null;
  return (
    <section aria-labelledby="risk-model" className="mt-10">
      <h2 id="risk-model" className="mb-3">How good the risk estimates are</h2>
      <Loaded query={query}>
        {(seen) => {
          const known = Object.values(seen.outcomes).reduce((sum, one) => sum + one, 0);
          const changed = seen.drift.filter((one) => one.changed);
          return (
            <div className="space-y-4">
              <p className="max-w-prose">The estimates are advice, and no release depends on them. The model learned from {seen.trained_on === "synthetic" ? "invented releases, so it knows nothing about yours yet" : seen.trained_on}.</p>
              {!seen.enough && <p role="status" className="border-warn text-warn max-w-prose border-l-4 py-1 pl-3">Too little has happened to train or judge a model: {known} releases with a known end of the {seen.needed} it takes, with at least {seen.needed_each} each of low, medium and high.</p>}
              <dl className={TERMS}>
                <dt>Known ends</dt><dd>{known === 0 ? "None yet" : ["low", "medium", "high"].map((name) => `${seen.outcomes[name] ?? 0} ${name}`).join(", ")}</dd>
                {seen.judged > 0 && <>
                  <dt>Right</dt><dd>{of(seen.right, seen.judged)}. Always saying what happens most often is right for {seen.right_without_model}.</dd>
                  <dt>Bad releases it warned about</dt><dd>{seen.high ? of(seen.high_found, seen.high) : "There was none"}</dd>
                  <dt>Average error of its percentages</dt><dd>{seen.calibration_error === null ? "–" : `${Math.round(seen.calibration_error * 100)} points`}</dd>
                </>}
                <dt>Let through by a person against a check</dt><dd>{seen.overrides.releases === 0 ? "None" : `${seen.overrides.releases}, of which ${seen.overrides.went_wrong} went wrong`}</dd>
                <dt>Unlike what it learned from</dt><dd>{seen.drift.length === 0 ? "Too few releases to say" : changed.length === 0 ? "Nothing" : changed.map((one) => one.input.replaceAll("_", " ")).join(", ")}</dd>
              </dl>
            </div>
          );
        }}
      </Loaded>
    </section>
  );
}
