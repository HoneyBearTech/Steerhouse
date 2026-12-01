import { ChevronRight } from "lucide-react";
import * as React from "react";
import { Link } from "react-router-dom";

import { PageHeader } from "@/components/page-header";
import { RunRow } from "@/components/run-row";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";
import { useAuth } from "@/context/auth-context";
import { api, type Run } from "@/lib/api";
import { cn } from "@/lib/utils";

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

function CountCard({ to, label, count }: { to: string; label: string; count: Loaded<number> | undefined }) {
  return (
    <Link to={to} className="group block rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <Card className="h-full transition-colors duration-150 group-hover:border-primary/50">
        <CardContent className="flex items-center justify-between gap-2 p-4">
          <div className="flex flex-col gap-1">
            <span className="text-sm text-muted-foreground">{label}</span>
            <span className="font-mono text-2xl text-foreground">
              {count === UNAVAILABLE ? (
                <>
                  <span aria-hidden="true">–</span>
                  <span className="sr-only">unavailable</span>
                </>
              ) : (
                (count ?? "…")
              )}
            </span>
          </div>
          <ChevronRight aria-hidden="true" className="size-4 text-muted-foreground group-hover:text-foreground" />
        </CardContent>
      </Card>
    </Link>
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
        <div className="flex flex-col gap-2 compact:gap-1">
          {runs.map((run) => (
            <RunRow key={run.id} run={run} />
          ))}
        </div>
      )}
    </section>
  );
}

export function DashboardPage() {
  const { can } = useAuth();
  const canListCredentials = can("secrets:list");
  const [active, setActive] = React.useState<Loaded<Run[]>>(null);
  const [failures, setFailures] = React.useState<Loaded<Run[]>>(null);
  const [recent, setRecent] = React.useState<Loaded<Run[]>>(null);
  const [counts, setCounts] = React.useState<Record<string, Loaded<number>>>({});
  const [unreachable, setUnreachable] = React.useState(false);

  React.useEffect(() => {
    const failed = (set: (value: typeof UNAVAILABLE) => void) => () => {
      set(UNAVAILABLE);
      setUnreachable(true);
    };
    api.listRuns({ status: ["failed", "timed_out"], limit: 5 }).then((runs) => setFailures(lately(runs)), failed(setFailures));
    api.listRuns({ limit: 8 }).then(setRecent, failed(setRecent));
    // A count that can't be read (failed or forbidden) shows a dash; the page still works without it.
    const count = (key: string) => [
      (items: unknown[]) => setCounts((c) => ({ ...c, [key]: items.length })),
      () => setCounts((c) => ({ ...c, [key]: UNAVAILABLE })),
    ] as const;
    api.listPlaybooks().then(...count("playbooks"));
    api.listInventories().then(...count("inventories"));
    api.listRunTemplates().then(...count("templates"));
    if (canListCredentials) api.listCredentials().then(...count("credentials"));
  }, [canListCredentials]);

  // What's running now, refreshed while the page is open.
  React.useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    async function load() {
      try {
        const runs = await api.listRuns({ status: ACTIVE, limit: 20 });
        if (alive) setActive(runs);
      } catch {
        if (!alive) return;
        setUnreachable(true);
        // Keep the last list while retrying; with none yet, say it couldn't be loaded.
        setActive((current) => current ?? UNAVAILABLE);
      }
      if (alive) timer = setTimeout(load, POLL_MS);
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
        description="What's running, what failed lately, and the latest runs."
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

      {unreachable && (
        <p role="alert" className="rounded-md bg-destructive/10 p-3 text-sm text-destructive">
          The Steerhouse API couldn't be reached. Check that the backend is running, then reload the page.
        </p>
      )}

      <div className={cn("grid grid-cols-2 gap-3", canListCredentials ? "md:grid-cols-4" : "md:grid-cols-3")}>
        <CountCard to="/playbooks" label="Playbooks" count={counts["playbooks"]} />
        <CountCard to="/inventories" label="Inventories" count={counts["inventories"]} />
        <CountCard to="/templates" label="Templates" count={counts["templates"]} />
        {canListCredentials && <CountCard to="/credentials" label="Credentials" count={counts["credentials"]} />}
      </div>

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
