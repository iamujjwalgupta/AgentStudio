import { useState } from "react";
import type { Connection, McpEffect, McpServer, McpTool } from "@/api/client";
import { useFindMcpTools, useMcpServer, useMcpSignIn, useMcpSignOut, useRateMcpTool } from "@/api/queries";
import { AlertIcon, CheckIcon, SearchIcon } from "@/components/icons";
import { changesOf, EFFECTS, effectLabel, inputsOf, signInState, STATUS_LABEL } from "@/lib/mcp";

/**
 * An MCP server on the Connections page: your own sign-in to it, and the tools it offers. A tool
 * can be given to an agent only once the owner or an admin has read what it says and approved it.
 * What a server says about itself is shown as plain text and never followed.
 * An agent that runs somewhere else (A2A) is shown the same way: its card is its one tool.
 */
export function McpServerPanel({
  conn,
  canEdit,
  result,
}: {
  conn: Connection;
  canEdit: boolean;
  /** What came of the sign-in the person is just back from. */
  result: { ok: boolean; text: string } | null;
}) {
  // Read again when the connection is edited: another address means other tools and no sign-in.
  const server = useMcpServer(conn.id, `${conn.config?.url ?? ""}|${conn.config?.auth ?? ""}`);
  if (!server.data)
    return (
      <section className="cx-dsec">
        <h3>Tools</h3>
        <p className="sub-line" style={{ margin: 0 }} role={server.isError ? "alert" : undefined}>
          {server.isError ? server.error.message || "Its tools could not be loaded." : "Loading…"}
        </p>
      </section>
    );
  const s = server.data;
  return (
    <>
      {!s.enabled && (
        <div className="cx-alert" role="status">
          <AlertIcon />
          <span className="grow">{conn.kind === "a2a" ? "Outside agents" : "MCP servers"} are switched off on this installation, so no agent can use this one.</span>
        </div>
      )}
      {s.auth === "oauth" && <SignIn conn={conn} server={s} result={result} />}
      <Tools conn={conn} server={s} canEdit={canEdit} />
    </>
  );
}

function SignIn({ conn, server, result }: { conn: Connection; server: McpServer; result: { ok: boolean; text: string } | null }) {
  const start = useMcpSignIn(conn.id);
  const end = useMcpSignOut(conn.id);
  const state = signInState(server.signIn);
  const busy = start.isPending || start.isSuccess || end.isPending;
  const error = start.error ?? end.error;
  return (
    <section className="cx-dsec" aria-labelledby="mcp-signin">
      <h3 id="mcp-signin">Your sign-in</h3>
      {result && !result.ok && !error && (
        <div className="error" role="status" style={{ marginBottom: 8 }}>
          {result.text}
        </div>
      )}
      <div className={`cx-health ${state.ok ? "ready" : "attention"}`}>
        <span className="cx-health-ic">{state.ok ? <CheckIcon size={16} /> : <AlertIcon size={16} />}</span>
        <div className="grow">
          <b>{state.title}</b>
          <span>{state.note}</span>
        </div>
        {(!state.ok || server.signIn?.wanted_scope) && (
          <button type="button" className="btn btn-sm btn-primary" disabled={busy || !server.enabled} onClick={() => start.mutate()}>
            {start.isPending || start.isSuccess ? "Opening…" : server.signIn ? "Sign in again" : "Sign in"}
          </button>
        )}
        {server.signIn && (
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => end.mutate()}>
            {end.isPending ? "Signing out…" : "Sign out"}
          </button>
        )}
      </div>
      {error && (
        <div className="error" role="alert">
          {error.message || "That did not work. Try again."}
        </div>
      )}
      <p className="sub-line" style={{ margin: "8px 0 0" }}>
        Everyone signs in as themselves. An agent acts as the person who started it, or as its owner when it runs on a
        schedule.
      </p>
      {server.redirect && conn.config?.clientId && (
        <p className="sub-line" style={{ margin: "6px 0 0" }}>
          Redirect address to register for the client ID: <span className="mono">{server.redirect}</span>
        </p>
      )}
    </section>
  );
}

