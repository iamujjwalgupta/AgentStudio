import "../agents/agents.css";
import "../agents/builder.css";
import "./apps.css";
import { requireUser } from "@/lib/auth";
import { listApps } from "@/lib/apps";
import { briefOptions } from "@/lib/brief-options";
import AppsHub from "@/components/AppsHub";

export const dynamic = "force-dynamic";

export default async function AppsPage() {
  const u = await requireUser();
  const [apps, options] = await Promise.all([listApps(u.orgId, "apps"), briefOptions(u.orgId)]);

  return <AppsHub section="apps" initialApps={apps} briefOptions={options} timezone={u.timezone || "UTC"} />;
}
