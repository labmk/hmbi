// Hand a file to the person without navigating (hmkit design/webapp.md §7).
// Installed there is no browser chrome, so an <a href download> or a blob that
// opens inline points the only window at the file and the way back is
// force-quitting the app. Share sheet with a File first (iOS: Save to Files,
// AirDrop, Mail, the app still underneath), then a blob <a download>.
export async function handOver(blob: Blob, name: string): Promise<void> {
  const file = new File([blob], name, { type: blob.type || "application/octet-stream" });
  if (navigator.canShare?.({ files: [file] })) {
    try {
      await navigator.share({ files: [file] });
      return;
    } catch (e: any) {
      // Dismissing the sheet is a decision, not a failure: do not then
      // deliver the file by the other route.
      if (e?.name === "AbortError") return;
    }
  }
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  // Safari cancels an in-flight download whose URL is revoked at once.
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
}
