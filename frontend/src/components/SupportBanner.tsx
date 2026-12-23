import { Link } from "react-router-dom";
import { useSupportAccess } from "@/api/identity";

/** Tells the workspace's owner that a platform administrator asks to read its runs. */
export function SupportBanner({ owner }: { owner: boolean }) {
  const support = useSupportAccess(owner);
  const waiting = support.data?.requests?.find((r) => r.status === "requested");
  if (!owner || !waiting) return null;
  return (
    <div className="invite-bar" role="region" aria-label="Request to read runs">
      <div className="invite-row">
        <div>
          <span className="eyebrow">Your decision</span>
          <div>
            <strong>{waiting.requestedBy}</strong>, who runs this platform, asks to read this workspace&rsquo;s runs:{" "}
            {waiting.reason}
          </div>
        </div>
        <Link className="btn btn-primary" to="/identity#support">
          Review
        </Link>
      </div>
    </div>
  );
}
