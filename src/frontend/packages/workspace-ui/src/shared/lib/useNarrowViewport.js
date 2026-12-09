import { useEffect, useState } from "react";

const NARROW_QUERY = "(max-width: 767px)";
// Tablets in portrait (768–1023px) and landscape phones should use an overlay sidebar drawer
// instead of reserving 320px permanently and crushing the reading/studio canvas.
const COMPACT_QUERY = "(max-width: 1023px)";
// Below 900px wide (phones + iPad portrait) or very short landscape viewports (phone landscape),
// multi-column Mosaic splits squeeze panels into unusable slivers — switch to single-pane tabs.
const SINGLE_PANE_QUERY = "(max-width: 899px), (max-height: 520px)";

function matchesMedia(query) {
  return typeof window !== "undefined" && typeof window.matchMedia === "function" && window.matchMedia(query).matches;
}

function useMediaQuery(query) {
  const [matches, setMatches] = useState(() => matchesMedia(query));
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return undefined;
    const mediaQuery = window.matchMedia(query);
    const update = () => setMatches(mediaQuery.matches);
    update();
    mediaQuery.addEventListener("change", update);
    return () => mediaQuery.removeEventListener("change", update);
  }, [query]);
  return matches;
}

// jsdom (tests) has no matchMedia; treat that as a wide screen.
export function matchesNarrowViewport() {
  return matchesMedia(NARROW_QUERY);
}

export function matchesCompactViewport() {
  return matchesMedia(COMPACT_QUERY);
}

export function matchesSinglePaneViewport() {
  return matchesMedia(SINGLE_PANE_QUERY);
}

/** True below Tailwind's `md` breakpoint (phones). */
export function useNarrowViewport() {
  return useMediaQuery(NARROW_QUERY);
}

/** True below Tailwind's `lg` breakpoint (phones and tablets in portrait), where the sidebar overlays. */
export function useCompactViewport() {
  return useMediaQuery(COMPACT_QUERY);
}

/** True when the viewport is too narrow or short for comfortable multi-pane Mosaic splits. */
export function useSinglePaneViewport() {
  return useMediaQuery(SINGLE_PANE_QUERY);
}
