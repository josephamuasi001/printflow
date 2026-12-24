import { useEffect, useState } from "react";

import { myPicture } from "../api/auth";
import { employeePicture } from "../api/employees";
import { dataUrl } from "../utils/files";

/** "Kofi Mensah" -> "KM" (shown when there is no picture). */
export function initials(name: string): string {
  return name
    .trim()
    .split(/\s+/)
    .slice(0, 2)
    .map((part) => part[0]?.toUpperCase() ?? "")
    .join("");
}

// Pictures already fetched this session, by whose and which version (memory only).
const loaded = new Map<string, string>();

interface Props {
  name: string;
  /** null/undefined: no picture, initials are shown. */
  photoVersion?: string | null;
  /** "me": your own picture; otherwise an employee id (Owner/Admin only). */
  whose: "me" | string;
  className?: string;
}

/**
 * I2: a round avatar: the picture the Owner/Admin set, or the initials. The
 * picture is fetched with the session (never a plain URL) and kept only in
 * memory; a new version fetches it again.
 */
export function Avatar({ name, photoVersion, whose, className = "avatar avatar--blue" }: Props) {
  const key = photoVersion ? `${whose}:${photoVersion}` : null;
  const [src, setSrc] = useState<string | null>(key ? (loaded.get(key) ?? null) : null);

  useEffect(() => {
    if (!key) {
      setSrc(null);
      return undefined;
    }
    const known = loaded.get(key);
    if (known) {
      setSrc(known);
      return undefined;
    }
    let active = true;
    setSrc(null);
    (whose === "me" ? myPicture() : employeePicture(whose))
      .then(dataUrl)
      .then((url) => {
        loaded.set(key, url);
        if (active) setSrc(url);
      })
      .catch(() => active && setSrc(null)); // initials stay
    return () => {
      active = false;
    };
  }, [key, whose]);

  return (
    <span className={src ? `${className} avatar--picture` : className} aria-hidden="true">
      {src ? <img src={src} alt="" /> : initials(name)}
    </span>
  );
}
