import { createBrowserRouter, Navigate, type RouteObject } from "react-router-dom";
import { AccountPage } from "@/pages/AccountPage";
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
import { IdentityPage } from "@/pages/IdentityPage";
import { LoginPage } from "@/pages/LoginPage";
import { MembersPage } from "@/pages/MembersPage";
import { NotFound } from "@/pages/NotFound";
import { ActivityPage } from "@/pages/platform/ActivityPage";
import { AdminsPage } from "@/pages/platform/AdminsPage";
import { HealthPage } from "@/pages/platform/HealthPage";
import { PeoplePage } from "@/pages/platform/PeoplePage";
import { PlatformShell } from "@/pages/platform/PlatformShell";
import { PoliciesPage } from "@/pages/platform/PoliciesPage";
import { WorkspacePage } from "@/pages/platform/WorkspacePage";
import { WorkspacesPage } from "@/pages/platform/WorkspacesPage";
import { NotificationsPage } from "@/pages/NotificationsPage";
import { OperationsPage } from "@/pages/OperationsPage";
import { RunFormPage } from "@/pages/RunFormPage";
import { RunPage } from "@/pages/RunPage";
import { RunsPage } from "@/pages/RunsPage";
import { SandboxPage } from "@/pages/SandboxPage";
import { SecurityPage } from "@/pages/SecurityPage";
import { SharesPage } from "@/pages/SharesPage";
import { RuntimesPage } from "@/pages/RuntimesPage";
import { SkillsPage } from "@/pages/SkillsPage";
import { StatusPage } from "@/pages/StatusPage";
import { TimeZonePage } from "@/pages/TimeZonePage";
import { UsagePage } from "@/pages/UsagePage";
import { AppShell } from "./AppShell";
import { RequireAuth } from "./RequireAuth";

export const routes: RouteObject[] = [
  { path: "/login", element: <LoginPage /> },
  {
    // The platform's administration. Outside RequireAuth: its administrators may have no workspace to open.
    path: "/platform",
    element: <PlatformShell />,
    children: [
      { index: true, element: <Navigate to="/platform/workspaces" replace /> },
      { path: "workspaces", element: <WorkspacesPage /> },
      { path: "workspaces/:id", element: <WorkspacePage /> },
      { path: "people", element: <PeoplePage /> },
      { path: "policies", element: <PoliciesPage /> },
      { path: "admins", element: <AdminsPage /> },
      { path: "activity", element: <ActivityPage /> },
      { path: "health", element: <HealthPage /> },
      { path: "*", element: <NotFound /> },
    ],
  },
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
          { path: "/identity", element: <IdentityPage /> },
          { path: "/account", element: <AccountPage /> },
          { path: "/audit", element: <AuditPage /> },
          { path: "/usage", element: <UsagePage /> },
          { path: "/notifications", element: <NotificationsPage /> },
          { path: "/runtime", element: <RuntimesPage /> },
          { path: "/timezone", element: <TimeZonePage /> },
          { path: "/operations", element: <OperationsPage /> },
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
