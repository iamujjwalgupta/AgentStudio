import { mediaRoutes } from "@/lib/app-media-store";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** An app's presentation (PDF, or a PowerPoint for the web / Google Slides link): see lib/app-media-store. */
export const { GET, PUT, POST, DELETE } = mediaRoutes("deck");
