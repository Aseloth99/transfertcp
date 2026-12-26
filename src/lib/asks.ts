import type { Ask } from "./api";

/** The drawing each kind of question gets. */
export const ASK_ICON: Record<Ask["kind"], string> = { file: "download", offer: "download", text: "text", certificate: "key", plain: "warning", message: "text" };
