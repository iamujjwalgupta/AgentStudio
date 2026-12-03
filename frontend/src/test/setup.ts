import { cleanup, configure } from "@testing-library/react";
import { afterEach, vi } from "vitest";

// findBy… and waitFor wait up to 5 s (the default is 1 s). With every test file
// starting its own jsdom in parallel, the first render in a file can take 2-4 s on
// a busy machine; a real failure still fails, only later.
configure({ asyncUtilTimeout: 5000 });

// jsdom lays nothing out, so it has no scrollIntoView; browsers all do.
Element.prototype.scrollIntoView ??= () => {};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  // A replaced global (location, URL …) is put back even when its test failed half way.
  vi.unstubAllGlobals();
  // Pages remember choices (a layout, a tab) in the browser: no test inherits another's.
  localStorage.clear();
  sessionStorage.clear();
});
