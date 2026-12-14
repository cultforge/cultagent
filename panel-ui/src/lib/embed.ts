/**
 * Embed mode for the CultForge launcher, which frames the panel at
 * /panel/dashboard?embed=1&theme=dark|light. Read once at startup and kept in
 * sessionStorage, so in-panel navigation and iframe reloads stay embedded.
 */
const KEY = "cf-embed";
const params = new URLSearchParams(window.location.search);
const stored = (() => {
  try {
    return JSON.parse(sessionStorage.getItem(KEY) || "null") as { theme?: string } | null;
  } catch {
    return null;
  }
})();

const asked = params.get("embed");
export const EMBED = asked === "1" || (asked !== "0" && stored != null);
const themeParam = params.get("theme");
export const THEME: "dark" | "light" = (themeParam ?? stored?.theme) === "light" ? "light" : "dark";

try {
  if (EMBED) sessionStorage.setItem(KEY, JSON.stringify({ theme: THEME }));
  else sessionStorage.removeItem(KEY);
} catch {
  /* storage can be blocked in a third-party frame; the flags above still hold for this load */
}

export function applyEmbed(root: HTMLElement = document.documentElement) {
  root.dataset.theme = THEME;
  if (EMBED) root.dataset.embed = "1";
}
