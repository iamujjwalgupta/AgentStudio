import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { RouterProvider } from "react-router-dom";
import { router } from "./app/router";
import "./styles/globals.css";
import "./styles/rail.css";
import "./styles/agents.css";
import "./styles/export.css";
import "./styles/shares.css";
import "./styles/approvals.css";
import "./styles/runs.css";
import "./styles/results.css";
import "./styles/members.css";
import "./styles/api-keys.css";
import "./styles/audit.css";
import "./styles/usage.css";
import "./styles/operations.css";
import "./styles/notifications.css";
import "./styles/runtimes.css";
import "./styles/timezone.css";
import "./styles/connections.css";
import "./styles/skills.css";
import "./styles/apps.css";
import "./styles/sandbox.css";
import "./styles/deliverable.css";
import "./styles/builder.css";
import "./styles/chat.css";
import "./styles/login.css";
import "./styles/identity.css";
import "./styles/app.css";

const queryClient = new QueryClient({
  defaultOptions: { queries: { retry: 1, refetchOnWindowFocus: false } },
});

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  </StrictMode>,
);
