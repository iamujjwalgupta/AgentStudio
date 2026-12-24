import { Link } from "react-router-dom";
import { useEffect, useState } from "react";
import { exportPath, type ExportBundle, type ExportFile, type ExportRuntime, type ExportTarget } from "@/api/client";
import { useAgentExport } from "@/api/queries";
import { useCurrentUser } from "@/app/RequireAuth";
import { AlertIcon, CheckIcon, CopyIcon, CrossIcon, ExportIcon, ShieldIcon } from "@/components/icons";

/**
 * Export an agent: the Next.js app's ExportAgentModal. "Download a package" previews
 * the package for each platform and downloads it as a zip. "Call it through Agent
 * Studio" documents the invoke endpoint, on this app's own address.
 */

const TARGETS: { id: ExportTarget; label: string; blurb: string }[] = [
  { id: "gcp", label: "Google Cloud", blurb: "Cloud Run service or Cloud Function" },
  { id: "aws", label: "AWS", blurb: "App Runner container or Lambda function" },
  { id: "azure", label: "Microsoft Azure", blurb: "Container Apps" },
  { id: "docker", label: "Docker", blurb: "Any server, or your own machine" },
  { id: "python", label: "Python", blurb: "A FastAPI service, for Python teams" },
];

/** Where a platform offers both, the two ways to run it, in its own words. */
const RUNTIMES: Partial<Record<ExportTarget, { id: ExportRuntime; label: string }[]>> = {
  gcp: [
    { id: "container", label: "Service (Cloud Run)" },
    { id: "serverless", label: "Function (Cloud Functions)" },
  ],
  aws: [
    { id: "container", label: "Container (App Runner)" },
    { id: "serverless", label: "Function (Lambda)" },
  ],
};

type Tab = "package" | "call";

export function ExportAgentDialog({ agentId, agentName, onClose }: { agentId: string; agentName: string; onClose: () => void }) {
  const [tab, setTab] = useState<Tab>("package");
  const [target, setTarget] = useState<ExportTarget>("gcp");
  const [runtime, setRuntime] = useState<ExportRuntime>("container");
  const q = useAgentExport(agentId, target, runtime);
  const bundle = q.data ?? null;
  const loading = q.isFetching;

  useEffect(() => {
    const esc = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", esc);
    return () => window.removeEventListener("keydown", esc);
  }, [onClose]);

  const version = bundle
    ? bundle.version
      ? `Version ${bundle.version}, the published one. Changes in the draft that aren't published are not included.`
      : "Never published, so this is the current draft."
    : loading
      ? "Preparing…"
      : "";

  return (
    <div className="modal-back" onMouseDown={onClose}>
      <div
        className="panel modal ex"
        role="dialog"
        aria-modal="true"
        aria-labelledby="ex-title"
        onMouseDown={(e) => e.stopPropagation()}
      >
        <header className="ex-head">
          <span className="ex-mark">
            <ExportIcon size={18} />
          </span>
          <div className="ex-title">
            <div className="eyebrow">Export</div>
            <h2 id="ex-title">{agentName}</h2>
            <p>{version}</p>
          </div>
          <button className="ex-x" onClick={onClose} aria-label="Close">
            <CrossIcon size={14} />
          </button>
        </header>

        <nav className="ex-tabs" role="tablist">
          <button role="tab" aria-selected={tab === "package"} className={tab === "package" ? "on" : ""} onClick={() => setTab("package")}>
            Download a package
          </button>
          <button role="tab" aria-selected={tab === "call"} className={tab === "call" ? "on" : ""} onClick={() => setTab("call")}>
            Call it through Agent Studio
          </button>
        </nav>

        {q.isError && <div className="error ex-error">{q.error.message || "Could not prepare the package."}</div>}

        {tab === "package" ? (
          <PackageTab
            agentId={agentId}
            target={target}
            runtime={runtime}
            setTarget={(t) => {
              setTarget(t);
              if (!RUNTIMES[t]) setRuntime("container");
            }}
            setRuntime={setRuntime}
            bundle={bundle}
            loading={loading}
          />
        ) : (
          <CallTab agentId={agentId} bundle={bundle} />
        )}
      </div>
    </div>
  );
}

// ---- download a package ------------------------------------------------------------------

