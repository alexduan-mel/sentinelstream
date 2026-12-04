import { useEffect, useState } from "react";

/** Below this width (a phone, or a very narrow window) pages switch to their one-column layouts:
 *  the top bar puts its tabs on a row of their own, and the Filings list is a stack of rows. */
export const NARROW_PX = 768;

export function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => window.innerWidth < NARROW_PX);
  useEffect(() => {
    const onResize = () => setNarrow(window.innerWidth < NARROW_PX);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);
  return narrow;
}
