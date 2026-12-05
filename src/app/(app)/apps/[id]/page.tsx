import "../apps.css";
import AppCanvasPage from "@/components/AppCanvasPage";

export const dynamic = "force-dynamic";

export default async function AppPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AppCanvasPage id={id} section="apps" />;
}
