/**
 * Embed mode for the CultForge launcher, which frames the panel at
 * /panel/dashboard?embed=1&theme=dark|light. Read once at startup and kept in
 * sessionStorage, so in-panel navigation and iframe reloads stay embedded.
 */
const KEY = "cf-embed";
const params = new URLSearchParams(window.location.search);
const stored = (() => {
  try {
    return JSON.parse(sessionStorage.getItem(KEY) || "null") as { theme?: string; remote?: boolean } | null;
  } catch {
    return null;
  }
})();

const asked = params.get("embed");
const askedRemote = params.get("remote");
/** Relayed through api.cultforge.com for the launcher on another PC; implies embed. */
export const REMOTE = askedRemote === "1" || (askedRemote !== "0" && asked !== "0" && Boolean(stored?.remote));
export const EMBED = REMOTE || asked === "1" || (asked !== "0" && stored != null);
const themeParam = params.get("theme");
export const THEME: "dark" | "light" = (themeParam ?? stored?.theme) === "light" ? "light" : "dark";

try {
  if (EMBED) sessionStorage.setItem(KEY, JSON.stringify(REMOTE ? { theme: THEME, remote: true } : { theme: THEME }));
  else sessionStorage.removeItem(KEY);
} catch {
  /* storage can be blocked in a third-party frame; the flags above still hold for this load */
}

export function applyEmbed(root: HTMLElement = document.documentElement) {
  root.dataset.theme = THEME;
  if (EMBED) root.dataset.embed = "1";
}
