type PrivatePhotoEnv = {
  NOTION_TOKEN: string;
  MEAL_PHOTOS_ABORT_SIGNAL?: AbortSignal;
  MEAL_PHOTOS_MARK_WRITE?: () => void;
};

// A stable, opaque name lets a repeated run recognize a Notion-hosted file.
// Never copy the original path, filename or a signed URL into this name.
export async function privatePhotoName(id: string) {
  const bytes = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(id));
  return "meal-" + Array.from(new Uint8Array(bytes), b => b.toString(16).padStart(2, "0")).join("") + ".jpg";
}

// Strip APP and comment segments (including EXIF, GPS, XMP and IPTC).
// Keep entropy-coded scans intact, including byte-stuffing and restart markers.
export function stripJpegMetadata(bytes: Uint8Array) {
  const invalid = () => { throw new Error("invalid_meal_preview"); };
  if (bytes[0] !== 255 || bytes[1] !== 216) invalid();
  const clean = new Uint8Array(bytes.length);
  clean.set(bytes.subarray(0, 2));
  let offset = 2, written = 2, scan = false;
  while (offset < bytes.length) {
    const start = offset;
    if (bytes[offset++] !== 255) invalid();
    while (bytes[offset] === 255) offset++;
    const type = bytes[offset++];
    if (type === 217 && scan) {
      clean.set([255, 217], written);
      return clean.slice(0, written + 2);
    }
    const length = (bytes[offset] << 8) + bytes[offset + 1];
    if (length < 2 || offset + length > bytes.length) invalid();
    offset += length;
    if ((type >= 224 && type <= 239) || type === 254) continue;
    if (type === 218) {
      scan = true;
      while (offset < bytes.length) {
        if (bytes[offset] !== 255) { offset++; continue; }
        const next = bytes[offset + 1];
        if (next !== 0 && !(next >= 208 && next <= 215)) break;
        offset += 2;
      }
    }
    clean.set(bytes.subarray(start, offset), written);
    written += offset - start;
  }
  throw new Error("incomplete_meal_preview");
}

export async function attachPrivatePhoto(
  env: PrivatePhotoEnv, dropboxToken: string, entry: { id: string; rev?: string }, name: string,
) {
  const post = async (url: string, headers: Record<string, string>, body?: BodyInit) => {
    const deadline = AbortSignal.timeout(30_000);
    const signal = env.MEAL_PHOTOS_ABORT_SIGNAL
      ? AbortSignal.any([env.MEAL_PHOTOS_ABORT_SIGNAL, deadline]) : deadline;
    const response = await fetch(url, { method: "POST", redirect: "manual", headers, body, signal });
    if (!response.ok) throw new Error("private_attachment_failed");
    return response;
  };

  // Ask Dropbox for a bounded, oriented JPEG. Unsupported formats fail closed.
  const preview = await post("https://content.dropboxapi.com/2/files/get_thumbnail_v2", {
    Authorization: "Bearer " + dropboxToken,
    "Dropbox-API-Arg": JSON.stringify({
      resource: { ".tag": "path", path: entry.id }, format: "jpeg", size: "w1024h768", mode: "strict",
    }),
  });
  const result = JSON.parse(preview.headers.get("Dropbox-API-Result") ?? "{}");
  if (result.file_metadata?.id !== entry.id || !entry.rev || result.file_metadata.rev !== entry.rev) {
    throw new Error("meal_revision_changed");
  }
  const jpeg = stripJpegMetadata(new Uint8Array(await preview.arrayBuffer()));
  const form = new FormData();
  form.append("file", new Blob([jpeg], { type: "image/jpeg" }), name);

  const api = "https://api.notion.com/v1/file_uploads";
  const auth = { Authorization: "Bearer " + env.NOTION_TOKEN, "Notion-Version": "2025-09-03" };
  env.MEAL_PHOTOS_MARK_WRITE?.();
  const create = await post(api, { ...auth, "Content-Type": "application/json" },
    JSON.stringify({ mode: "single_part", filename: name, content_type: "image/jpeg" }));
  const { id } = await create.json() as { id: string };
  if (!/^[0-9a-f-]{36}$/i.test(id)) throw new Error("invalid_meal_upload_id");
  const upload = await post(api + "/" + id + "/send", auth, form);
  const uploaded = await upload.json() as { id: string; status: string };
  if (uploaded.id !== id || uploaded.status !== "uploaded") throw new Error("meal_upload_incomplete");
  return { name, type: "file_upload" as const, file_upload: { id } };
}
