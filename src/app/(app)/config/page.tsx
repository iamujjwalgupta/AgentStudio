import "../agents/agents.css";
import "./config.css";
import { requireUser } from "@/lib/auth";
import BriefFieldsManager from "@/components/BriefFieldsManager";

export const dynamic = "force-dynamic";

/** The values the Brief step offers for an agent's classification fields. Admins only. */
export default async function ConfigPage() {
  const u = await requireUser();
  if (!u.isOwner && u.role !== "admin") {
    return (
      <div className="page">
        <div className="eyebrow">Workspace</div>
        <h1>Config</h1>
        <p className="sub">Only workspace admins can change these lists. Ask an admin of {u.orgName} to add a value you need.</p>
      </div>
    );
  }
  return <BriefFieldsManager />;
}
