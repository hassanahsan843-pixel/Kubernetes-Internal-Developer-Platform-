import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router";
import { Loaded, Title } from "../components/ui";
import { get } from "../lib/api";

const PENDING = [
  "Healthy applications", "Deployments in progress", "Failed deployments", "Running pipelines",
  "SLO violations", "Cluster capacity", "Recent incidents",
];

export function Dashboard() {
  const query = useQuery({
    queryKey: ["dashboard"],
    queryFn: () => get<{ applications: Record<string, number> }>("/dashboard"),
  });
  return (
    <>
      <Title>Overview</Title>
      <Loaded query={query}>
        {({ applications: counts }) => {
          const total = Object.values(counts).reduce((sum, n) => sum + n, 0);
          return (
            <>
              <p className="text-lg">
                <Link to="/applications" className="link">
                  {total} registered {total === 1 ? "application" : "applications"}
                </Link>
                {total > 0 && `: ${counts.active ?? 0} active`}
                {counts.registering ? `, ${counts.registering} still registering` : ""}
                {counts.retired ? `, ${counts.retired} retired` : ""}
              </p>
              <h2 className="mt-10 mb-2">Not measured yet</h2>
              <p className="text-muted mb-3 max-w-prose">
                The platform has no data for these, so it cannot say whether they are fine.
              </p>
              <ul className="divide-line border-line max-w-md divide-y border-y">
                {PENDING.map((name) => (
                  <li key={name} className="flex justify-between py-2">
                    {name}<span className="text-muted">Unknown</span>
                  </li>
                ))}
              </ul>
            </>
          );
        }}
      </Loaded>
    </>
  );
}
