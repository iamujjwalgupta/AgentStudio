import "../../apps/apps.css";
import AppCanvasPage from "@/components/AppCanvasPage";

export const dynamic = "force-dynamic";

export default async function PlatformPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <AppCanvasPage id={id} section="platforms" />;
}
