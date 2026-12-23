import { createBrowserRouter, Navigate, type RouteObject } from "react-router-dom";
import { AgentPage } from "@/pages/AgentPage";
import { NewAgentPage } from "@/pages/NewAgentPage";
import { ChatPage } from "@/pages/ChatPage";
import { AgentsPage } from "@/pages/AgentsPage";
import { ApiKeysPage } from "@/pages/ApiKeysPage";
import { ApprovalsPage } from "@/pages/ApprovalsPage";
import { AppsPage } from "@/pages/AppsPage";
import { AppViewerPage } from "@/pages/AppViewerPage";
import { AuditPage } from "@/pages/AuditPage";
import { ConnectionsPage } from "@/pages/ConnectionsPage";
import { DeliverablePage } from "@/pages/DeliverablePage";
import { LoginPage } from "@/pages/LoginPage";
import { MembersPage } from "@/pages/MembersPage";
import { NotFound } from "@/pages/NotFound";
import { RunFormPage } from "@/pages/RunFormPage";
import { RunPage } from "@/pages/RunPage";
import { RunsPage } from "@/pages/RunsPage";
import { SandboxPage } from "@/pages/SandboxPage";
import { SecurityPage } from "@/pages/SecurityPage";
import { SharesPage } from "@/pages/SharesPage";
import { SkillsPage } from "@/pages/SkillsPage";
import { StatusPage } from "@/pages/StatusPage";
import { UsagePage } from "@/pages/UsagePage";
import { AppShell } from "./AppShell";
import { RequireAuth } from "./RequireAuth";

export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  {
    // Everything else needs a signed-in person.
    element: <RequireAuth />,
    children: [
      {
        element: <AppShell />,
        children: [
          // Home is the Agents list.
          { path: "/", element: <Navigate to="/agents" replace /> },
          { path: "/agents", element: <AgentsPage /> },
          { path: "/agents/new", element: <NewAgentPage /> },
          { path: "/agents/:id", element: <AgentPage /> },
          { path: "/skills", element: <SkillsPage /> },
          { path: "/connections", element: <ConnectionsPage /> },
          { path: "/sandbox", element: <SandboxPage /> },
          // The framework pages became one Sandbox; old links land on it with that framework's examples.
          { path: "/sandbox/google-adk", element: <Navigate to="/sandbox?framework=adk" replace /> },
          { path: "/sandbox/langchain", element: <Navigate to="/sandbox?framework=langchain" replace /> },
          { path: "/sandbox/openai", element: <Navigate to="/sandbox?framework=openai" replace /> },
          { path: "/sandbox/foundry", element: <Navigate to="/sandbox?framework=foundry" replace /> },
          { path: "/apps", element: <AppsPage /> },
          { path: "/apps/:id", element: <AppViewerPage /> },
          { path: "/approvals", element: <ApprovalsPage /> },
          { path: "/runs", element: <RunsPage /> },
          { path: "/runs/:id", element: <RunPage /> },
          { path: "/agents/:id/run", element: <RunFormPage /> },
          { path: "/agents/:id/chat", element: <ChatPage /> },
          { path: "/deliverables/:id", element: <DeliverablePage /> },
          { path: "/members", element: <MembersPage /> },
          { path: "/api-keys", element: <ApiKeysPage /> },
          { path: "/security", element: <SecurityPage /> },
          { path: "/audit", element: <AuditPage /> },
          { path: "/usage", element: <UsagePage /> },
          // Spend became Usage & limits; old links and bookmarks land there.
          { path: "/spend", element: <Navigate to="/usage" replace /> },
          { path: "/shares", element: <SharesPage /> },
          { path: "/status", element: <StatusPage /> },
          { path: "*", element: <NotFound /> },
        ],
      },
    ],
  },
];

export const router = createBrowserRouter(routes);
