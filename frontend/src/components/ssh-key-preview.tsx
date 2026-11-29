import * as React from "react";

import { Button } from "@/components/ui/button";
import { api, ApiError, type PreviewKey, type PreviewKeySource, type SshKeyPreview } from "@/lib/api";

function plural(count: number, one: string, many = `${one}s`): string {
  return `${count} ${count === 1 ? one : many}`;
}

/** The extra vars text as an object, or null when it isn't a JSON object. */
function extraVarsObject(text: string): Record<string, unknown> | null {
  try {
    const parsed: unknown = JSON.parse(text);
    return parsed !== null && typeof parsed === "object" && !Array.isArray(parsed)
      ? (parsed as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

/** "2 keys from 1 task", plus what couldn't be shown. */
function previewSummary(preview: SshKeyPreview): string {
  const { sources } = preview;
  if (sources.length === 0) return "No authorized_key tasks found in this playbook.";
  const keys = sources.reduce((total, source) => total + source.keys.length, 0);
  const withKeys = sources.filter((source) => source.keys.length > 0);
  const tasks = withKeys.filter((source) => source.origin === "task").length;
  const vars = withKeys.length - tasks;
  const from = [tasks > 0 ? plural(tasks, "task") : null, vars > 0 ? plural(vars, "extra var") : null]
    .filter(Boolean)
    .join(" and ");
  const unshown = sources.filter((source) => source.status !== "ok").length;
  const parts = [keys > 0 ? `${plural(keys, "key")} from ${from}` : "No keys found"];
  if (unshown > 0) parts.push(`${unshown} can't be shown`);
  return `${parts.join("; ")}.`;
}

function where(source: PreviewKeySource): string {
  if (source.origin === "extra_vars") return `Named in the extra vars: ${source.variable ?? "?"}`;
  const item = source.item === null ? "" : ` (item ${source.item})`;
  return `${source.play ?? "Play"} · ${source.task ?? "task"}${item}`;
}

function why(source: PreviewKeySource): string | null {
  const reason = source.reason ?? "unknown reason";
  switch (source.status) {
    case "ok":
      return null;
    case "depends":
      return `Can't be shown before the run: ${reason}.`;
    case "hidden":
      return `Hidden: ${reason}.`;
    default:
      return `Can't be shown: ${reason}.`;
  }
}

function KeyItem({ previewKey }: { previewKey: PreviewKey }) {
  return (
    <li className="flex flex-col gap-0.5 text-sm">
      <span className="wrap-anywhere">
        <span className="font-medium">{previewKey.type}</span>
        {previewKey.comment && <span className="text-muted-foreground"> {previewKey.comment}</span>}
      </span>
      {previewKey.supported ? (
        <code className="font-mono text-xs wrap-anywhere">{previewKey.fingerprint}</code>
      ) : (
        <span className="text-xs text-status-changed">Not supported: {previewKey.note ?? "this kind of line"}.</span>
      )}
    </li>
  );
}

function SourceItem({ source }: { source: PreviewKeySource }) {
  const reason = why(source);
  return (
    <li className="flex min-w-0 flex-col gap-1 border-t border-border pt-2 first:border-t-0 first:pt-0">
      <p className="text-sm font-medium wrap-anywhere">
        {where(source)}
        {source.removes && <span className="font-normal text-status-changed"> · removes these keys</span>}
      </p>
      {source.url && <p className="font-mono text-xs text-muted-foreground wrap-anywhere">{source.url}</p>}
      {reason && <p className="text-sm text-status-changed wrap-anywhere">{reason}</p>}
      {source.keys.length > 0 && (
        <ul aria-label={source.removes ? "Keys removed" : "Keys installed"} className="flex flex-col gap-1.5">
          {source.keys.map((previewKey, index) => (
            // Keys may repeat (same key twice in a page); their place in the list is stable.
            // oxlint-disable-next-line react/no-array-index-key -- a result's list never reorders
            <KeyItem key={`${index}-${previewKey.fingerprint ?? previewKey.type}`} previewKey={previewKey} />
          ))}
        </ul>
      )}
      {source.status === "ok" && source.keys.length === 0 && (
        <p className="text-sm text-muted-foreground">No keys found.</p>
      )}
      {source.other_lines > 0 && (
        <p className="text-xs text-muted-foreground">
          {plural(source.other_lines, "line")} that {source.other_lines === 1 ? "isn't a key was" : "aren't keys were"}{" "}
          skipped.
        </p>
      )}
      {source.truncated && <p className="text-xs text-status-changed">List cut off: only the start was read.</p>}
      {source.defaults.length > 0 && (
        <p className="text-xs text-status-changed wrap-anywhere">
          Uses the default for {source.defaults.join(", ")}: if the inventory sets{" "}
          {source.defaults.length === 1 ? "it" : "them"}, the run uses that instead.
        </p>
      )}
    </li>
  );
}

/**
 * "Show SSH keys" on the run form: the keys the playbook's authorized_key tasks would install with these
 * extra vars. Nothing is fetched until it is pressed. The parent remounts it (a `key` made of the
 * playbook and the extra vars) whenever either changes, so a result never outlives what it was for.
 */
export function SshKeyPreviewPanel({ playbookId, extraVarsText }: { playbookId: number | null; extraVarsText: string }) {
  const [preview, setPreview] = React.useState<SshKeyPreview | null>(null);
  const [error, setError] = React.useState<string | null>(null);
  const [loading, setLoading] = React.useState(false);
  const alive = React.useRef(true);
  React.useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const extraVars = extraVarsObject(extraVarsText);
  const enabled = playbookId !== null && extraVars !== null && !loading;

  async function show() {
    if (playbookId === null || extraVars === null) return;
    setLoading(true);
    setError(null);
    setPreview(null);
    try {
      const result = await api.previewSshKeys(playbookId, extraVars);
      if (alive.current) setPreview(result);
    } catch (err) {
      if (alive.current) setError(err instanceof ApiError ? err.message : "Something went wrong");
    } finally {
      if (alive.current) setLoading(false);
    }
  }

  let status = "";
  if (loading) status = "Looking up the SSH keys…";
  else if (preview) status = previewSummary(preview);

  return (
    <div className="flex min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <Button variant="outline" size="sm" onClick={show} disabled={!enabled} aria-describedby="ssh-keys-hint">
          Show SSH keys
        </Button>
        <p id="ssh-keys-hint" className="text-xs text-muted-foreground">
          {playbookId === null
            ? "Pick a playbook to see the SSH keys it would install."
            : extraVars === null
              ? "The extra vars must be a JSON object to look up SSH keys."
              : "The keys the playbook's authorized_key tasks would install with these extra vars."}
        </p>
      </div>
      <p aria-live="polite" className={status ? "text-sm" : "sr-only"}>
        {status}
      </p>
      {error && <p className="text-sm text-destructive">{error}</p>}
      {preview && (
        <section
          aria-labelledby="ssh-keys-heading"
          className="flex min-w-0 flex-col gap-3 rounded-md border border-border bg-card p-4"
        >
          <h2 id="ssh-keys-heading" className="font-medium">
            SSH keys
          </h2>
          {preview.sources.length > 0 && (
            <ul aria-label="Where the keys come from" className="flex flex-col gap-2">
              {preview.sources.map((source, index) => (
                // oxlint-disable-next-line react/no-array-index-key -- a result's list never reorders
                <SourceItem key={index} source={source} />
              ))}
            </ul>
          )}
          {preview.notes.map((note) => (
            <p key={note} className="text-sm text-muted-foreground">
              {note}
            </p>
          ))}
          <p className="text-xs text-muted-foreground">
            The target host reads the keys again when the run reaches each task, so they can differ from these.
            Tasks in roles and included files, and inventory variables, aren&apos;t read.
            {preview.commit && ` Read at commit ${preview.commit.slice(0, 8)}.`}
          </p>
        </section>
      )}
    </div>
  );
}
