export function safeExternalUrl(raw: string | null | undefined): string {
  if (!raw) return "#";
  try {
    const parsed = new URL(raw, "https://example.invalid");
    if (parsed.protocol === "http:" || parsed.protocol === "https:") {
      return parsed.href;
    }
  } catch {
    return "#";
  }
  return "#";
}
