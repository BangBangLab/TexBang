import type { Mark } from "./geometry";

export const annotation: Mark = {
  id: "example", revision: 1, document: "main.tex", author: "user", comment: null,
  status: "open", purpose: "revision", ranges: [], round: 1, created: 0, quote: "",
  suggestion: "", resolved: {}, messages: [], history: [], canSuggest: false, canRevise: true,
  canDelete: true, canInstruct: true, needsConfirmation: false,
};
