import { useEffect } from "react";

/**
 * PrintFlow is a desktop app, not a web page: reloading it would sign
 * everyone out (sessions live only in memory, on purpose) and lose whatever
 * was being typed. So the browser's reload keys do nothing here:
 * F5, Ctrl+R, Ctrl+Shift+R, Ctrl+F5 and the keyboard's Refresh key.
 */
export function isReloadKey(event: Pick<KeyboardEvent, "key" | "ctrlKey" | "metaKey">): boolean {
  const key = event.key.toLowerCase();
  if (key === "f5" || key === "browserrefresh") return true;
  return (event.ctrlKey || event.metaKey) && key === "r";
}

export function useBlockReload(): void {
  useEffect(() => {
    const block = (event: KeyboardEvent) => {
      if (isReloadKey(event)) {
        event.preventDefault();
        event.stopPropagation();
      }
    };
    // Capture phase: before any input or dialog on the page sees the key.
    window.addEventListener("keydown", block, true);
    return () => window.removeEventListener("keydown", block, true);
  }, []);
}
