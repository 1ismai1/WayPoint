import { useEffect, useMemo, useRef, useState } from "react";
import type { Job } from "../types";
import { statusName } from "../utils/labels";

interface JobSearchProps {
  jobs: Job[];
  onOpenJob: (jobId: number) => void;
}

const MAX_RESULTS = 30;

function Highlight({ text, terms }: { text: string; terms: string[] }) {
  if (!terms.length || !text) return <>{text}</>;
  const escaped = terms.map((t) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  const parts = text.split(new RegExp(`(${escaped.join("|")})`, "ig"));
  return (
    <>
      {parts.map((p, i) =>
        terms.some((t) => t.toLowerCase() === p.toLowerCase()) ? (
          <mark key={i} className="bg-transparent text-[var(--wp-brand)] font-semibold">
            {p}
          </mark>
        ) : (
          <span key={i}>{p}</span>
        ),
      )}
    </>
  );
}

export function JobSearch({ jobs, onOpenJob }: JobSearchProps) {
  const [query, setQuery] = useState("");
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const rootRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const terms = useMemo(() => query.toLowerCase().split(/\s+/).filter(Boolean), [query]);

  const { results, total } = useMemo(() => {
    if (!terms.length) return { results: [] as Job[], total: 0 };
    const hits = jobs.filter((j) => {
      const hay = `${j.company} ${j.title} ${j.location ?? ""} ${statusName(j.status)}`.toLowerCase();
      return terms.every((t) => hay.includes(t));
    });
    hits.sort((a, b) => {
      const ac = a.company.toLowerCase().startsWith(terms[0]) ? 0 : 1;
      const bc = b.company.toLowerCase().startsWith(terms[0]) ? 0 : 1;
      return ac - bc || (b.fit_score ?? -1) - (a.fit_score ?? -1);
    });
    return { results: hits.slice(0, MAX_RESULTS), total: hits.length };
  }, [jobs, terms]);

  useEffect(() => setActive(0), [query]);

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "/" && !/INPUT|TEXTAREA|SELECT/.test((e.target as HTMLElement).tagName)) {
        e.preventDefault();
        inputRef.current?.focus();
      }
    };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  const pick = (job: Job) => {
    onOpenJob(job.id);
    setOpen(false);
    setQuery("");
    inputRef.current?.blur();
  };

  const onKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActive((a) => Math.min(a + 1, results.length - 1));
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActive((a) => Math.max(a - 1, 0));
    } else if (e.key === "Enter" && results[active]) {
      pick(results[active]);
    } else if (e.key === "Escape") {
      setOpen(false);
      inputRef.current?.blur();
    }
  };

  return (
    <div ref={rootRef} className="relative w-full sm:w-72">
      <input
        ref={inputRef}
        type="search"
        value={query}
        onChange={(e) => {
          setQuery(e.target.value);
          setOpen(true);
        }}
        onFocus={() => setOpen(true)}
        onKeyDown={onKeyDown}
        placeholder={`Search ${jobs.length} jobs  ( / )`}
        aria-label="Search jobs by company, title, location or status"
        className="w-full px-3.5 py-2 rounded-full border border-[var(--wp-border)] bg-transparent text-xs text-[var(--wp-ink)] placeholder:text-[var(--wp-muted)] outline-none focus:border-[var(--wp-brand)]"
      />
      {open && terms.length > 0 && (
        <div
          role="listbox"
          className="absolute right-0 top-full mt-2 z-40 w-[min(30rem,92vw)] max-h-[60vh] overflow-y-auto rounded-[var(--wp-r-lg)] border border-[var(--wp-border)] bg-[var(--wp-surface)] p-1.5"
        >
          {results.length === 0 ? (
            <div className="px-3 py-4 text-xs text-[var(--wp-muted)]">No matches</div>
          ) : (
            <>
              {results.map((j, i) => (
                <button
                  key={j.id}
                  type="button"
                  role="option"
                  aria-selected={i === active}
                  onMouseEnter={() => setActive(i)}
                  onClick={() => pick(j)}
                  className={`w-full text-left px-3 py-2 rounded-[var(--wp-r-md)] cursor-pointer ${
                    i === active ? "bg-[var(--wp-stone)]" : ""
                  }`}
                >
                  <div className="flex items-center justify-between gap-3">
                    <span className="text-sm font-semibold text-[var(--wp-ink)] truncate">
                      <Highlight text={j.company} terms={terms} />
                    </span>
                    <span className="text-[11px] text-[var(--wp-muted)] shrink-0">
                      {statusName(j.status)}
                      {j.fit_score != null ? ` · ${j.fit_score}` : ""}
                    </span>
                  </div>
                  <div className="text-xs text-[var(--wp-smoke)] truncate">
                    <Highlight text={j.title} terms={terms} />
                    {j.location ? " · " : ""}
                    <Highlight text={j.location ?? ""} terms={terms} />
                  </div>
                </button>
              ))}
              {total > results.length && (
                <div className="px-3 py-2 text-[11px] text-[var(--wp-muted)]">
                  Showing {results.length} of {total}. Keep typing to narrow.
                </div>
              )}
            </>
          )}
        </div>
      )}
    </div>
  );
}
