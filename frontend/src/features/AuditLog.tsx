import { useInfiniteQuery, useMutation } from "@tanstack/react-query";
import { Empty, Loaded, Problem, Table, Title } from "../components/ui";
import { get } from "../lib/api";

type Entry = {
  seq: number;
  created_at: string;
  actor: string;
  action: string;
  target_type: string;
  target_id: string;
  before: unknown;
  after: unknown;
  correlation_id: string;
};
type Chain = { valid: boolean; broken_at: number | null; entries: number };

export function AuditLog() {
  const query = useInfiniteQuery({
    queryKey: ["audit"],
    queryFn: ({ pageParam }) =>
      get<{ items: Entry[]; next_cursor: number | null }>(`/audit-logs${pageParam ? `?cursor=${pageParam}` : ""}`),
    initialPageParam: 0,
    getNextPageParam: (last) => last.next_cursor,
  });
  const check = useMutation({ mutationFn: () => get<Chain>("/audit-logs/verification") });
  return (
    <>
      <Title action={<button className="button" disabled={check.isPending} onClick={() => check.mutate()}>{check.isPending ? "Checking…" : "Check for tampering"}</button>}>
        Audit log
      </Title>
      <div aria-live="polite" className="mb-5">
        <Problem error={check.error} />
        {check.data && !check.isPending &&
          (check.data.valid ? (
            <p className="border-good text-good border-l-4 py-1 pl-3">
              All {check.data.entries} entries are linked correctly. No change was found.
            </p>
          ) : (
            <p className="border-bad text-bad border-l-4 py-1 pl-3">
              Entry {check.data.broken_at} was changed, or an entry before it was removed. Treat the log as compromised.
            </p>
          ))}
      </div>
      <Loaded query={query}>
        {({ pages }) => {
          const entries = pages.flatMap((page) => page.items);
          if (!entries.length) return <Empty>Nothing has been recorded yet.</Empty>;
          return (
            <>
              <Table head={["Time", "Who", "Action", "Target", "Details"]}>
                {entries.map((entry) => (
                  <tr key={entry.seq}>
                    <td className="whitespace-nowrap">{new Date(entry.created_at).toLocaleString()}</td>
                    <td>{entry.actor}</td>
                    <td className="font-mono text-sm">{entry.action}</td>
                    <td>{entry.target_type}<div className="text-muted font-mono text-xs">{entry.target_id}</div></td>
                    <td>
                      <details>
                        <summary className="link cursor-pointer" aria-label={`Details of entry ${entry.seq}`}>Show</summary>
                        <pre className="mt-2 max-w-sm overflow-x-auto text-xs">
                          {JSON.stringify({ before: entry.before, after: entry.after, reference: entry.correlation_id }, null, 2)}
                        </pre>
                      </details>
                    </td>
                  </tr>
                ))}
              </Table>
              {query.hasNextPage && (
                <button className="button mt-4" disabled={query.isFetchingNextPage} onClick={() => void query.fetchNextPage()}>Show older entries</button>
              )}
            </>
          );
        }}
      </Loaded>
    </>
  );
}
