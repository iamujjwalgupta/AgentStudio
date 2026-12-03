import { createBrowserRouter, Navigate, type RouteObject } from "react-router-dom";
import { AgentsPage } from "@/pages/AgentsPage";
import { ApiKeysPage } from "@/pages/ApiKeysPage";
import { ApprovalsPage } from "@/pages/ApprovalsPage";
import { AppsPage } from "@/pages/AppsPage";
import { AppViewerPage } from "@/pages/AppViewerPage";
import { AuditPage } from "@/pages/AuditPage";
import { ConnectionsPage } from "@/pages/ConnectionsPage";
import { LoginPage } from "@/pages/LoginPage";
import { MembersPage } from "@/pages/MembersPage";
import { NotFound } from "@/pages/NotFound";
import { RunsPage } from "@/pages/RunsPage";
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
          // Home is the Agents list, as in the current app.
          { path: "/", element: <Navigate to="/agents" replace /> },
          { path: "/agents", element: <AgentsPage /> },
          { path: "/skills", element: <SkillsPage /> },
          { path: "/connections", element: <ConnectionsPage /> },
          { path: "/apps", element: <AppsPage /> },
          { path: "/apps/:id", element: <AppViewerPage /> },
          { path: "/approvals", element: <ApprovalsPage /> },
          { path: "/runs", element: <RunsPage /> },
          { path: "/members", element: <MembersPage /> },
          { path: "/api-keys", element: <ApiKeysPage /> },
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
