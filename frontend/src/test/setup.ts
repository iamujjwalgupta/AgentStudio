import { cleanup, configure } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";

// findBy… and waitFor wait up to 5 s (the default is 1 s). With every test file
// starting its own jsdom in parallel, the first render in a file can take 2-4 s on
// a busy machine; a real failure still fails, only later.
configure({ asyncUtilTimeout: 5000 });

// jsdom lays nothing out, so it has no scrollIntoView; browsers all do.
Element.prototype.scrollIntoView ??= () => {};
// Nor media queries (the sign-in page asks about reduced motion) or a canvas to draw on.
window.matchMedia ??= (query: string) =>
  ({
    matches: false,
    media: query,
    onchange: null,
    addListener: () => {},
    removeListener: () => {},
    addEventListener: () => {},
    removeEventListener: () => {},
    dispatchEvent: () => false,
  }) as MediaQueryList;
HTMLCanvasElement.prototype.getContext = (() => null) as typeof HTMLCanvasElement.prototype.getContext;

// Someone who has been here before: the welcome is for a first visit (GuidedTour.test.tsx).
beforeEach(() => localStorage.setItem("agent-studio.tour-completed", "true"));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  // A replaced global (location, URL …) is put back even when its test failed half way.
  vi.unstubAllGlobals();
  // Pages remember choices (a layout, a tab) in the browser: no test inherits another's.
  localStorage.clear();
  sessionStorage.clear();
});