function PackageTab({
  agentId,
  target,
  runtime,
  setTarget,
  setRuntime,
  bundle,
  loading,
}: {
  agentId: string;
  target: ExportTarget;
  runtime: ExportRuntime;
  setTarget: (t: ExportTarget) => void;
  setRuntime: (r: ExportRuntime) => void;
  bundle: ExportBundle | null;
  loading: boolean;
}) {
  const [file, setFile] = useState<string | null>(null);
  const runtimes = RUNTIMES[target];
  const actions = bundle?.actions ?? [];
  const held = actions.filter((a) => a.works && a.gate === "approval");
  const needed = (bundle?.requiredEnvVars ?? []).filter((v) => v.required);
  const optional = (bundle?.requiredEnvVars ?? []).length - needed.length;
  const withheld = (bundle?.skills ?? []).some((s) => !s.included);
  const shown: ExportFile | undefined =
    bundle?.files.find((f) => f.path === file) ?? bundle?.files.find((f) => /^runner\./.test(f.path));
  const ready = bundle && !loading;

  return (
    <div className="ex-body ex-pkg">
      <aside className="ex-side">
        <div className="ex-label">Where will it run?</div>
        <div className="ex-targets" role="radiogroup" aria-label="Where will it run?">
          {TARGETS.map((t) => (
            <button
              key={t.id}
              role="radio"
              aria-checked={target === t.id}
              className={`ex-target${target === t.id ? " on" : ""}`}
              onClick={() => setTarget(t.id)}
            >
              <span className="ex-radio" />
              <span>
                <b>{t.label}</b>
                <small>{t.blurb}</small>
              </span>
            </button>
          ))}
        </div>

        {runtimes && (
          <>
            <div className="ex-label">Run it as</div>
            <div className="ex-seg">
              {runtimes.map((r) => (
                <button key={r.id} className={runtime === r.id ? "on" : ""} onClick={() => setRuntime(r.id)} aria-pressed={runtime === r.id}>
                  {r.label}
                </button>
              ))}
            </div>
          </>
        )}

        <div className="ex-download">
          <a
            className={`btn btn-primary${ready ? "" : " disabled"}`}
            href={ready ? `/api${exportPath(agentId, target, runtime, "zip")}` : undefined}
            aria-disabled={!ready}
          >
            <ExportIcon size={14} /> Download .zip
          </a>
          <p>{bundle ? `${bundle.files.length} files. Downloads are recorded in the audit trail.` : " "}</p>
        </div>
      </aside>

      <section className={`ex-main${loading ? " busy" : ""}`}>
        {!bundle ? (
          <div className="ex-skel">
            <span />
            <span />
            <span />
          </div>
        ) : (
          <>
            <p className="ex-lead">
              The agent on its own: its instructions, skills and actions, with a small service that runs it on your Google
              Gemini key. Callers need the access token that comes filled in with the package.
            </p>

            <h3 className="ex-h">What it can do</h3>
            {actions.length === 0 ? (
              <p className="ex-none">No actions. It reads its instructions and answers.</p>
            ) : (
              <ul className="ex-actions">
                {actions.map((a) => (
                  <li key={a.id} className={a.works ? "" : "off"}>
                    <span className="ex-act-name">{a.label}</span>
                    <span className={`ex-pill ${!a.works ? "off" : a.gate === "approval" ? "ask" : "auto"}`}>
                      {!a.works ? "Not included" : a.gate === "approval" ? "Waits for approval" : "Runs by itself"}
                    </span>
                    {a.note && <small>{a.note}</small>}
                  </li>
                ))}
              </ul>
            )}

            {held.length > 0 && (
              <div className="ex-callout">
                <ShieldIcon size={15} />
                <div>
                  <b>Approval still applies.</b> Actions that wait for approval are not carried out by the package. They
                  come back in the response as <code>heldActions</code>; once someone has checked one, send it to{" "}
                  <code>POST /approve</code>. Setting <code>APPROVE_ALL_ACTIONS=true</code> removes the check.
                </div>
              </div>
            )}

            {bundle.skills.length > 0 && (
              <>
                <h3 className="ex-h">Skills</h3>
                <div className="ex-chips">
                  {bundle.skills.map((s) => (
                    <span key={s.label} className={`ex-chip${s.included ? "" : " off"}`}>
                      {s.included ? <CheckIcon size={11} /> : <AlertIcon size={11} />} {s.label}
                    </span>
                  ))}
                </div>
                {withheld && (
                  <p className="ex-note">
                    Only workspace admins can export skill instructions, so the package has their names but not their
                    content. Ask for a download on the Skills page.
                  </p>
                )}
              </>
            )}

            <h3 className="ex-h">Settings it needs</h3>
            <div className="ex-chips">
              {needed.map((v) => (
                <span key={v.key} className="ex-chip mono" title={v.description}>
                  {v.key}
                </span>
              ))}
            </div>
            <p className="ex-note">
              {optional > 0 ? `Plus ${optional} optional. ` : ""}All listed in <code>.env.example</code>; the access token is
              already filled with a random value made for this download.
            </p>

            <h3 className="ex-h">Stays in Agent Studio</h3>
            <ul className="ex-stays">
              {bundle.notCarried.map((c) => (
                <li key={c}>{c}</li>
              ))}
            </ul>

            <h3 className="ex-h">Deploy</h3>
            <CopyLine text={bundle.deployCommand} />
            <p className="ex-note">
              Or run <code>deploy.sh</code>, which checks the settings first. The README walks through it.
            </p>

            <details className="ex-files">
              <summary>Look inside: {bundle.files.length} files</summary>
              <div className="ex-files-grid">
                <ul>
                  {bundle.files.map((f) => (
                    <li key={f.path}>
                      <button className={shown?.path === f.path ? "on" : ""} onClick={() => setFile(f.path)} title={f.description}>
                        {f.path}
                      </button>
                    </li>
                  ))}
                </ul>
                {shown && (
                  <div className="ex-code">
                    <div className="ex-code-head">
                      <span>{shown.description}</span>
                      <CopyButton text={shown.content} />
                    </div>
                    <pre>{shown.content}</pre>
                  </div>
                )}
              </div>
            </details>
          </>
        )}
      </section>
    </div>
  );
}

