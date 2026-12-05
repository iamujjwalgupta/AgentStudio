import "../agents/agents.css";
import "../agents/builder.css";
import "../apps/apps.css";
import { requireUser } from "@/lib/auth";
import { listApps } from "@/lib/apps";
import { briefOptions } from "@/lib/brief-options";
import AppsHub from "@/components/AppsHub";

export const dynamic = "force-dynamic";

/** The Apps page's design and tools, for the workspace's platforms. */
export default async function PlatformsPage() {
  const u = await requireUser();
  const [apps, options] = await Promise.all([listApps(u.orgId, "platforms"), briefOptions(u.orgId)]);

  return <AppsHub section="platforms" initialApps={apps} briefOptions={options} timezone={u.timezone || "UTC"} />;
}
