import type { Env } from "./util";

// Mirror the two stores of original files, including pending and rejected uploads.
// Status is restored from D1. Cards and open-data caches can be regenerated.
export function isBackupMediaKey(key: string): boolean {
  if (/^[A-Za-z0-9_-]+\.[A-Za-z0-9]+$/.test(key)) return true;
  const [root, version, ...parts] = key.split("/");
  return root === "sites" && /^[A-Za-z0-9_-]+$/.test(version) && parts.length > 0 &&
    parts.every((p) => /^[A-Za-z0-9._-]+$/.test(p) && p !== "." && p !== "..");
}

export async function backupMedia(env: Env, url: URL) {
  const list = await env.MEDIA.list({
    cursor: url.searchParams.get("cursor") ?? undefined, limit: 1000, include: ["httpMetadata"],
  });
  return {
    objects: list.objects.filter((o) => isBackupMediaKey(o.key)).map((o) => ({
      key: o.key, size: o.size, etag: o.etag, content_type: o.httpMetadata?.contentType,
    })),
    // A page of cache objects may produce an empty page with a valid next cursor.
    cursor: list.truncated ? list.cursor : null,
  };
}
