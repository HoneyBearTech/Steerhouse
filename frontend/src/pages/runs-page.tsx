import * as React from "react";
import { Link } from "react-router-dom";

import { PageHeader } from "@/components/page-header";
import { RunRow } from "@/components/run-row";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/context/auth-context";
import { api, ApiError, type Run } from "@/lib/api";
import { asSentence } from "@/lib/utils";

export function RunsPage() {
  const { can } = useAuth();
  const [runs, setRuns] = React.useState<Run[]>([]);
  const [loading, setLoading] = React.useState(true);
  const [error, setError] = React.useState<string | null>(null);

  React.useEffect(() => {
    api
      .listRuns()
      .then(setRuns, (err) => setError(err instanceof ApiError ? err.message : "Something went wrong"))
      .finally(() => setLoading(false));
  }, []);

  return (
    <div className="flex flex-col gap-6">
      <PageHeader
        title="Runs"
        description="Every run, newest first, with its target, options and outcome."
        actions={
          can("runs:trigger") && (
            <Button asChild>
              <Link to="/runs/new">New run</Link>
            </Button>
          )
        }
      />

      {loading && <p className="text-sm text-muted-foreground">Loading…</p>}
      {error && (
        <p role="alert" className="rounded-md bg-destructive/10 p-3 text-sm text-destructive">
          The runs couldn&apos;t be loaded. {asSentence(error)}
        </p>
      )}
      {!loading && !error && runs.length === 0 && <p className="text-sm text-muted-foreground">No runs yet.</p>}

      <div className="flex flex-col gap-2 compact:gap-1">
        {runs.map((run) => (
          <RunRow key={run.id} run={run} />
        ))}
      </div>
    </div>
  );
}
