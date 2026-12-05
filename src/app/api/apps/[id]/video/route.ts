import { mediaRoutes } from "@/lib/app-media-store";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

/** An app's demo video: see lib/app-media-store. */
export const { GET, PUT, POST, DELETE } = mediaRoutes("video");
