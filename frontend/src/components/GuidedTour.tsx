import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";

/**
 * The guided tour: a welcome the first time someone lands on their agents, and a stop for each
 * main link of the rail, top to bottom. A stop is found by its link, so whoever cannot see a page is not
 * told about it. Styles: globals.css (tour-*).
 */

const SEEN = "agent-studio.tour-completed"; // the Next.js app's key: whoever took it there is not asked again
const START = "agent-studio:start-tour";

/** Every sentence says what the product does today: this is the first thing a new person reads. */
type Stop = { at: string; group: string; title: string; about: string; points: string[] };
const STOPS: Stop[] = [
  {
    at: ".rl-brand", group: "Welcome", title: "Welcome to Agent Studio",
    about: "Build AI agents that do real work with your own systems and data, with people deciding the risky steps.",
    points: [
      "Describe a job in plain words; it becomes an agent you can review and edit",
      "Agents reach your systems only through connections you grant",
      "Anything risky waits for a person to approve it",
    ],
  },
  {
    at: "/agents", group: "Studio", title: "Agents",
    about: "Each agent is a job written down: what it is for, the steps it follows, the actions it may take and when it runs.",
    points: [
      "Drafts are safe to change; publishing makes a version live",
      "Choose which actions need a person's approval before they happen",
      "Run by hand, on a schedule, from another system, or as part of a team",
    ],
  },
  {
    at: "/skills", group: "Studio", title: "Skills",
    about: "Write down once how your team does a piece of work, and attach it to any agent.",
    points: ["An agent reads a skill only when its task calls for it", "See which agents use each skill"],
  },
  {
    at: "/connections", group: "Studio", title: "Connections",
    about: "The systems agents can reach, such as databases, APIs, email and messaging, and the AI model key they run on.",
    points: ["Secrets are stored encrypted", "Test a connection before an agent depends on it", "An agent uses only the connections it was given"],
  },
  {
    at: "/sandbox", group: "Studio", title: "Sandbox",
    about: "Bring in an agent built with another framework. See what it does, test it, and add it as a draft.",
    points: ["Each of its tools is matched to an Agent Studio action", "Tests pause at every tool call: nothing real is called"],
  },
  {
    at: "/apps", group: "Work", title: "Apps",
    about: "Open your team's web apps and dashboards inside Agent Studio, next to your agents.",
    points: ["Ask an agent about the app you are looking at"],
  },
  {
    at: "/approvals", group: "Work", title: "Approvals",
    about: "When an agent reaches an action that needs a decision, it pauses here until someone decides.",
    points: [
      "See exactly what would be sent or changed",
      "Approve to let it happen; reject with a note and the agent carries on without it",
    ],
  },
  {
    at: "/runs", group: "Work", title: "Runs",
    about: "Every time an agent ran: what it was asked, each step it took, what it produced and what it cost.",
    points: ["Follow a run live as each step finishes", "Download what it produced"],
  },
  {
    at: "/operations", group: "Oversee", title: "Operations",
    about: "How your agents are doing: success rate, speed, cost, and what needs attention now.",
    points: ["See why runs failed, and which agent is getting worse", "Each agent has its own Health tab"],
  },
  {
    at: "/usage", group: "Oversee", title: "Usage & limits",
    about: "Every model call is counted. Set limits in tokens or dollars, on a key or on one agent.",
    points: ["Tokens and cost by agent, person and model", "At a limit, new model calls stop"],
  },
  {
    at: "/audit", group: "Oversee", title: "Audit trail",
    about: "Who did what, and when. Nothing in it can be edited.",
    points: ["Search and filter by person, category and period", "Export what you have filtered"],
  },
  {
    at: "/members", group: "Workspace", title: "Members",
    about: "Who is in this workspace and what each person may do.",
    points: ["Invite people by email as an admin, builder or approver"],
  },
  {
    at: "/security", group: "Workspace", title: "Security",
    about: "Rules for the whole workspace that no agent can switch off.",
    points: ["Choose what is masked in every run", "Choose who may change connections and apps"],
  },
  {
    at: "/shares", group: "Workspace", title: "Shares",
    about: "Send an agent to someone in another workspace, or accept one sent to you.",
    points: ["It arrives as a draft copy, without connections or credentials"],
  },
  {
    at: ".rl-foot", group: "That's it", title: "You're ready",
    about: "Who you are signed in as, your sign-ins, and this tour again: the compass.",
    points: ["Shrink the menu to icons with the arrow beside the name", "Switch workspace at the top of the menu"],
  },
];
const place = (s: Stop) => document.querySelector<HTMLElement>(s.at.startsWith("/") ? `.rail a[href="${s.at}"]` : s.at);

const remember = () => {
  try {
    localStorage.setItem(SEEN, "true");
  } catch {
    /* a browser that keeps nothing asks again */
  }
};
const seen = () => {
  try {
    return !!localStorage.getItem(SEEN);
  } catch {
    return true;
  }
};

export function TourLauncher() {
  return (
    <button type="button" className="tour-launch-btn" title="Guided tour" aria-label="Guided tour" onClick={() => window.dispatchEvent(new Event(START))}>
      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
        <circle cx="8" cy="8" r="6.5" />
        <path d="M11 5l-2 5-5 2 2-5 5-2z" />
      </svg>
    </button>
  );
}

