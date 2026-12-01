import { ChevronRight } from "lucide-react";
import * as React from "react";
import { Link } from "react-router-dom";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent } from "@/components/ui/card";
import { useAuth } from "@/context/auth-context";
import type { Run } from "@/lib/api";
import { formatAge, formatDuration, STATUS_VARIANT } from "@/lib/runs";

const WIDE = "(min-width: 64rem)";

/** Whether the screen is wide enough for the runs table (Tailwind's lg); cards below that. */
function useWide(): boolean {
  return React.useSyncExternalStore(
    (onChange) => {
      const list = window.matchMedia?.(WIDE);
      list?.addEventListener("change", onChange);
      return () => list?.removeEventListener("change", onChange);
    },
    () => window.matchMedia?.(WIDE).matches ?? false,
  );
}

/** The time now, moved on every half minute so "5 min ago" stays true while the page is open. */
function useNow(): number {
  const [now, setNow] = React.useState(Date.now);
  React.useEffect(() => {
    const timer = setInterval(() => setNow(Date.now()), 30_000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/** When the run was started, as "3 h ago"; the exact time shows on hover. */
function StartedAt({ run, now }: { run: Run; now: number }) {
  return (
    <time dateTime={run.created_at} title={new Date(run.created_at).toLocaleString()}>
      {formatAge(run.created_at, now)}
    </time>
  );
}

/** What a row or a card shows besides the run's own fields. */
function useRunDetails(run: Run) {
  const { user, activeProjectId } = useAuth();
  const project = activeProjectId === null ? user?.projects.find((p) => p.id === run.project_id) : undefined;
  const options = [
    run.become && "become",
    run.check_mode && "check",
    run.diff_mode && "diff",
    run.limit && `limit: ${run.limit}`,
  ].filter((o): o is string => Boolean(o));
  return {
    project,
    options,
    took: formatDuration(run.started_at, run.finished_at),
    failedHosts: (run.hosts_failed ?? 0) + (run.hosts_unreachable ?? 0),
  };
}

function RunTarget({ run }: { run: Run }) {
  return (
    <>
      {run.playbook_name} →&nbsp;{run.inventory_name}
      {run.group_name && <> /&nbsp;{run.group_name}</>}
    </>
  );
}

function Status({ run }: { run: Run }) {
  return <Badge variant={STATUS_VARIANT[run.status]}>{run.status.replace("_", " ")}</Badge>;
}

/** A list of runs: a table on wide screens, cards on narrow ones. */
export function RunList({ runs, label }: { runs: Run[]; label: string }) {
  const wide = useWide();
  const now = useNow();
  if (!wide) {
    return (
      <div className="flex flex-col gap-2 compact:gap-1">
        {runs.map((run) => (
          <RunRow key={run.id} run={run} now={now} />
        ))}
      </div>
    );
  }
  return (
    <div className="overflow-hidden rounded-lg border border-border bg-card">
      <table aria-label={label} className="w-full text-sm">
        <thead className="border-b border-border text-left text-xs text-muted-foreground">
          <tr>
            {["#", "Run", "Started by", "Started", "Took", "Hosts", "Status"].map((heading) => (
              <th key={heading} scope="col" className="px-3 py-2 font-medium first:pl-4 last:pr-4">
                {heading}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <RunTableRow key={run.id} run={run} now={now} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** One row of the runs table; the whole row opens the run (the link's hit area covers it). */
function RunTableRow({ run, now }: { run: Run; now: number }) {
  const { project, options, took, failedHosts } = useRunDetails(run);
  const cell = "px-3 py-2.5 align-top compact:py-1";
  return (
    <tr className="relative border-b border-border transition-colors duration-150 last:border-0 hover:bg-muted/50">
      <th scope="row" className={`${cell} pl-4 text-left font-mono text-xs font-normal leading-5 text-muted-foreground`}>
        #{run.id}
      </th>
      <td className={cell}>
        <Link
          to={`/runs/${run.id}`}
          className="font-medium wrap-anywhere after:absolute after:inset-0 focus-visible:outline-none focus-visible:after:ring-2 focus-visible:after:ring-inset focus-visible:after:ring-ring"
        >
          <RunTarget run={run} />
        </Link>
        {(project || options.length > 0 || run.git_commit) && (
          <div className="mt-1 flex flex-wrap items-center gap-1 text-xs text-muted-foreground">
            {run.git_commit && <span className="mr-1 font-mono">{run.git_commit.slice(0, 8)}</span>}
            {project && <Badge variant="outline">{project.name}</Badge>}
            {options.map((option) => (
              <Badge key={option} variant="outline">
                {option}
              </Badge>
            ))}
          </div>
        )}
      </td>
      <td className={`${cell} text-muted-foreground`}>{run.triggered_by}</td>
      <td className={`${cell} whitespace-nowrap text-muted-foreground tabular-nums`}>
        <StartedAt run={run} now={now} />
      </td>
      <td className={`${cell} whitespace-nowrap text-muted-foreground tabular-nums`}>{took ?? "–"}</td>
      <td className={`${cell} whitespace-nowrap tabular-nums ${failedHosts > 0 ? "text-status-failed" : "text-muted-foreground"}`}>
        {run.hosts_total === null ? "–" : `${run.hosts_total}${failedHosts > 0 ? `, ${failedHosts} failed` : ""}`}
      </td>
      <td className={`${cell} pr-4`}>
        <Status run={run} />
      </td>
    </tr>
  );
}

/** One run as a card: number, target, who and when, options, host outcome and status; opens the run. */
function RunRow({ run, now }: { run: Run; now: number }) {
  const { project, options, took, failedHosts } = useRunDetails(run);
  const meta: { key: string; item: React.ReactNode }[] = [
    { key: "by", item: run.triggered_by },
    { key: "started", item: <StartedAt run={run} now={now} /> },
  ];
  if (took) meta.push({ key: "took", item: `took ${took}` });
  if (run.hosts_total !== null) {
    meta.push({
      key: "hosts",
      item: (
        <span className={failedHosts > 0 ? "text-status-failed" : undefined}>
          {run.hosts_total} {run.hosts_total === 1 ? "host" : "hosts"}
          {failedHosts > 0 && `, ${failedHosts} failed`}
        </span>
      ),
    });
  }
  if (run.git_commit) meta.push({ key: "commit", item: <span className="font-mono">{run.git_commit.slice(0, 8)}</span> });
  return (
    <Link to={`/runs/${run.id}`} className="group block rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
      <Card className="transition-colors duration-150 group-hover:border-primary/50">
        <CardContent className="flex items-center gap-3 p-4 compact:py-2">
          <div className="flex min-w-0 flex-1 flex-col gap-1.5 compact:gap-0.5">
            <div className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-mono text-xs text-muted-foreground">#{run.id}</span>
              <span className="font-medium wrap-anywhere">
                <RunTarget run={run} />
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-muted-foreground">
              {meta.map(({ key, item }, index) => (
                <span key={key}>
                  {item}
                  {/* The dot ends the item it follows, so a wrapped line starts with a value, not a dot. */}
                  {index < meta.length - 1 && <span aria-hidden="true">{"\u00a0·"}</span>}
                </span>
              ))}
              {project && <Badge variant="outline">{project.name}</Badge>}
              {options.map((option) => (
                <Badge key={option} variant="outline">
                  {option}
                </Badge>
              ))}
            </div>
          </div>
          <Status run={run} />
          <ChevronRight aria-hidden="true" className="size-4 shrink-0 text-muted-foreground group-hover:text-foreground" />
        </CardContent>
      </Card>
    </Link>
  );
}
