import { createBrowserRouter } from "react-router-dom";
import { NotFound } from "@/pages/NotFound";
import { StatusPage } from "@/pages/StatusPage";
import { AppShell } from "./AppShell";

export const routes = [
  {
    element: <AppShell />,
    children: [
      { path: "/", element: <StatusPage /> },
      { path: "*", element: <NotFound /> },
    ],
  },
];

export const router = createBrowserRouter(routes);
