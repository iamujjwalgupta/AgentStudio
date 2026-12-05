import { notFound, redirect } from "next/navigation";
import { requireUser } from "@/lib/auth";
import { getApp, listApps } from "@/lib/apps";
import { APP_SECTIONS, sectionOf, type AppSection } from "@/lib/app-sections";
import { q } from "@/lib/db";
import AppCanvasViewer from "@/components/AppCanvasViewer";

/**
 * One app open inside Agent Studio, for /apps/[id] and /platforms/[id]. An app
 * reached under the other page's address is sent to its own, so the rail marks
 * the page it is listed on.
 */
export default async function AppCanvasPage({ id, section }: { id: string; section: AppSection }) {
  const u = await requireUser();

  const app = await getApp(u.orgId, id);
  if (!app) {
    notFound();
  }
  const own = sectionOf(app.section);
  if (own !== section) redirect(`${APP_SECTIONS[own].path}/${encodeURIComponent(id)}`);

  const availableApps = await listApps(u.orgId, own);
  let availableAgents: { id: string; name: string; archetype?: string; description?: string }[] = [];
  try {
    availableAgents = await q<{ id: string; name: string; archetype: string; description: string }>(
      `select id, name, archetype, description from agents where org_id = $1 order by name asc`,
      [u.orgId]
    );
  } catch (err) {
    console.warn("Could not query agents for canvas assistant:", err);
  }

  return <AppCanvasViewer app={app} availableApps={availableApps} availableAgents={availableAgents} />;
}
