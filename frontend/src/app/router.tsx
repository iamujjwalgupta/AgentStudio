import { createBrowserRouter, type RouteObject } from "react-router-dom";
import { LoginPage } from "@/pages/LoginPage";
import { NotFound } from "@/pages/NotFound";
import { StatusPage } from "@/pages/StatusPage";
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
          { path: "/", element: <StatusPage /> },
          { path: "*", element: <NotFound /> },
        ],
      },
    ],
  },
];

export const router = createBrowserRouter(routes);
