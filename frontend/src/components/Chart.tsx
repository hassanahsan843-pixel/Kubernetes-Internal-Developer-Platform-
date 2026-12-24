import { useState, type KeyboardEvent, type PointerEvent } from "react";

type Props = {
  title: string;
  times: number[]; // seconds
  values: (number | null)[];
  format: (value: number) => string;
  /** The scale never ends below this, so tiny values do not look like a mountain. */
  least: number;
  marks?: { at: number; label: string }[];
  bad?: boolean;
  period?: [number, number] | null;
  onPick: (index: number) => void;
};

/** The next round number, for the top of the scale. */
export function round(value: number) {
  const size = 10 ** Math.floor(Math.log10(value));
  return ([1, 2, 5, 10].find((step) => step * size >= value * 0.9999) ?? 10) * size;
}

/** A line that stops where nothing was measured. A gap must not look like a zero. */
export function line(values: (number | null)[], top: number) {
  let path = "";
  values.forEach((value, i) => {
    if (value === null) return;
    const x = (i / Math.max(1, values.length - 1)) * 1000;
    const y = 100 - (Math.min(value, top) / top) * 100;
    const starts = i === 0 || values[i - 1] === null;
    path += `${starts ? "M" : "L"}${x.toFixed(1)} ${y.toFixed(1)}`;
    if (starts) path += "h0"; // a lone point is drawn as a dot
  });
  return path;
}

export const clock = (seconds: number, long: boolean) =>
  new Date(seconds * 1000).toLocaleString([], long ? { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });

export function Chart({ title, times, values, format, least, marks = [], bad = false, period, onPick }: Props) {
  const [hover, setHover] = useState<number | null>(null);
  const first = times[0]!, last = times.at(-1)!, long = last - first > 86_400;
  const top = round(Math.max(least, ...values.map((value) => value ?? 0)));
  const measured = values.some((value) => value !== null);
  const share = (time: number) => Math.min(100, Math.max(0, ((time - first) / (last - first)) * 100));
  const latest = values.findLast((value) => value !== null);
  const at = hover ?? values.length - 1;
  const text = (i: number) => (values[i] == null ? "not measured" : format(values[i]!));

  function follow(event: PointerEvent<HTMLElement>) {
    const box = event.currentTarget.getBoundingClientRect();
    const x = box.width ? (event.clientX - box.left) / box.width : 0;
    setHover(Math.round(Math.min(1, Math.max(0, x)) * (values.length - 1)));
  }
  function move(event: KeyboardEvent) {
    const step = { ArrowLeft: -1, ArrowRight: 1, PageDown: -10, PageUp: 10 }[event.key];
    if (step) setHover(Math.min(values.length - 1, Math.max(0, at + step)));
    else if (event.key === "Enter" || event.key === " ") onPick(at);
    else return;
    event.preventDefault();
  }

  return (
    <figure>
      <figcaption className="mb-1 flex items-baseline justify-between gap-3">
        <span className="font-medium">{title}</span>
        <span className="text-muted text-sm">{latest == null ? "No data" : `${format(latest)} latest`}</span>
      </figcaption>
      <div className="flex gap-2">
        <div className="text-muted flex w-14 shrink-0 flex-col justify-between text-right text-xs tabular-nums" aria-hidden>
          <span>{format(top)}</span><span>{format(0)}</span>
        </div>
        <div
          role="slider" tabIndex={0} aria-label={`${title}. Press Enter to see what happened at this time`}
          aria-valuemin={0} aria-valuemax={values.length - 1} aria-valuenow={at} aria-valuetext={`${clock(times[at]!, long)}: ${text(at)}`}
          className="border-line relative h-32 min-w-0 grow cursor-crosshair touch-pan-y border-y"
          onPointerMove={follow} onPointerLeave={() => setHover(null)} onBlur={() => setHover(null)} onKeyDown={move}
          onClick={(event) => {
            const box = event.currentTarget.getBoundingClientRect();
            if (event.detail > 0 && box.width) onPick(Math.round(Math.min(1, Math.max(0, (event.clientX - box.left) / box.width)) * (values.length - 1)));
            else onPick(at);
          }}
        >
          {period && <div className="bg-line/60 absolute inset-y-0" style={{ left: `${share(period[0])}%`, right: `${100 - share(period[1])}%` }} />}
          <svg viewBox="0 0 1000 100" preserveAspectRatio="none" className={`absolute inset-0 size-full overflow-visible ${bad ? "text-bad" : "text-accent"}`} aria-hidden>
            <line x1="0" x2="1000" y1="50" y2="50" className="stroke-line" strokeWidth="1" vectorEffect="non-scaling-stroke" />
            <path d={line(values, top)} fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" vectorEffect="non-scaling-stroke" />
          </svg>
          {marks.map((mark) => <div key={`${mark.at}${mark.label}`} title={mark.label} className="border-muted absolute inset-y-0 border-l border-dashed" style={{ left: `${share(mark.at)}%` }} />)}
          {!measured && <p className="text-muted absolute inset-0 grid place-items-center text-sm">Nothing was measured in this period</p>}
          {hover !== null && (
            <>
              <div className="bg-control pointer-events-none absolute inset-y-0 w-px" style={{ left: `${share(times[hover]!)}%` }} />
              <div
                className="bg-surface border-line pointer-events-none absolute top-1 z-10 rounded border px-2 py-1 text-sm whitespace-nowrap shadow-sm"
                style={share(times[hover]!) > 50 ? { right: `${100 - share(times[hover]!) + 1}%` } : { left: `${share(times[hover]!) + 1}%` }}
              >
                <strong>{text(hover)}</strong> <span className="text-muted">{clock(times[hover]!, long)}</span>
              </div>
            </>
          )}
        </div>
      </div>
      <div className="text-muted mt-1 ml-16 flex justify-between text-xs" aria-hidden>
        <span>{clock(first, long)}</span><span>{clock(last, long)}</span>
      </div>
    </figure>
  );
}
