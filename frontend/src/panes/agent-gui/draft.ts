import type { get } from "../../store";

// Page-local only. Files and quoted source never go into browser storage.
export type Attachment = { name: string; file?: File; path?: string; error?: string };
export type Draft = { provider: string; text: string; files: Attachment[]; selection: Selection };
export type Selection = ReturnType<typeof get>["selected"];