function Tools({ conn, server, canEdit }: { conn: Connection; server: McpServer; canEdit: boolean }) {
  const find = useFindMcpTools(conn.id);
  const card = conn.kind === "a2a";
  const waiting = server.tools.filter((t) => t.offered && (t.status === "new" || t.status === "changed")).length;
  const found = find.data;
  return (
    <section className="cx-dsec" aria-labelledby="mcp-tools">
      <div className="mcp-head">
        <h3 id="mcp-tools">{card ? "Agent Card" : "Tools"}</h3>
        {canEdit && (
          <button type="button" className="btn btn-sm" onClick={() => find.mutate()} disabled={find.isPending || !server.enabled}>
            <SearchIcon size={12} /> {find.isPending ? "Looking…" : server.tools.length ? "Look again" : card ? "Read its card" : "Find its tools"}
          </button>
        )}
      </div>
      {find.isError && (
        <div className="error" role="alert">
          {find.error.message || (card ? "Its card could not be read." : "Its tools could not be found.")}
        </div>
      )}
      {found && (
        <p className="sub-line" role="status" style={{ margin: "0 0 8px" }}>
          {found.new || found.changed || found.gone
            ? [found.new && `${found.new} new`, found.changed && `${found.changed} changed`, found.gone && `${found.gone} no longer offered`]
                .filter(Boolean)
                .join(" · ")
            : "Nothing has changed."}
        </p>
      )}
      {!!found?.refused.length && (
        <div className="cx-problem">
          <AlertIcon size={12} />
          <span>Left out: {found.refused.map((r) => `${r.name} (${r.why})`).join("; ")}.</span>
        </div>
      )}
      {server.tools.length === 0 ? (
        <p className="sub-line" style={{ margin: 0 }}>
          {canEdit
            ? card
              ? "Not read yet."
              : "Not looked for yet."
            : card
              ? "Not read yet. Someone who manages connections can read it."
              : "None found yet. Someone who manages connections can look for them."}
        </p>
      ) : (
        <>
          {waiting > 0 && (
            <p className="mcp-wait">
              {card
                ? `It waits for ${server.canRate ? "your decision" : "an admin"}. It is given work only once approved.`
                : `${waiting} ${waiting === 1 ? "tool waits" : "tools wait"} for ${server.canRate ? "your decision" : "an admin"}. Agents can only use approved tools.`}
            </p>
          )}
          <ul className="mcp-tools">
            {server.tools.map((t) => (
              // A new description is a new thing to decide about: nothing chosen earlier stays.
              <Tool key={`${t.id}:${t.digest}`} conn={conn} tool={t} canRate={server.canRate} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function Tool({ conn, tool: t, canRate }: { conn: Connection; tool: McpTool; canRate: boolean }) {
  const rate = useRateMcpTool(conn.id);
  const [open, setOpen] = useState(false);
  // The server's own hint is only where the choice starts.
  const [effect, setEffect] = useState<McpEffect>(t.effect ?? t.suggested);
  const [repeatable, setRepeatable] = useState(t.repeatable);
  const decide = (status: "approved" | "blocked") =>
    rate.mutate({ id: t.id, status, digest: t.digest, effect, repeatable: effect !== "read" && repeatable });
  const same = t.status === "approved" && effect === t.effect && (effect === "read" || repeatable === t.repeatable);
  const inputs = inputsOf(t.schema);
  const changes = t.status === "changed" ? changesOf(t) : [];
  return (
    <li className={`mcp-tool ${t.status}`}>
      <button type="button" className="mcp-tool-head" aria-expanded={open} onClick={() => setOpen((o) => !o)}>
        <span className="grow">
          <b>{t.title}</b>
          {t.title !== t.name && <span className="mono">{t.name}</span>}
        </span>
        {t.status === "approved" && t.effect && <span className="mcp-effect">{effectLabel(t.effect)}</span>}
        <span className={`mcp-st ${t.offered ? t.status : "gone"}`}>{t.offered ? STATUS_LABEL[t.status] : "No longer offered"}</span>
      </button>
      {open && (
        <div className="mcp-tool-body">
          {t.warnings.map((w) => (
            <div key={w} className="cx-problem">
              <AlertIcon size={12} />
              <span>{w}</span>
            </div>
          ))}
          {changes.map((c) => (
            <div key={c.what} className="mcp-change">
              <b>{c.what} has changed since it was approved</b>
              <pre className="was">{c.was}</pre>
              <pre className="now">{c.now}</pre>
            </div>
          ))}
          <div className="mcp-says">
            <span>What {conn.kind === "a2a" ? "it" : "the server"} says it does</span>
            <pre>{t.description || "Nothing."}</pre>
          </div>
          {inputs.length > 0 && (
            <div className="mcp-says">
              <span>What it is given</span>
              <ul>
                {inputs.map((i) => (
                  <li key={i.name}>
                    <span className="mono">{i.name}</span>
                    {i.required ? "" : " (optional)"}
                    {i.note ? `: ${i.note}` : ""}
                  </li>
                ))}
              </ul>
            </div>
          )}
          {t.ratedAt && (
            <p className="sub-line" style={{ margin: 0 }}>
              {t.status === "blocked" ? "Blocked" : t.status === "changed" ? "Last approved" : "Approved"} by {t.ratedBy ?? "someone who has left"},{" "}
              {new Date(t.ratedAt).toLocaleDateString(undefined, { day: "2-digit", month: "short", year: "numeric" })}
            </p>
          )}
          {canRate && (
            <div className="mcp-rate">
              <label className="field">
                <span className="cx-label">{conn.kind === "a2a" ? "What it does with a task" : "What it does"}</span>
                <select className="input" value={effect} onChange={(e) => setEffect(e.target.value as McpEffect)} disabled={rate.isPending}>
                  {EFFECTS.map((e) => (
                    <option key={e.value} value={e.value}>
                      {e.label}
                    </option>
                  ))}
                </select>
                <small className="cx-check-hint">{EFFECTS.find((e) => e.value === effect)!.note}</small>
              </label>
              {effect !== "read" && (
                <label className="cx-check">
                  <input type="checkbox" checked={repeatable} onChange={(e) => setRepeatable(e.target.checked)} disabled={rate.isPending} />
                  <span>
                    Doing it twice is the same as doing it once
                    <small className="cx-check-hint">
                      Then a call that was cut off is simply made again. Otherwise a person is asked whether it happened.
                    </small>
                  </span>
                </label>
              )}
              {rate.isError && (
                <div className="error" role="alert">
                  {rate.error.message || "It could not be saved."}
                </div>
              )}
              <div className="mcp-rate-foot">
                {t.status !== "blocked" && (
                  <button type="button" className="btn btn-sm btn-danger" disabled={rate.isPending} onClick={() => decide("blocked")}>
                    Block
                  </button>
                )}
                <button type="button" className="btn btn-sm btn-primary" disabled={rate.isPending || same || !t.offered} onClick={() => decide("approved")}>
                  {rate.isPending ? "Saving…" : same ? "Approved" : t.status === "approved" ? "Save" : t.status === "changed" ? "Approve as it is now" : "Approve"}
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </li>
  );
}
