import type { UseQueryResult } from "@tanstack/react-query";
import { useEffect, useId, useState, type ReactNode } from "react";
import { ApiError } from "../lib/api";

export function Problem({ error }: { error: unknown }) {
  if (!error) return null;
  const known = error instanceof ApiError;
  return (
    <div role="alert" className="border-bad text-bad border-l-4 py-1 pl-3">
      <p>{known ? error.message : "Something went wrong."}</p>
      {known && error.correlationId && (
        <p className="text-muted text-sm">
          Reference <span className="font-mono">{error.correlationId}</span>
        </p>
      )}
    </div>
  );
}

function useNow() {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 10_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** Shows loading, error and stale states. Old data is never presented as current. */
export function Loaded<T>({ query, children }: { query: UseQueryResult<T>; children: (data: T) => ReactNode }) {
  const now = useNow();
  if (query.data === undefined) {
    if (!query.error) return <p role="status" className="text-muted py-6">Loading…</p>;
    return (
      <div className="space-y-3 py-4">
        <Problem error={query.error} />
        <button className="button" onClick={() => void query.refetch()}>Try again</button>
      </div>
    );
  }
  const minutes = Math.floor((now - query.dataUpdatedAt) / 60_000);
  return (
    <>
      {query.isError && (
        <p role="status" className="border-warn text-warn mb-4 border-l-4 py-1 pl-3">
          Could not refresh. This was last updated{" "}
          {minutes < 1 ? "less than a minute" : `${minutes} min`} ago and may be out of date.
        </p>
      )}
      {children(query.data)}
    </>
  );
}

export function Title({ children, action }: { children: ReactNode; action?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-center justify-between gap-3">
      <h1>{children}</h1>
      {action}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="text-muted border-line border-y py-8">{children}</p>;
}

export function Table({ head, children }: { head: string[]; children: ReactNode }) {
  return (
    <div className="border-line overflow-x-auto border-y" tabIndex={0} role="region" aria-label="Table">
      <table className="w-full text-left">
        <thead className="text-muted text-sm">
          <tr>{head.map((name) => <th key={name} className="py-2 pr-6 font-medium">{name}</th>)}</tr>
        </thead>
        <tbody className="divide-line border-line divide-y border-t [&_td]:py-2.5 [&_td]:pr-6 [&_td]:align-top">
          {children}
        </tbody>
      </table>
    </div>
  );
}

export function Field(props: { label: string; hint?: string; children: (id: string, hint?: string) => ReactNode }) {
  const id = useId();
  return (
    <div>
      <label htmlFor={id} className="mb-1 block font-medium">{props.label}</label>
      {props.children(id, props.hint && `${id}-hint`)}
      {props.hint && <p id={`${id}-hint`} className="text-muted mt-1 text-sm">{props.hint}</p>}
    </div>
  );
}

const STATUS = {
  registering: ["text-warn", "Registering"],
  active: ["text-good", "Active"],
  retired: ["text-muted", "Retired"],
} as const;

export function Status({ value }: { value: keyof typeof STATUS }) {
  const [color, label] = STATUS[value];
  return <span className={`${color} font-medium`}>{label}</span>;
}

export const SLUG = {
  pattern: "[a-z][a-z0-9]*(-[a-z0-9]+)*",
  minLength: 2,
  maxLength: 40,
  title: "Lowercase letters, digits and single hyphens, starting with a letter",
  required: true,
  autoComplete: "off",
  spellCheck: false,
};
