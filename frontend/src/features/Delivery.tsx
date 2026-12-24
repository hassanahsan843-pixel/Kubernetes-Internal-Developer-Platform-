import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { Empty, Loaded } from "../components/ui";
import { get } from "../lib/api";

type Dora = {
  days: number; changes: number; deployments: number; per_day: number; lead_median: number | null; lead_p90: number | null; failures: number;
  failure_rate: number | null; recovery_median: number | null; unrecovered: number; incidents: number; detect_median: number | null; repair_median: number | null;
};

export function span(seconds: number | null) {
  if (seconds === null) return "–";
  if (seconds < 60) return `${Math.round(seconds)} s`;
  if (seconds < 7200) return `${Math.round(seconds / 60)} min`;
  return seconds < 172_800 ? `${(seconds / 3600).toFixed(1)} hours` : `${(seconds / 86_400).toFixed(1)} days`;
}

/** How releases reach production: the four DORA numbers and how incidents went. */
export function Delivery() {
  const [days, setDays] = useState(30);
  const [tests, setTests] = useState(false);
  const query = useQuery({ queryKey: ["dora", days, tests], queryFn: () => get<Dora>(`/analytics/dora?days=${days}&include_tests=${tests}`) });
  return (
    <section aria-labelledby="delivery" className="mt-10">
      <h2 id="delivery" className="mb-3">Delivery to production</h2>
      <div className="mb-4 flex flex-wrap items-center gap-x-6 gap-y-2">
        <label className="flex items-center gap-2">
          Last
          <select className="field w-auto" value={days} onChange={(event) => setDays(Number(event.target.value))}>
            {[7, 30, 90].map((value) => <option key={value} value={value}>{value} days</option>)}
          </select>
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={tests} onChange={(event) => setTests(event.target.checked)} />
          Count tests and demonstrations
        </label>
      </div>
      <Loaded query={query}>
        {(seen) => seen.changes === 0 && seen.incidents === 0 ? <Empty>Nothing was released to production in this time.</Empty> : (
          <dl className="[&_dt]:text-muted grid gap-x-6 gap-y-2 sm:grid-cols-[max-content_1fr]">
            <dt>Releases that succeeded</dt><dd>{seen.deployments}, {seen.per_day >= 1 ? `${seen.per_day.toFixed(1)} a day` : seen.deployments ? `one every ${(1 / seen.per_day).toFixed(1)} days` : "none"}</dd>
            <dt>From merged commit to production</dt><dd>{span(seen.lead_median)} for half of them{seen.lead_p90 !== null && `, ${span(seen.lead_p90)} for 9 of 10`}</dd>
            <dt>Releases that caused trouble</dt><dd>{seen.failure_rate === null ? "–" : `${seen.failures} of ${seen.changes} (${Math.round(seen.failure_rate * 100)}%)`}</dd>
            <dt>Until such a release was repaired</dt><dd>{span(seen.recovery_median)}{seen.recovery_median !== null && " for half of them"}{seen.unrecovered > 0 && <span className="text-warn">, {seen.unrecovered} without a recorded repair</span>}</dd>
            <dt>Incidents</dt><dd>{seen.incidents}{seen.incidents > 0 && `, half noticed within ${span(seen.detect_median)} and over within ${span(seen.repair_median)}`}</dd>
          </dl>
        )}
      </Loaded>
    </section>
  );
}
