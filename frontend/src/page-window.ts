/** A window with nothing but the typeset page, for a second monitor.
 *
 *  The app has no router: the only thing it ever read from the URL was
 *  the token.  This is the second thing.  `?page=<project id>` with an
 *  optional `&document=<name>` opens its standalone PDF reader.
 *  Adding `&format=html` follows that document's HTML builds. The project id
 *  rather than a name, because the id is what every route takes and a
 *  name can be renamed under the window.
 */

const ID = /^[A-Za-z0-9._-]{1,64}$/;

export type PreviewFormat = "pdf" | "html";
export type PageWindowRequest = { projectId: string; document: string; format?: PreviewFormat };

/** What the URL asks for, or null for an ordinary visit. */
export function pageWindowRequest(search: string): PageWindowRequest | null {
  const params = new URLSearchParams(search);
  const projectId = params.get("page") ?? "";
  if (!ID.test(projectId)) return null;
  let document = params.get("document") ?? "";
  // A document is a project-relative path; anything trying to leave is
  // not one, and the server would refuse it anyway.
  if (document.split("/").includes("..") || document.startsWith("/") || document.includes("\\")) document = "";
  if (params.get("format") === "html") return { projectId, document, format: "html" };
  return { projectId, document };
}

/** The URL to open for a project's page, relative to the app's origin. */
export function pageWindowUrl(projectId: string, document: string, format: PreviewFormat = "pdf",
  current?: Pick<Location, "pathname" | "search" | "hash">): string {
  const params = new URLSearchParams(current?.search);
  params.delete("token");
  params.set("page", projectId);
  if (document) params.set("document", document);
  else params.delete("document");
  if (format === "html") params.set("format", format);
  else params.delete("format");
  return `${current?.pathname || "/"}?${params.toString()}${current?.hash || ""}`;
}