// ---- call it through Agent Studio -------------------------------------------------------------

function CallTab({ agentId, bundle }: { agentId: string; bundle: ExportBundle | null }) {
  const endpoint = `${window.location.origin}/api/v1/agents/${agentId}/invoke`;
  const inputs = bundle?.call.inputs ?? [];
  const me = useCurrentUser();
  const example = `const res = await fetch("${endpoint}", {
  method: "POST",
  headers: {
    Authorization: "Bearer YOUR_API_KEY", // kept on your server, never in a web page
    "Content-Type": "application/json"
  },
  body: JSON.stringify({
    input: "What should I look at first?",${inputs.length ? `\n    inputs: { ${inputs.map((i) => `${i.key}: "..."`).join(", ")} },` : ""}
    dryRun: false
  })
});
const run = await res.json(); // run.status, run.output, run.runId`;

  return (
    <div className="ex-body ex-call">
      <p className="ex-lead">
        Start a run of this agent from a script or another tool. It runs here in Agent Studio, like any other run: the
        published version, with its connections, approvals, usage limits, and a record in Runs.
      </p>

      <div className="ex-callout">
        <ShieldIcon size={15} />
        <div>
          <b>Calls need an API key.</b>{" "}
          {me.can_manage_members ? (
            <>
              <Link to="/api-keys" className="link">
                Create one under API keys
              </Link>
              , for this agent alone if you like.
            </>
          ) : (
            "Ask the workspace owner or an admin to create one for this agent."
          )}
        </div>
      </div>

      <h3 className="ex-h">Endpoint</h3>
      <CopyLine text={`POST ${endpoint}`} copy={endpoint} />
      {bundle && (
        <div className="ex-facts">
          <span>Up to {bundle.call.rateLimitRpm} calls a minute</span>
          {bundle.call.dlp && <span>Personal data is masked on the way in and out</span>}
          <span>Actions that need approval wait in Approvals</span>
        </div>
      )}

      <div className="ex-two">
        <div>
          <h3 className="ex-h">You send</h3>
          <dl className="ex-fields">
            <dt>
              <code>input</code>
            </dt>
            <dd>What to do, in words.</dd>
            <dt>
              <code>inputs</code>
            </dt>
            <dd>
              {inputs.length ? (
                <>
                  Values for its inputs:{" "}
                  {inputs.map((i, n) => (
                    <span key={i.key ?? n}>
                      {n > 0 && ", "}
                      <code>{i.key}</code>
                      {i.required && " (required)"}
                    </span>
                  ))}
                  .
                </>
              ) : (
                "Values for declared inputs. This agent declares none."
              )}
            </dd>
            <dt>
              <code>dryRun</code>
            </dt>
            <dd>
              <code>true</code> to rehearse: it plans and drafts but carries out no actions.
            </dd>
          </dl>
        </div>
        <div>
          <h3 className="ex-h">You get back</h3>
          <dl className="ex-fields">
            <dt>
              <code>status</code>
            </dt>
            <dd>
              <code>completed</code>, <code>awaiting_approval</code> (an action waits in Approvals) or <code>failed</code>.
            </dd>
            <dt>
              <code>output</code>
            </dt>
            <dd>The agent&apos;s answer.</dd>
            <dt>
              <code>runId</code>
            </dt>
            <dd>The run, to open in Runs.</dd>
            <dt>
              <code>toolsCalled</code>, <code>usage</code>
            </dt>
            <dd>What it did, and the tokens and cost.</dd>
          </dl>
        </div>
      </div>

      <details className="ex-files">
        <summary>Example (JavaScript)</summary>
        <div className="ex-code">
          <div className="ex-code-head">
            <span>From your own server or script</span>
            <CopyButton text={example} />
          </div>
          <pre>{example}</pre>
        </div>
      </details>

      <h3 className="ex-h">Try it</h3>
      <p className="ex-note">
        <Link to={`/agents/${agentId}/run`} className="link">
          Open its run form
        </Link>{" "}
        to rehearse it or run it for real.
      </p>
    </div>
  );
}

// ---- bits ----------------------------------------------------------------------------------

function CopyButton({ text }: { text: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      className="ex-copy"
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setDone(true);
          setTimeout(() => setDone(false), 1800);
        } catch {
          /* clipboard blocked */
        }
      }}
    >
      {done ? <CheckIcon size={12} /> : <CopyIcon size={12} />} {done ? "Copied" : "Copy"}
    </button>
  );
}

function CopyLine({ text, copy }: { text: string; copy?: string }) {
  return (
    <div className="ex-line">
      <code>{text}</code>
      <CopyButton text={copy ?? text} />
    </div>
  );
}
