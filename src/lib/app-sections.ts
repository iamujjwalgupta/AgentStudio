/**
 * Apps and Platforms are one kind of thing, kept on two pages: each app row
 * says which page it belongs to (apps.section). Safe to import in the browser.
 */
export type AppSection = "apps" | "platforms";

export const APP_SECTIONS: Record<
  AppSection,
  { label: string; one: string; many: string; path: string; blurb: string; empty: string }
> = {
  apps: {
    label: "Apps",
    one: "app",
    many: "apps",
    path: "/apps",
    blurb: "Your team's web apps, dashboards and agent front-ends, opened inside Agent Studio beside your agents.",
    empty: "Add a web app, dashboard or agent front-end by its address, and open it here beside your agents.",
  },
  platforms: {
    label: "Platforms",
    one: "platform",
    many: "platforms",
    path: "/platforms",
    blurb: "Your enterprise platforms, opened inside Agent Studio beside your agents.",
    empty: "Add a platform by its address, and open it here beside your agents.",
  },
};

/** Anything that is not "platforms" (including rows from before the column) is on Apps. */
export const sectionOf = (v: unknown): AppSection => (v === "platforms" ? "platforms" : "apps");