const WIDTH = 400;
const PAD = 6;

export function GuidedTour() {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const [stops, setStops] = useState<Stop[]>([]);
  const [at, setAt] = useState(0);
  const [closed, setClosed] = useState(seen);
  const [box, setBox] = useState<{ top: number; left: number; width: number; height: number } | null>(null);
  const card = useRef<HTMLDivElement>(null);
  const stop = stops[at];
  // Only where people land: never over a link someone was sent, such as an approval.
  const welcome = !closed && !stop && pathname === "/agents";

  const close = useCallback(() => {
    remember();
    setClosed(true);
    setStops([]);
  }, []);
  const start = useCallback(() => {
    setStops(STOPS.filter(place));
    setAt(0);
  }, []);

  useEffect(() => {
    window.addEventListener(START, start);
    return () => window.removeEventListener(START, start);
  }, [start]);

  const last = at === stops.length - 1;
  const next = () => (last ? close() : setAt(at + 1));

  useEffect(() => {
    if (!stop && !welcome) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
      else if (stop && e.key === "ArrowRight") next();
      else if (stop && e.key === "ArrowLeft" && at > 0) setAt(at - 1);
      else return;
      e.preventDefault();
    };
    window.addEventListener("keydown", key);
    return () => window.removeEventListener("keydown", key);
  });

  useLayoutEffect(() => {
    if (!stop) return;
    const measure = () => {
      const r = place(stop)?.getBoundingClientRect();
      if (r) setBox({ top: r.top - PAD, left: r.left - PAD, width: r.width + PAD * 2, height: r.height + PAD * 2 });
    };
    place(stop)?.scrollIntoView({ block: "nearest" });
    measure();
    window.addEventListener("resize", measure);
    window.addEventListener("scroll", measure, true);
    return () => {
      window.removeEventListener("resize", measure);
      window.removeEventListener("scroll", measure, true);
    };
  }, [stop]);

  // Whoever uses the keyboard goes on from the card at every stop.
  useEffect(() => {
    if (stop) card.current?.focus();
  }, [stop]);

  if (welcome)
    return (
      <div className="tour-modal-backdrop">
        <div className="tour-welcome-panel panel" role="dialog" aria-modal="true" aria-labelledby="tour-welcome">
          <div className="tour-welcome-ticks" />
          <div className="eyebrow" style={{ color: "var(--ok)" }}>
            Welcome to Agent Studio
          </div>
          <h2 id="tour-welcome" className="tour-welcome-title">
            Agents that do real work, with people in control
          </h2>
          <p className="tour-welcome-sub">New here? A one-minute tour shows what each part of the menu is for.</p>
          <div className="tour-welcome-foot">
            <button className="btn" onClick={close}>
              Explore on my own
            </button>
            <button className="btn btn-primary" onClick={start} autoFocus>
              Take the tour
            </button>
          </div>
        </div>
      </div>
    );
  if (!stop) return null;

  const height = card.current?.offsetHeight || 340;
  const beside = box ? box.left + box.width + 18 : 320;
  const left = beside + WIDTH > window.innerWidth - 20 ? Math.max(16, (window.innerWidth - WIDTH) / 2) : beside;
  const top = Math.max(24, Math.min(box ? box.top + box.height / 2 - height / 2 : 100, window.innerHeight - height - 24));
  return (
    <div className="tour-active-root">
      <div className="tour-backdrop" onClick={close} />
      {box && <div className="tour-spotlight" style={box} />}
      <div ref={card} tabIndex={-1} className="tour-card panel" style={{ top, left, outline: "none" }} role="dialog" aria-modal="true" aria-labelledby="tour-title">
        <div className="tour-card-head">
          <div className="eyebrow" style={{ color: "var(--ok)", margin: 0 }}>
            {stop.group}
          </div>
          <div className="tour-counter mono">
            {at + 1} of {stops.length}
          </div>
        </div>
        <h3 id="tour-title" className="tour-card-title">
          {stop.title}
        </h3>
        <p className="tour-card-desc">{stop.about}</p>
        <div className="tour-highlights">
          {stop.points.map((p) => (
            <div key={p} className="tour-hl-item">
              <span className="tour-hl-bullet" />
              <span>{p}</span>
            </div>
          ))}
        </div>
        {stop.at.startsWith("/") && pathname !== stop.at && (
          <div className="tour-jump-row">
            <button className="btn btn-ghost tour-jump-btn" onClick={() => navigate(stop.at)}>
              Open {stop.title}
            </button>
          </div>
        )}
        <div className="tour-card-foot">
          <button className="btn btn-sm" onClick={close}>
            Skip
          </button>
          <div className="tour-nav-actions">
            {at > 0 && (
              <button className="btn btn-sm" onClick={() => setAt(at - 1)}>
                Back
              </button>
            )}
            <button className="btn btn-sm btn-primary" onClick={next}>
              {last ? "Finish" : "Next"}
            </button>
          </div>
        </div>
        <div className="tour-keys-hint mono">
          <span>← → to move</span>
          <span>Esc to close</span>
        </div>
      </div>
    </div>
  );
}
