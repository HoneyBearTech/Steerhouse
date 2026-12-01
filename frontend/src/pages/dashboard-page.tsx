import * as React from "react";
import { Link } from "react-router-dom";

import { PageHeader } from "@/components/page-header";
import { RunList } from "@/components/run-row";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/context/auth-context";
import { api, ApiError, NO_RESPONSE, type Run, type Stats } from "@/lib/api";
import { asSentence } from "@/lib/utils";

const ACTIVE: Run["status"][] = ["queued", "running"];
const POLL_MS = 5000;
const FAILURE_DAYS = 7;
const DAY_MS = 24 * 60 * 60 * 1000;

/** A list that couldn't be read, as opposed to one still loading (null) or empty. */
const UNAVAILABLE = "unavailable";
type Loaded<T> = T | null | typeof UNAVAILABLE;

/** Failed and timed-out runs that ended within the last FAILURE_DAYS days. */
function lately(runs: Run[]): Run[] {
  const since = Date.now() - FAILURE_DAYS * DAY_MS;
  return runs.filter((run) => new Date(run.finished_at ?? run.created_at).getTime() >= since);
}

/** What the page says when runs can't be loaded: "couldn't be reached" only when no answer came back. */
function loadProblem(err: unknown): string {
  if (err instanceof ApiError && err.status === NO_RESPONSE) {
    return "The Steerhouse API couldn't be reached. Check that the backend is running, then reload the page.";
  }
  return `The runs couldn't be loaded.${err instanceof ApiError ? ` ${asSentence(err.message)}` : ""}`;
}

function plural(count: number, noun: string): string {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/** One line of live counts in place of the page's subtitle; warns when queued runs have no worker. */
function StatusLine({ stats }: { stats: Loaded<Stats> }) {
  if (stats === null) return <p>Loading counts…</p>;
  if (stats === UNAVAILABLE) return <p>The run counts couldn&apos;t be loaded.</p>;
  return (
    <>
      {/* Each phrase stays on one line, so a phone breaks the line between them. */}
      <p>
        <span className="whitespace-nowrap">
          {stats.running} running, {stats.queued} queued ·
        </span>{" "}
        <span className="whitespace-nowrap">
          last 24 hours: {stats.succeeded_24h} succeeded,{" "}
          <span className={stats.failed_24h > 0 ? "text-status-failed" : undefined}>{stats.failed_24h} failed</span> ·
        </span>{" "}
        <span className="whitespace-nowrap">{plural(stats.workers_online, "worker")} online</span>
      </p>
      {stats.queued > 0 && stats.workers_online === 0 && (
        <p className="text-status-failed">No worker is online, so queued runs won&apos;t start.</p>
      )}
    </>
  );
}

function RunSection({
  title,
  runs,
  empty,
  more,
}: {
  title: string;
  runs: Loaded<Run[]>;
  empty: string;
  more?: { to: string; label: string };
}) {
  const id = `section-${title.toLowerCase().replace(/\s+/g, "-")}`;
  return (
    <section aria-labelledby={id} className="flex flex-col gap-3">
      <div className="flex items-center justify-between gap-4">
        <h2 id={id} className="font-medium">
          {title}
        </h2>
        {more && (
          <Link to={more.to} className="text-sm text-primary hover:underline">
            {more.label}
          </Link>
        )}
      </div>
      {runs === null ? (
        <p className="text-sm text-muted-foreground">Loading…</p>
      ) : runs === UNAVAILABLE ? (
        <p className="rounded-md border border-dashed border-destructive/50 p-4 text-sm text-destructive">
          These runs couldn&apos;t be loaded.
        </p>
      ) : runs.length === 0 ? (
        <p className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground">{empty}</p>
      ) : (
        <RunList runs={runs} label={title} />
      )}
    </section>
  );
}

export function DashboardPage() {
  const { can } = useAuth();
  const [active, setActive] = React.useState<Loaded<Run[]>>(null);
  const [failures, setFailures] = React.useState<Loaded<Run[]>>(null);
  const [recent, setRecent] = React.useState<Loaded<Run[]>>(null);
  const [stats, setStats] = React.useState<Loaded<Stats>>(null);
  // The first reason a list couldn't be loaded; it stays up until the page is reloaded.
  const [problem, setProblem] = React.useState<string | null>(null);

  React.useEffect(() => {
    const failed = (set: (value: typeof UNAVAILABLE) => void) => (err: unknown) => {
      set(UNAVAILABLE);
      setProblem((current) => current ?? loadProblem(err));
    };
    api.listRuns({ status: ["failed", "timed_out"], limit: 5 }).then((runs) => setFailures(lately(runs)), failed(setFailures));
    api.listRuns({ limit: 8 }).then(setRecent, failed(setRecent));
  }, []);

  // What's running now and the counts, refreshed while the page is open.
  React.useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      const [runs, counts] = await Promise.allSettled([api.listRuns({ status: ACTIVE, limit: 20 }), api.getStats()]);
      if (!alive) return;
      // On a failed poll keep the last answer while retrying; with none yet, say it couldn't be loaded.
      if (runs.status === "fulfilled") {
        setActive(runs.value);
      } else {
        const err: unknown = runs.reason;
        setProblem((current) => current ?? loadProblem(err));
        setActive((current) => current ?? UNAVAILABLE);
      }
      if (counts.status === "fulfilled") setStats(counts.value);
      else setStats((current) => current ?? UNAVAILABLE);
      timer = setTimeout(load, POLL_MS);
    }
    load();
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, []);

  return (
    <div className="flex flex-col gap-8">
      <PageHeader
        title="Dashboard"
        description={<StatusLine stats={stats} />}
        actions={
          can("runs:trigger") && (
            <>
              <Button variant="outline" asChild>
                <Link to="/templates">Templates</Link>
              </Button>
              <Button asChild>
                <Link to="/runs/new">New run</Link>
              </Button>
            </>
          )
        }
      />

      {problem && (
        <p role="alert" className="rounded-md bg-destructive/10 p-3 text-sm text-destructive">
          {problem}
        </p>
      )}

      <RunSection title="Running now" runs={active} empty="Nothing is running or waiting to run." />
      <RunSection
        title={`Failures in the last ${FAILURE_DAYS} days`}
        runs={failures}
        empty={`No failed or timed-out runs in the last ${FAILURE_DAYS} days.`}
      />
      <RunSection title="Latest runs" runs={recent} empty="No runs yet." more={{ to: "/runs", label: "All runs" }} />
    </div>
  );
}
