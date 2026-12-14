import { absolutePath, copyText } from "../copy-path";
import { optional } from "../Boundary";
import {
  Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState,
} from "react";
import { pick, useLocale, usePick } from "../i18n";
import { toShell } from "../viewport";
import { atPointer, claimsRightClick, type Wanted, under, useOnScreen } from "../place-menu";
import { useDismiss } from "../useDismiss";
import { FileIcon, FolderIcon } from "./FileIcon";
import { Button, IconButton } from "../ui/Button";
import { Field, Heading, Input, Pressable } from "../ui/controls";
import { Menu, MenuDivider, MenuItem } from "../ui/Menu";
import {
  ChevronDownIcon, ChevronRightIcon, FolderIcon as FolderGlyph, MoreIcon, PlusIcon, SearchIcon, UploadIcon,
} from "../ui/icons";
import { countFiles } from "../tree";
import { useOpenFolders } from "./open-folders";
import { NX_PATH, iconFor, isBib, isData, isScript } from "./file-kinds";
import api, { type TreeNode } from "../api";
import { listedAsItself, setNotShared, toggledFor } from "../not-shared";
import { readStored } from "../appearance";
import { download, downloadPdf } from "../chrome";
import { get, set, useStore } from "../store";
import { sizeOf } from "../size";
import {
  ancestorsOf,
  collisions,
  isInside,
  search as searchTree,
  tabStopFor,
} from "../tree";
import { type Staging } from "./UploadStaging";
// Both open on a deliberate action and neither is on the first paint,
// so a first visit does not download either.
const UploadStaging = lazy(() => import("./UploadStaging"));
import { whatDidNotLand } from "../upload-report";
import FolderChooser from "./FolderChooser";
const PapersChooser = lazy(() => import("./PapersChooser"));
const FileCard = optional("FileCard", () => import("./FileCard"));

/** A row's box, as the card that opens beside it needs it. */
type Anchor = { left: number; top: number; bottom: number; width: number };

/** Whether this browser points with something that can hover.  A tablet
 *  reports no hover, and there a tap that focuses a row must open nothing
 *  it cannot dismiss; the row's actions button opens the file instead. */
const CAN_HOVER = typeof window !== "undefined" && window.matchMedia?.("(hover: hover)").matches;
const CARD_DELAY = 400;

/** 13px is the width of a Source Sans lowercase n at 13px, so indentation
 *  reads as a typographic quad rather than an arbitrary gap. */
const INDENT = 16;
/** How far left of its ⋯ button the row menu starts, the shell pixels
 *  `under` takes as the menu's width when it right-aligns it. */
const KEBAB_REACH = 184;

/** The drop target that is not a row.  The project root has no node of its
 *  own, which is also why nothing could be created there until now. */
/** Marks a drag that started in this tree, so a row being moved is not
 *  mistaken for a file being dragged in from the desktop.  The two drops
 *  land on the same handlers and mean opposite things.
 *
 *  Chromium will not let `getData` be read during `dragover` -- only the
 *  type list is visible there -- so whether a move is legal is decided from
 *  `dragging`, and the authoritative path is read from the event at drop.
 *  A drag from another window has no `dragging` and simply does nothing. */

const ROOT_DROP = "\u0000root";

function splitName(name: string): [string, string] {
  const dot = name.lastIndexOf(".");
  if (dot <= 0) return [name, ""];
  return [name.slice(0, dot), name.slice(dot)];
}

export default function FileTree({
  onOpen,
  onRefresh,
  onRename,
  onDuplicate,
  onDeleted,
  onHistory,
  onPreview,
  onUnpreview,
  onAskAbout,
  onRunScript,
}: {
  onOpen: (path: string) => void;
  onRefresh: () => void;
  /** A file has a new name: whatever holds it open needs to know. */
  onRename?: (from: string, to: string) => void;
  /** Copy a file beside itself.  Owned by the shell, which reveals the
   *  copy once it exists; a folder cannot be copied this way. */
  onDuplicate?: (path: string) => Promise<void> | void;
  /** The file or folder has just gone to the trash; close what it held. */
  onDeleted?: (path: string) => void;
  onHistory?: () => void;
  /** Hand a question about a file to the agent, seeded into the composer.
   *  Used by "Plot this", which is how a writer points at a dataset. */
  onAskAbout?: (prompt: string) => void;
  /** Run a script, which opens it and brings its tab forward too. */
  onRunScript?: (path: string) => void;
  /** Put a document on the preview strip, or take it off.  Owned by the
   *  shell rather than here, because adding one also brings its tab
   *  forward and opens its source. */
  onPreview?: (path: string) => Promise<void> | void;
  onUnpreview?: (path: string) => Promise<void> | void;
}) {
  const t = usePick();
  const locale = useLocale();
  const tree = useStore((s) => s.tree);
  const activePath = useStore((s) => s.activePath);
  const diagnostics = useStore((s) => s.diagnostics);
  /** Empty until a project has been shared, which is exactly when clearing
   *  a history stops being a decision about one disk only. */
  const peerId = useStore((s) => s.peerId);
  /** Which folders are open.  Open, not shut: a project opens with its
   *  tree collapsed, every time, so the first thing a writer sees is the
   *  shape of the document rather than every file in it.  This used to be
   *  the other way round -- a set of the folders that had been *closed*,
   *  starting empty, so everything was open on arrival and a thesis with
   *  eleven chapter folders opened as a hundred-row wall.
   *
   *  It is deliberately not remembered between visits.  Remembering would
   *  make what you see on opening depend on what you did last week, and the
   *  whole value of collapsed-on-open is that it is the same every time. */
  const [expanded, setExpanded] = useOpenFolders(useStore((state) => state.projectId));
  // Whether anybody else holds this project: only then does a row say it
  // is not shared, or its menu offer to stop sharing it.
  const shared = useStore((state) => Boolean(state.share?.shared));
  const notSharedList = useStore((state) => state.settings.notShared);
  /** Which file the menu is asking about clearing, if any. */
  const [purging, setPurging] = useState<string | null>(null);
  /** What the last clearing did, so the writer is told rather than left to
   *  wonder whether anything happened. */
  const [purged, setPurged] = useState<string>("");
  const [renaming, setRenaming] = useState<string | null>(null);
  /** A file just renamed or moved that other files name: the question
   *  whether to change those names too, asked once under its new row
   *  (Q-045). `files` is how many files name it. */
  const [following, setFollowing] = useState<{ from: string; to: string; files: number } | null>(null);
  const [menu, setMenu] = useState<string | null>(null);
  // The file a card is showing for, once a hover or a focus has rested on
  // its row for long enough; only for a file the editor cannot edit.
  const [card, setCard] = useState<{ node: TreeNode; anchor: Anchor; row: HTMLElement } | null>(null);
  const cardTimer = useRef<number | null>(null);
  const armCard = (node: TreeNode, row: HTMLElement) => {
    if (!CAN_HOVER || node.type !== "file" || node.kind === "text") return;
    disarmCard();
    cardTimer.current = window.setTimeout(() => {
      cardTimer.current = null;
      const box = row.getBoundingClientRect();
      setCard({ node, row, anchor: { left: box.left, top: box.top, bottom: box.bottom, width: box.width } });
    }, CARD_DELAY);
  };
  const disarmCard = () => {
    if (cardTimer.current) window.clearTimeout(cardTimer.current);
    cardTimer.current = null;
    setCard(null);
  };
  // Gone when the tree scrolls under it, or the pointer leaves the tree.
  useEffect(() => {
    if (!card) return;
    const hide = () => disarmCard();
    const onScroll = (event: Event) => {
      if (event.target === document || (event.target instanceof Element && event.target.contains(card.row))) hide();
    };
    // Keep direct editor gestures distinct from background scroll restoration.
    const onGesture = (event: Event) => {
      if (event.target instanceof Element && event.target.closest(".cm-scroller")) hide();
    };
    window.addEventListener("wheel", onGesture, { capture: true, passive: true });
    window.addEventListener("touchmove", onGesture, { capture: true, passive: true });
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("keydown", hide, true);
    return () => {
      window.removeEventListener("wheel", onGesture, true);
      window.removeEventListener("touchmove", onGesture, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("keydown", hide, true);
    };
  }, [card]);
  const [menuAt, setMenuAt] = useState<Wanted | null>(null);
  /** Where the root's menu is open, from a right-click on the drawer's
   *  empty space, or null.  Never open with a row's `menu`. */
  const [rootMenuAt, setRootMenuAt] = useState<Wanted | null>(null);
  const [creating, setCreating] = useState<
    { parent: string; directory: boolean; fromBar?: boolean } | null
  >(null);
  const [dropTarget, setDropTarget] = useState<string | null>(null);
  /** Whether files from outside the window are being dragged over it.
   *  The sentence that says the tree takes a drop waits for this, rather
   *  than sitting at the drawer's foot in every project for good, and the
   *  tree lights as the place they will land.  Counted per enter and leave
   *  on the window, since each child the pointer crosses fires its own
   *  pair, and cleared by a drop or a drag's end anywhere. */
  const [filesOver, setFilesOver] = useState(false);
  useEffect(() => {
    let depth = 0;
    const external = (event: DragEvent) =>
      !!event.dataTransfer && Array.from(event.dataTransfer.types).includes("Files")
      && !Array.from(event.dataTransfer.types).includes(NX_PATH);
    const onEnter = (event: DragEvent) => {
      if (!external(event)) return;
      depth += 1;
      setFilesOver(true);
    };
    const onLeave = (event: DragEvent) => {
      if (!external(event)) return;
      depth = Math.max(0, depth - 1);
      if (depth === 0) setFilesOver(false);
    };
    const onEnd = () => {
      depth = 0;
      setFilesOver(false);
    };
    window.addEventListener("dragenter", onEnter);
    window.addEventListener("dragleave", onLeave);
    window.addEventListener("drop", onEnd, true);
    window.addEventListener("dragend", onEnd);
    return () => {
      window.removeEventListener("dragenter", onEnter);
      window.removeEventListener("dragleave", onLeave);
      window.removeEventListener("drop", onEnd, true);
      window.removeEventListener("dragend", onEnd);
    };
  }, []);
  // The filter box is opened rather than always present: the rail is 240px
  // and the bar has three buttons in it already.
  const [searching, setSearching] = useState(false);
  // The shortcut that opens a file by name is global, and the box it wants
  // is here. A nonce is how one tells the other to take focus without
  // either owning the other's state.
  const focusSearch = useStore((s) => s.focusTreeSearch);
  const wantsCaret = useRef(false);
  const [query, setQuery] = useState("");
  const searchInput = useRef<HTMLInputElement | null>(null);
  /** The heading's Upload button: where focus goes back to after the
   *  root menu's Upload files, and where that menu hangs from the keyboard. */
  const uploadButton = useRef<HTMLButtonElement | null>(null);
  // The ref is read synchronously while a drag is over a row, where React
  // state would be a frame behind; the state exists only to fade the row
  // being dragged, which a ref cannot do because it does not re-render.
  const dragging = useRef<string | null>(null);
  const [draggingPath, setDraggingPath] = useState<string | null>(null);
  // A roving tabindex: the tree is one stop, and the arrow keys move
  // inside it.  Forty files should not be forty tab presses.
  const [focusPath, setFocusPath] = useState<string | null>(null);
  const order = useRef<{ path: string; directory: boolean; open: boolean }[]>([]);
  /** Every path on screen this render, which is what makes a stale
   *  `focusPath` harmless: see `tabStopFor`. */
  const shown = useRef<Set<string>>(new Set());
  const uploadInput = useRef<HTMLInputElement | null>(null);
  // Only one menu is open at a time, so one ref is enough: the row that is
  // open claims it, and the kit's menu leaves that button's own press
  // alone so the trigger can close what it opened.
  const menuButton = useRef<HTMLButtonElement | null>(null);
  const previews = useStore((s) => s.previews);
  const candidates = useStore((s) => s.candidates);
  // Closing the menu also withdraws the question it was asking.  A menu
  // dismissed with Escape or a click away while it was asking about
  // deleting a file's history kept `purging`, so the next open of that
  // row's menu showed the question again instead of the menu.
  const closeMenu = useCallback(() => {
    setMenu(null);
    setPurging(null);
  }, []);
  const uploadTo = useRef<string>("");
  // Where the picker was started from, so focus can go back there when the
  // chooser closes, and whether that gesture named a folder of its own.
  const uploadFrom = useRef<HTMLElement | null>(null);
  const uploadAsked = useRef(false);
  const [staging, setStaging] = useState<Staging | null>(null);
  // Moving a file is a rename with a folder in it.  Over months a
  // dissertation does get reorganised, and the only route before this was
  // to rename a file to a path and hope that worked.
  const [papersFor, setPapersFor] =
    useState<{ name: string; at: { x: number; y: number } } | null>(null);
  const [moving, setMoving] =
    useState<{ path: string; to: string; at: { x: number; y: number } } | null>(null);
  // Typing in the tree jumps to a file, which is why there is no filter
  // box taking up a third of a bar that is 240px wide.
  const typed = useRef<{ text: string; at: number }>({ text: "", at: 0 });

  const errorsByFile = useMemo(() => {
    const counts = new Map<string, number>();
    for (const item of diagnostics) {
      if (item.severity !== "error" || !item.file) continue;
      counts.set(item.file, (counts.get(item.file) ?? 0) + 1);
    }
    return counts;
  }, [diagnostics]);

  /** Show a file that has just been written.
   *
   *  A file that lands inside a collapsed folder has, from where the
   *  writer is sitting, not landed at all. */
  const reveal = useCallback((paths: string[]) => {
    if (!paths.length) return;
    setExpanded((current) => {
      const next = new Set(current);
      for (const path of paths) for (const parent of ancestorsOf(path)) next.add(parent);
      return next;
    });
    setFocusPath(paths[0]);
    window.requestAnimationFrame(() => {
      for (const path of paths) {
        const row = document.querySelector<HTMLElement>(
          `[data-path="${CSS.escape(path)}"]`,
        );
        if (!row) continue;
        row.classList.remove("nx-row-flash");
        void row.offsetWidth;            // restart it if it is already on
        row.classList.add("nx-row-flash");
        window.setTimeout(() => row.classList.remove("nx-row-flash"), 950);
      }
      document
        .querySelector<HTMLElement>(`[data-path="${CSS.escape(paths[0])}"]`)
        ?.scrollIntoView({ block: "nearest" });
    });
  }, []);

  /** Somewhere else made a file and wants it seen.
   *
   *  Duplicating from the tab strip is the case this exists for: the copy
   *  lands beside its original, which can be inside a folder the tree has
   *  shut, and a file nobody can see is a menu item that appeared to do
   *  nothing.  Keyed on the nonce, so revealing the same path twice running
   *  is two events rather than one. */
  const asked = useStore((s) => s.revealInTree);
  useEffect(() => {
    if (!asked) return;
    reveal([asked.path]);
  }, [asked?.nonce]);

  // Mod-Alt-O from anywhere. The row opens if it is closed, and the caret
  // goes into it either way, so pressing the key twice is not a way to
  // shut the box you just asked for.
  //
  // A flag rather than a `focus()` on a timer. The shortcut also unfolds
  // the rail, and the tree is unmounted while the rail is folded, so the
  // element to focus may not exist yet and the one that does may be
  // thrown away a moment later. The input claims the focus itself when it
  // arrives, which is true whichever of those happened.
  useEffect(() => {
    if (!focusSearch) return;
    wantsCaret.current = true;
    setSearching(true);
  }, [focusSearch]);

  /** Start an upload.  The chooser opens only when there is something to
   *  ask: which folder, or what to do about a name already taken. */
  const stage = useCallback(
    (files: File[], directory: string, ask: boolean, at: { x: number; y: number },
     from: HTMLElement | null) => {
      const projectId = get().projectId;
      if (!projectId || !files.length) return;
      const clash = collisions(get().tree, directory, files.map((f) => f.name));
      if (!ask && !clash.length) {
        api
          .uploadFiles(projectId, directory, files)
          .then((answer) => {
            onRefresh();
            reveal(answer.written ?? []);
            // A file the server refused is not in the tree, and until this
            // was here nothing said so: the drop simply came up short.
            const trouble = whatDidNotLand(answer.results ?? []);
            if (trouble) set({ error: trouble });
          })
          .catch((error: any) => set({ error: error.message }));
        return;
      }
      setStaging({ files, directory, askDestination: ask, at, returnTo: from });
    },
    [onRefresh, reveal],
  );

  const toggle = (path: string) =>
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(path)) next.delete(path);
      else next.add(path);
      return next;
    });

  const act = async (action: string, node: TreeNode) => {
    const projectId = get().projectId;
    if (!projectId) return;
    // Clearing a file's versions is the one item here that asks first, and
    // it asks inside the menu rather than in a dialog over the app: the
    // question is about the row the menu is already pointing at, and a
    // sheet in the middle of the screen would lose that.  Trash does not
    // ask, and the difference is real -- the trash keeps what it takes.
    if (action === "purge") {
      setPurging(node.path);
      return;
    }
    setMenu(null);
    setPurging(null);
    try {
      if (action === "download") {
        void download(
          api.downloadUrl(projectId, {
            path: node.path,
            format: isDir(node) ? "zip" : undefined,
          }),
          isDir(node) ? `${node.name}.zip` : node.name,
        );
      } else if (action === "delete") {
        // No confirmation: deleting now moves the file to the trash with
        // its history, and asking twice about something that is one click
        // from coming back is friction for nothing.
        await api.deleteFile(projectId, node.path);
        onDeleted?.(node.path);
        onRefresh();
      } else if (action === "rename") {
        setRenaming(node.path);
      } else if (action === "copypath") {
        // Quiet when it works, as every Copy here is; said when it does not.
        if (!(await copyText(absolutePath(get().projectRoot, node.path)))) {
          set({ error: t("浏览器不允许将路径复制到剪贴板。", "The browser would not let the path onto the clipboard.") });
        }
      } else if (action === "sharing") {
        await setNotShared(projectId, {
          notShared: toggledFor(get().settings.notShared, node.path, isDir(node)),
        });
        onRefresh();
      } else if (action === "duplicate") {
        await onDuplicate?.(node.path);
      } else if (action === "newfile" || action === "newfolder") {
        const parent = isDir(node) ? node.path : dirname(node.path);
        if (parent) setExpanded((current) => {
          const next = new Set(current);
          next.add(parent);
          return next;
        });
        setCreating({ parent, directory: action === "newfolder" });
      } else if (action === "pdf") {
        // Named after the file, never the project: twenty resume variants
        // downloaded under one name would be twenty copies of one name.
        void downloadPdf(projectId, node.path);
      } else if (action === "preview") {
        await onPreview?.(node.path);
      } else if (action === "unpreview") {
        await onUnpreview?.(node.path);
      } else if (action === "history") {
        onOpen(node.path);
        onHistory?.();
      } else if (action === "historyexport") {
        // The file's whole history as an audit trail, without opening it.
        const name = node.path.split("/").pop() ?? node.path;
        void download(api.historyExportUrl(projectId, node.path), `${name}-history.zip`, t("历史记录", "the history"));
      } else if (action === "run") {
        onRunScript?.(node.path);
      } else if (action === "plot") {
        // Pointing at a dataset, which is the whole interaction: naming a
        // file in prose is unreliable, and this is the same gesture the
        // selection verbs use one pane over. Seeded rather than sent, for
        // the reason the `Fix` button gives: the writer always presses
        // Enter on their own message, and here the second half of the
        // sentence is what the figure is actually about.
        onAskAbout?.(
          t(
            `绘制 ${node.path}。先读取数据，再说明你绘制的内容和原因：`,
            `Plot ${node.path}. Read it first, then say what you plotted and why: `,
          ),
        );
      } else if (action === "papers") {
        setPapersFor({
          name: node.name,
          at: { x: menuAt?.left ?? 120, y: menuAt?.top ?? 120 },
        });
      } else if (action === "move") {
        setMoving({
          path: node.path,
          to: dirname(node.path),
          at: { x: menuAt?.left ?? 120, y: menuAt?.top ?? 120 },
        });
      } else if (action === "upload") {
        uploadTo.current = isDir(node) ? node.path : dirname(node.path);
        uploadAsked.current = false;
        uploadFrom.current = document.querySelector<HTMLElement>(
          `[data-path="${CSS.escape(node.path)}"] .nx-row-actions`,
        );
        uploadInput.current?.click();
      }
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  const commitRename = async (node: TreeNode, value: string) => {
    setRenaming(null);
    const projectId = get().projectId;
    if (!projectId || !value || value === node.name) return;
    const parent = dirname(node.path);
    const to = parent ? `${parent}/${value}` : value;
    try {
      await api.renameFile(projectId, node.path, to);
      onRename?.(node.path, to);
      onRefresh();
      if (node.type !== "dir") void askToFollow(node.path, to);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  /** Whether any file names the one that moved, in an `\input`, an
   *  `\include`, an `\includegraphics` or a bibliography; if so, the row
   *  asks whether to change them. Renaming a chapter or a figure used to
   *  move the file and break every one of them (Q-045). */
  const askToFollow = async (from: string, to: string) => {
    const projectId = get().projectId;
    if (!projectId) return;
    try {
      const found = await api.references(projectId, "file", from);
      const files = new Set(found.hits.filter((hit) => !hit.commented).map((hit) => hit.path)).size;
      setFollowing(files ? { from, to, files } : null);
    } catch {
      setFollowing(null);
    }
  };

  const follow = async () => {
    const projectId = get().projectId;
    const asked = following;
    setFollowing(null);
    if (!projectId || !asked) return;
    try {
      await api.renameSymbol(projectId, "file", asked.from, asked.to, false);
    } catch (error: any) {
      set({ error: error.message });
    }
  };

  /** Move one entry, from the menu or from a drag.  Both call this so the
   *  refusals and the error wording are written once. */
  const moveEntry = async (from: string, directory: string): Promise<void> => {
    const projectId = get().projectId;
    const name = from.split("/").pop()!;
    const to = directory ? `${directory}/${name}` : name;
    if (!projectId || to === from) return;
    // Refused here rather than at the server, where `rename` fails with an
    // errno that means nothing to anybody.
    if (isInside(from, directory)) {
      set({ error: t("不能将文件夹移动到自身内部。", "A folder cannot be moved inside itself.") });
      return;
    }
    try {
      await api.renameFile(projectId, from, to);
      onRename?.(from, to);
      onRefresh();
      reveal([to]);
      if (findNode(tree, from)?.type !== "dir") void askToFollow(from, to);
    } catch (error: any) {
      set({
        error:
          error.status === 409
            ? t(`该文件夹中已存在 ${name}。`, `There is already a ${name} in that folder.`)
            : error.message,
      });
    }
  };

  /** Where a drop on this node lands: a folder takes it, a file means the
   *  folder holding it, and nothing means the project root. */
  const destinationFor = (node: TreeNode | null): string =>
    node ? (isDir(node) ? node.path : dirname(node.path)) : "";

  /** Whether an internal drag may be dropped here.  Dropping something on
   *  the folder it is already in is legal but pointless, and showing it as
   *  refused would be a lie. */
  const canDropInternal = (destination: string): boolean => {
    const from = dragging.current;
    if (!from) return false;
    if (isInside(from, destination)) return false;
    return dirname(from) !== destination;
  };

  /** How many of an element's own nested enters are outstanding.
   *
   *  `dragleave` fires on a row when the pointer crosses onto the row's
   *  own icon or name, after the child's `dragenter`, so clearing the
   *  target on every leave lit the folder for one event and put it out
   *  on the next, over and over as the pointer moved along the name.  A
   *  count per element says whether the pointer has really left: each
   *  enter, the row's own and its children's bubbling up, adds one, and
   *  each leave takes one away; zero is the pointer outside the row.
   *  Keyed by element rather than by destination so two rows that share a
   *  destination, a folder and a file inside it, keep their own counts,
   *  and a WeakMap so a row that leaves the tree takes its count with it. */
  const entered = useRef(new WeakMap<Element, number>());
  const enter = (element: Element) =>
    entered.current.set(element, (entered.current.get(element) ?? 0) + 1);
  /** Whether this leave is the pointer really leaving the element. */
  const leaves = (element: Element): boolean => {
    const left = (entered.current.get(element) ?? 1) - 1;
    if (left > 0) {
      entered.current.set(element, left);
      return false;
    }
    entered.current.delete(element);
    return true;
  };

  const overDrag = (event: React.DragEvent, node: TreeNode | null) => {
    const destination = destinationFor(node);
    if (event.type === "dragenter") enter(event.currentTarget);
    if (event.dataTransfer.types.includes(NX_PATH)) {
      // A row answers for itself.  Without this the event went on up to the
      // tree body, which asked the same question about the project root --
      // where the file already was -- said no, and set `dropEffect` back to
      // "none".  Chromium reads the last word, so the drop was refused and
      // the gesture ended in `dragend`: everything looked right except that
      // nothing moved.
      if (node) event.stopPropagation();
      if (!canDropInternal(destination)) {
        event.dataTransfer.dropEffect = "none";
        return;
      }
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      setDropTarget(node ? destination || ROOT_DROP : ROOT_DROP);
      return;
    }
    if (!event.dataTransfer.types.includes("Files")) return;
    // And for files from the desktop, for a different reason: the row set
    // the folder as the target and the same event, bubbling on to the
    // tree body, set the root instead, and React kept the last word.  The
    // drop landed in the folder, since `drop` already stopped here; only
    // the folder never lit up to say it would.
    if (node) event.stopPropagation();
    event.preventDefault();
    setDropTarget(node ? destination || ROOT_DROP : ROOT_DROP);
  };

  /** The pointer has left an element, or only one of its children. */
  const leaveDrag = (event: React.DragEvent, node: TreeNode | null) => {
    // A row's enter stopped at the row, so its leave stops there too, or
    // the tree body would count leaves it never counted enters for and
    // put the root's highlight out one event early.
    if (node) event.stopPropagation();
    if (!leaves(event.currentTarget)) return;
    const mine = node ? destinationFor(node) || ROOT_DROP : ROOT_DROP;
    // Only the target this element set: the row entered next has usually
    // already set its own, and it must not be put out by the old row's
    // leave arriving after.
    setDropTarget((current) => (current === mine ? null : current));
  };

  const drop = (event: React.DragEvent, node: TreeNode | null) => {
    event.preventDefault();
    event.stopPropagation();
    setDropTarget(null);
    entered.current = new WeakMap();
    const destination = destinationFor(node);
    // A row from this tree, not a file from the desktop.
    const moved = event.dataTransfer.getData(NX_PATH);
    if (moved) {
      dragging.current = null;
      setDraggingPath(null);
      if (!isInside(moved, destination) && dirname(moved) !== destination) {
        void moveEntry(moved, destination);
      }
      return;
    }
    const files = Array.from(event.dataTransfer.files);
    if (!files.length) return;
    // A file dropped on a folder has named its destination by being
    // dropped there, so nothing is asked unless a name collides.
    stage(files, destination, false,
          { x: event.clientX, y: event.clientY }, null);
  };

  const moveFocus = (path: string) => {
    setFocusPath(path);
    window.requestAnimationFrame(() => {
      const element = document.querySelector<HTMLElement>(
        `[data-path="${CSS.escape(path)}"]`,
      );
      element?.focus();
    });
  };

  // What a query leaves on screen: the matches, and every folder on the way
  // down to one.  Null when there is no query, which is the ordinary tree.
  const hits = useMemo(() => {
    if (!query.trim()) return null;
    return searchTree(tree, query);
  }, [tree, query]);
  const fileCount = useMemo(() => countFiles(tree), [tree]);
  const found = hits
    ? t(
        `${hits.matches.size} 项匹配`,
        `${hits.matches.size} ${hits.matches.size === 1 ? "match" : "matches"}`,
      )
    : "";

  const rows: React.ReactNode[] = [];
  // Two passes, and the first one exists so the second can know which row
  // carries the tab stop before it draws any of them. See `tabStopFor`:
  // the stop used to be `focusPath ?? activePath ?? first`, and a
  // `focusPath` naming a row that is no longer rendered left the tree with
  // no tab stop at all.
  order.current = [];
  const survey = (node: TreeNode, depth: number) => {
    if (hits && !hits.show.has(node.path)) return;
    const isDirectory = node.type === "dir";
    const isOpen = hits ? true : expanded.has(node.path);
    order.current.push({ path: node.path, directory: isDirectory, open: isOpen });
    if (isDirectory && isOpen) {
      for (const child of node.children ?? []) survey(child, depth + 1);
    }
  };
  if (tree) for (const child of tree.children ?? []) survey(child, 0);
  shown.current = new Set(order.current.map((row) => row.path));
  const tabStop = tabStopFor(
    [focusPath, activePath, order.current[0]?.path],
    shown.current,
  );

  const walk = (node: TreeNode, depth: number) => {
    if (hits && !hits.show.has(node.path)) return;
    const isDirectory = node.type === "dir";
    // While filtering every folder is drawn open, without touching
    // `collapsed` -- clearing the box has to give the writer back the tree
    // they had, not a tree unfolded on their behalf.
    const isOpen = hits ? true : expanded.has(node.path);
    const [stem, extension] = splitName(node.name);
    const errors = errorsByFile.get(node.path) ?? 0;
    const active = node.path === activePath;

    rows.push(
      <div
        key={node.path}
        data-path={node.path}
        role="treeitem"
        tabIndex={tabStop === node.path ? 0 : -1}
        aria-selected={active}
        // A treeitem with children has to say whether they are showing, and
        // this one never did. It mattered less while every folder was open
        // on arrival; now that a project opens collapsed, a screen reader
        // with no aria-expanded is being told there is a folder and not
        // told that its contents are hidden or that the row will reveal
        // them. The chevron has been saying so to everybody else all along.
        aria-expanded={isDirectory ? isOpen : undefined}
        className={[
          "nx-row group relative shrink-0 cursor-pointer !gap-1.5",
          draggingPath === node.path ? "opacity-50" : "",
        ].join(" ")}
        data-selected={active || undefined}
        data-drop={dropTarget === node.path || undefined}
        style={{ paddingLeft: 8 + depth * INDENT }}
        onClick={(event) => {
          // The menu is a child of the row in React's tree, so a press on
          // one of its items would open the file as well.
          if ((event.target as HTMLElement).closest('[data-testid="file-menu"]')) return;
          if (isDirectory) toggle(node.path);
          else onOpen(node.path);
        }}
        onContextMenu={(event) => {
          // The row's own menu, the one its ⋯ button opens, at the
          // pointer.  Not inside that menu, which is a child of the row
          // and would otherwise reopen itself somewhere else, and not in
          // the rename box, whose text keeps the browser's Cut and Paste.
          const target = event.target as HTMLElement;
          if (target.closest('[data-testid="file-menu"]') || target.tagName === "INPUT") return;
          if (renaming === node.path || !claimsRightClick(event)) return;
          event.preventDefault();
          event.stopPropagation();
          moveFocus(node.path);
          setRootMenuAt(null);
          setMenuAt(
            atPointer(
              event,
              event.currentTarget.querySelector<HTMLElement>(".nx-row-actions"),
              KEBAB_REACH,
            ),
          );
          setMenu(node.path);
          setPurging(null);
        }}
        onFocus={(event) => {
          setFocusPath(node.path);
          if (event.target === event.currentTarget) armCard(node, event.currentTarget);
        }}
        onBlur={disarmCard}
        onMouseEnter={(event) => armCard(node, event.currentTarget)}
        onMouseLeave={disarmCard}
        onMouseDown={disarmCard}
        onKeyDown={(event) => {
          // Only keys aimed at the row itself.  The rename box is a child
          // of it, so without this a space in a new name was swallowed and
          // the arrow keys moved the tree's focus instead of the caret --
          // a file could not be renamed to anything with a space in it.
          if (event.target !== event.currentTarget) return;
          const rows = order.current;
          const at = rows.findIndex((row) => row.path === node.path);
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            isDirectory ? toggle(node.path) : onOpen(node.path);
          } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const next = rows[at + (event.key === "ArrowDown" ? 1 : -1)];
            if (next) moveFocus(next.path);
          } else if (event.key === "ArrowRight") {
            if (isDirectory && !isOpen) toggle(node.path);
            else if (rows[at + 1]) moveFocus(rows[at + 1].path);
          } else if (event.key === "ArrowLeft") {
            if (isDirectory && isOpen) toggle(node.path);
            else {
              const parent = dirname(node.path);
              if (parent) moveFocus(parent);
            }
          } else if (event.key === "F2") {
            act("rename", node);
          } else if (event.key === "Delete") {
            act("delete", node);
          }
        }}
        draggable={renaming !== node.path}
        onDragStart={(event) => {
          event.stopPropagation();
          disarmCard();
          event.dataTransfer.setData(NX_PATH, node.path);
          // A move within the tree, or a link from the Claude composer,
          // which points the agent at the file rather than copying it.
          event.dataTransfer.effectAllowed = "linkMove";
          dragging.current = node.path;
          setDraggingPath(node.path);
        }}
        onDragEnd={() => {
          dragging.current = null;
          setDraggingPath(null);
          setDropTarget(null);
          entered.current = new WeakMap();
        }}
        onDragEnter={(event) => overDrag(event, node)}
        onDragOver={(event) => overDrag(event, node)}
        onDragLeave={(event) => leaveDrag(event, node)}
        onDrop={(event) => drop(event, node)}
      >
        {/* A folder carries a chevron before its icon: the folder says
            what the row is, the chevron says what will happen if you click
            it, and a folder that has to be interpreted as a state is slower
            to read than an arrow that only ever means one thing. */}
        {isDirectory ? (
          <span className="flex shrink-0 items-center text-ink-3">
            {isOpen ? <ChevronDownIcon size={14} /> : <ChevronRightIcon size={14} />}
          </span>
        ) : null}
        <span
          className={`flex w-4 shrink-0 items-center justify-center ${
            isDirectory ? "text-ink-2" : "text-ink-3"
          }`}
        >
          {isDirectory ? (
            // Open while something is held over it, as well as when it is
            // open: the wash says a drop lands here, and the folder
            // leaning open says the same thing in the row's own glyph.
            <FolderIcon open={isOpen || dropTarget === node.path} />
          ) : (
            <FileIcon name={iconFor(node.path)} />
          )}
        </span>
        {renaming === node.path ? (
          <Input
            autoFocus
            defaultValue={node.name}
            className="t-ui min-w-0 flex-1 border-b border-pen outline-none"
            onClick={(event) => event.stopPropagation()}
            onBlur={(event) => commitRename(node, event.target.value.trim())}
            onKeyDown={(event) => {
              if (event.key === "Enter") commitRename(node, event.currentTarget.value.trim());
              if (event.key === "Escape") setRenaming(null);
            }}
          />
        ) : (
          <span className="t-ui min-w-0 flex-1 truncate">
            <span className={active ? "text-ink" : "text-ink-2"}>{stem}</span>
            <span className="text-ink-3">{extension}</span>
          </span>
        )}
        {/* The tail: the error count at rest, in the error colour, giving
            way to the actions button under the pointer, in the one cell
            the projects rows introduced; always visible where nothing
            can hover. */}
        <span className="nx-row-tail shrink-0">
          {errors > 0 ? (
            <span className="nx-row-when t-meta tnum text-error">{errors}</span>
          ) : shared && (node.link === "outside" || node.notShared) ? (
            // In the cell an error count rests in, giving way to the
            // actions button the same way; the tooltip says why.
            <span
              className="nx-row-when t-micro text-ink-3"
              data-testid="not-shared"
              title={
                node.link === "outside"
                  ? t("未共享：指向项目外部的链接", "Not shared: a link to outside the project")
                  : t("未共享：已列入本项目的排除列表", "Not shared: on this project's list")
              }
            >
              {t("未共享", "not shared")}
            </span>
          ) : null}
          <Pressable
            ref={menu === node.path ? menuButton : undefined}
            className="nx-row-actions nx-tap flex h-6 w-6 items-center justify-center rounded-control text-ink-3 hover:text-ink [--nx-tap-y:30px]"
            aria-label={t(`${node.name} 的操作`, `Actions for ${node.name}`)}
            aria-expanded={menu === node.path}
            onClick={(event) => {
              event.stopPropagation();
              // Where it wants to be: under the button, right-aligned to
              // it.  Where it ends up is `useOnScreen`'s decision once it
              // has been measured, which is what keeps it on the screen
              // from a row near the foot of a short window.  A right-click
              // on the row, from the keyboard, hangs it in the same place.
              setMenuAt(under(event.currentTarget, KEBAB_REACH, "right"));
              setRootMenuAt(null);
              setMenu(menu === node.path ? null : node.path);
              setPurging(null);
            }}
          >
            <MoreIcon size={14} />
          </Pressable>
        </span>
        {menu === node.path ? (
          <Menu
            open
            wanted={menuAt}
            anchor={menuButton}
            testid="file-menu"
            role="none"
            width={232}
            revision={purging}
            onClose={closeMenu}
            // Deliberately still not `role="menu"`, having tried it. The
            // three menus this was supposed to match carry the roles and
            // none of them implements the arrow-key navigation the role
            // promises, so copying them here would have spread an
            // incomplete pattern to a fourth place and told assistive
            // technology this is a menu widget when it is a column of
            // buttons. The real answer is roving focus in all four, which
            // is not done. Five browser specs failing on `getByRole
            // ("button")` is what made the difference visible: the role
            // does change what this is, and it should not change it until
            // it is true.
          >
            {purging === node.path ? (
              <div className="nx-confirm !mt-0" data-testid="purge-confirm">
                {/* Says what goes and what stays, in that order, because
                    "delete version history" beside a file reads a great
                    deal like "delete the file" and the writer has to be
                    able to rule that out without thinking about it. */}
                <p className="t-meta text-ink">
                  {t(
                    `要删除 ${node.name} 的所有已保存版本吗？`,
                    `Delete every stored version of ${node.name}?`,
                  )}
                </p>
                <p className="t-micro mt-1 text-ink-3">
                  {t(
                    "文件本身不受影响，磁盘空间将在一小时内释放。",
                    "The file itself is not touched. Disk is released within the hour.",
                  )}
                </p>
                {/* Said plainly, and only where it is true. Clearing a
                    history is a decision about this disk, and a control
                    that looked as though it reached everybody's copy and
                    did not would be worse than no control -- the same
                    reason the sentence about removing a collaborator sits
                    beside that button rather than in the documentation. */}
                {peerId ? (
                  <p className="t-micro mt-1 text-ink-3">
                    {t(
                      "仅限本机，协作者仍保留各自副本。",
                      "Only on this computer. Collaborators keep their own copies.",
                    )}
                  </p>
                ) : null}
                <div className="nx-confirm-actions">
                  <Button
                    variant="ghost"
                    className="!text-error"
                    data-testid="purge-confirm-yes"
                    onClick={async () => {
                      const projectId = get().projectId;
                      setMenu(null);
                      setPurging(null);
                      if (!projectId) return;
                      // Caught, like every other call in this file. Without
                      // it a refusal was an unhandled rejection: nothing on
                      // screen, and the writer reasonably concluded the
                      // versions had been deleted when they had not.
                      try {
                        const answer = await api.purgeHistory(projectId, node.path);
                        // What it freed as well as what it deleted. The
                        // route has answered with both the whole time and
                        // the interface dropped one of them, which is the
                        // number somebody emptying something is after: a
                        // count of versions says nothing about whether it
                        // was worth doing.
                        const freed = sizeOf(answer.freed);
                        const countEn =
                          answer.removed === 1
                            ? "Deleted 1 version"
                            : `Deleted ${answer.removed} versions`;
                        const countZh = `已删除 ${answer.removed} 个版本`;
                        setPurged(
                          freed
                            ? t(`${countZh}，释放 ${freed}。`, `${countEn}, freeing ${freed}.`)
                            : t(`${countZh}。`, `${countEn}.`),
                        );
                      } catch (error: any) {
                        set({ error: error.message });
                      }
                      window.setTimeout(() => setPurged(""), 6000);
                    }}
                  >
                    {t("删除历史", "Delete history")}
                  </Button>
                  <Button
                    variant="quiet"
                    data-testid="purge-confirm-no"
                    onClick={() => {
                      setPurging(null);
                      setMenu(null);
                    }}
                  >
                    {t("保留", "Keep")}
                  </Button>
                </div>
              </div>
            ) : (
            [
              ["rename", t("重命名", "Rename")],
              // The same verb the tab strip offers, for the same file, and
              // for a folder since the backlog run: the route copies the
              // tree with links and machinery left out.
              ...(onDuplicate ? [["duplicate", t("创建副本", "Duplicate")]] : []),
              ["move", t("移动到…", "Move to…")],
              // Where it is on the machine running NextTex, for a terminal
              // or an editor beside it; a name-and-place item, so it sits
              // with them (asked for by the writer, 1 October 2026).
              ["copypath", t("复制路径", "Copy path")],
              // What a share carries is about this file's place, so it sits
              // with the name-and-place items; a link out of the project is
              // never shared, so it offers neither.
              ...(shared && node.link !== "outside"
                ? listedAsItself(notSharedList, node.path, isDirectory)
                  ? [["sharing", t("重新共享此项", "Share this again")]]
                  : node.notShared
                    ? []
                    : [["sharing", t("停止共享此项", "Stop sharing this")]]
                : []),
              // A .bib file's reason to have a menu opened on it at all is
              // its contents, which is why this sits with the document
              // items rather than at the bottom with the file operations
              // every row has.
              ...(!isDirectory && isBib(node.name)
                ? [["papers", t("从文件夹添加文献…", "Add papers from a folder…")]]
                : []),
              // A dataset's reason to have a menu opened on it is that
              // somebody wants a figure out of it, so this sits up here
              // with the other contents-of-the-file items rather than down
              // with the file operations every row has.
              ...(!isDirectory && isData(node.name) && onAskAbout
                ? [["plot", t("绘制此数据…", "Plot this…")]]
                : []),
              // A script's reason to have a menu opened on it is that
              // somebody wants to see what it does.
              ...(!isDirectory && isScript(node.name) && onRunScript
                ? [["run", t("运行", "Run")]]
                : []),
              // Offered only where it can work: a document already on the
              // preview strip can come off it, unless it is the last one
              // there, and one the project has recognised as standing on
              // its own can go on.  A chapter is neither, and an item that
              // explains itself by failing is worse than no item.  Every
              // document, on the strip or not, has a PDF to download.
              ...(previews.includes(node.path)
                ? [
                    ...(previews.length > 1 ? [["unpreview", t("停止预览", "Stop previewing")]] : []),
                    ["pdf", t("下载 PDF", "Download PDF")],
                  ]
                : candidates.includes(node.path)
                  ? [["preview", t("预览此文档", "Preview this document")], ["pdf", t("下载 PDF", "Download PDF")]]
                  : []),
              // Everything about this file's past, kept together: looking
              // at it and throwing it away are the same subject, and the
              // second is the reason somebody opens the first.
              ...(!isDirectory
                ? [["rule:past", ""], ["history", t("历史", "History")], ["historyexport", t("下载历史", "Download history")]]
                : []),
              ["rule:out", ""],
              ["download", isDirectory ? t("打包下载 ZIP", "Download as zip") : t("下载", "Download")],
              // In the order the direction page draws: making comes before
              // bringing in (Q-060).
              ["rule:new", ""],
              ["newfile", t("在此新建文件", "New file here")],
              ["newfolder", t("在此新建文件夹", "New folder here")],
              ["upload", t("上传到此位置", "Upload here")],
              // The two that throw something away, last and together, as
              // the writer's rule for a menu asks: deleting a file's past
              // sat in the middle beside History (Q-060).
              ["rule:gone", ""],
              ...(!isDirectory ? [["purge", t("删除版本历史…", "Delete version history…")]] : []),
              ["delete", isDirectory ? t("将文件夹移至回收站", "Move folder to trash") : t("移至回收站", "Move to trash")],
            ].map(([key, label]) =>
              // Twelve items in one undivided column was a list you had to
              // read all of to find anything. The groups are what the items
              // are about: this file's name and place, its past, getting a
              // copy out, putting something new in, and taking it away.
              key.startsWith("rule:") ? (
                <MenuDivider key={key} />
              ) : (
              <MenuItem
                key={key}
                role="none"
                danger={key === "delete" || key === "purge"}
                hint={key === "rename" ? "F2" : key === "delete" ? "Del" : undefined}
                onClick={() => act(key, node)}
              >
                {label}
              </MenuItem>
            )))}
          </Menu>
        ) : null}
      </div>,
    );

    // The question after a rename, under the row it is about, in the
    // tree's own confirmation block (Q-045).
    if (following && following.to === node.path) {
      rows.push(
        <div key={`${node.path}-follow`} className="nx-confirm" data-testid="rename-follow"
          style={{ marginLeft: 8 + depth * 16 }}>
          <p>
            {locale === "zh-CN" ? (
              <>
                有 {following.files} 个文件引用了{" "}
                <span className="t-code-sm">{following.from}</span>，是否同时改为{" "}
                <span className="t-code-sm">{following.to}</span>？
              </>
            ) : (
              <>
                {following.files === 1 ? "1 file names" : `${following.files} files name`}{" "}
                <span className="t-code-sm">{following.from}</span>. Change{" "}
                {following.files === 1 ? "it" : "them"} to{" "}
                <span className="t-code-sm">{following.to}</span>?
              </>
            )}
          </p>
          <div className="nx-confirm-actions">
            <Button variant="ghost" size="inline" data-testid="rename-follow-yes" onClick={() => void follow()}>
              {t("一并修改", following.files === 1 ? "Change it" : "Change them")}
            </Button>
            <Button size="inline" onClick={() => setFollowing(null)}>
              {t("保持原样", following.files === 1 ? "Leave it" : "Leave them")}
            </Button>
          </div>
        </div>,
      );
    }

    // Only a folder hosts the row for what is being created inside it.
    // This compared a file row's parent to "", so creating anything at the
    // root put an input under every file in the project -- each one
    // stealing the focus from the last, and the blur cancelling it.
    if (creating && isDirectory && creating.parent === node.path) {
      rows.push(
        <NewName
          key={`${node.path}-new`}
          depth={depth + 1}
          directory={creating.directory}
          prefix={creating.fromBar ? creating.parent : ""}
          onCancel={() => setCreating(null)}
          onCommit={(name) => createEntry(name, creating.parent, creating.directory)}
        />,
      );
    }

    if (isDirectory && isOpen) {
      for (const child of node.children ?? []) walk(child, depth + 1);
    }
  };

  if (tree) for (const child of tree.children ?? []) walk(child, 0);
  if (hits && !rows.length) {
    rows.push(
      <div
        key="no-matches"
        className="flex h-6.5 items-center px-2.5"
        role="treeitem"
        aria-disabled="true"
        data-testid="no-matches"
      >
        <span className="t-meta truncate text-ink-3">
          {t(`没有匹配「${query.trim()}」的文件`, `Nothing matches “${query.trim()}”`)}
        </span>
      </div>,
    );
  }
  if (creating && creating.parent === "") {
    rows.unshift(
      <NewName
        key="new-at-root"
        depth={0}
        directory={creating.directory}
        onCancel={() => setCreating(null)}
        onCommit={(name) => createEntry(name, "", creating.directory)}
      />,
    );
  }

  /** Make it, show it, and open it if it is a file worth typing into. */
  const createEntry = async (
    name: string,
    parent: string,
    directory: boolean,
  ): Promise<string> => {
    const projectId = get().projectId;
    if (!projectId) return "";
    const path = parent ? `${parent}/${name}` : name;
    try {
      await api.newFile(projectId, path, directory);
    } catch (error: any) {
      if (error.status === 409) {
        return t(`此处已存在 ${name}。`, `There is already a ${name} here.`);
      }
      return error.message;
    }
    setCreating(null);
    onRefresh();
    if (directory) {
      setExpanded((current) => {
        const next = new Set(current);
        next.add(path);
        return next;
      });
      reveal([`${path}/`]);
      setFocusPath(path);
    } else {
      // A new .tex file exists to be typed into.  Leaving it closed makes
      // the writer click the thing they have just made.
      reveal([path]);
      onOpen(path);
    }
    return "";
  };

  /** Open the find field and put the caret in it.  Through `wantsCaret`
   *  rather than a `focus()`, so the field takes the caret as it arrives,
   *  after any menu that asked for it has closed and let go of focus. */
  const openSearch = () => {
    wantsCaret.current = true;
    setSearching(true);
  };

  /** What the root menu's items do: the heading row's four buttons, aimed
   *  at the project's root rather than at the folder in focus, since the
   *  empty space that was right-clicked is the root. */
  const actAtRoot = (action: "newfile" | "newfolder" | "upload" | "search") => {
    setRootMenuAt(null);
    if (action === "search") {
      openSearch();
    } else if (action === "upload") {
      uploadTo.current = "";
      uploadAsked.current = false;
      uploadFrom.current = uploadButton.current;
      uploadInput.current?.click();
    } else {
      setCreating({ parent: "", directory: action === "newfolder" });
    }
  };

  const startCreate = (directory: boolean) => {
    // Wherever the writer is looking, or the root.  "New file here" on a
    // row means beside that file; from the bar it means the folder the
    // tree is focused on, and the row that appears says which.
    const anchor = focusPath ?? activePath ?? "";
    const known = order.current.find((row) => row.path === anchor);
    const parent = !anchor
      ? ""
      : known?.directory
        ? anchor
        : dirname(anchor);
    if (parent) setExpanded((current) => {
      const next = new Set(current);
      next.add(parent);
      return next;
    });
    setCreating({ parent, directory, fromBar: true });
  };

  return (
    // A floor, and containment.  `min-h-0` let this box be squeezed to zero
    // by the panels below it -- and a zero-height box does not hide what is
    // inside it, so the toolbar drew straight over the Sections header
    // underneath.  Reported from a real dissertation: 44 files, a long
    // outline and the context panel open was enough.
    //
    // `overflow-hidden` is the belt: whatever height this ends up with,
    // nothing inside it is drawn outside it.  The floor is what keeps the
    // toolbar and a couple of rows visible; past that the panel stack
    // scrolls, which is where the height has to come from.
    <div
      className="flex min-h-26 flex-1 flex-col overflow-hidden"
      onContextMenu={(event) => {
        // The drawer's empty space stands for the project's root, and a
        // right-click there offers what the heading row's four buttons
        // do, at the root.  A row, a control or an open menu answers its
        // own right-click, or leaves it to the browser.
        const target = event.target as HTMLElement;
        if (target.closest('[role="treeitem"], button, input, textarea, [role="menu"], [data-testid$="-menu"]')) return;
        if (!claimsRightClick(event)) return;
        event.preventDefault();
        closeMenu();
        setRootMenuAt(atPointer(event, uploadButton.current, 232));
      }}
    >
      {/* The drawer's heading row, drawn here rather than by the drawer
          because its four buttons are this tree's: New file, New folder,
          Upload and Find a file, as the page draws them, with the count
          of files before them. A drag over the row lands at the root. */}
      <div
        className={`@container flex shrink-0 items-center gap-0.5 pb-1.5 pl-3.5 pr-2 pt-2.5 ${
          dropTarget === ROOT_DROP ? "bg-hint-wash" : ""
        }`}
        onDragEnter={(event) => overDrag(event, null)}
        onDragOver={(event) => overDrag(event, null)}
        onDragLeave={(event) => leaveDrag(event, null)}
        onDrop={(event) => drop(event, null)}
      >
        <Heading level={2} className="flex-1 truncate">{t("文件", "Files")}</Heading>
        {/* The count is the first thing to go as the drawer narrows: at
            the drawer's narrowest the row has no room for it and the
            word, and the word is the one to keep. */}
        {fileCount ? (
          <span className="t-meta tnum hidden pr-1 text-ink-3 @[200px]:inline" data-testid="file-count">
            {fileCount}
          </span>
        ) : null}
        <IconButton
          label={t("新建文件", "New file")}
          title={t("在项目中新建文件", "Create a new file in the project")}
          data-testid="new-file"
          onClick={() => startCreate(false)}
        >
          <PlusIcon />
        </IconButton>
        <IconButton
          label={t("新建文件夹", "New folder")}
          title={t("在项目中新建文件夹", "Create a new folder in the project")}
          data-testid="new-folder"
          onClick={() => startCreate(true)}
        >
          <FolderGlyph />
        </IconButton>
        <IconButton
          ref={uploadButton}
          label={t("上传", "Upload")}
          title={t("上传文件到项目", "Upload files into the project")}
          data-testid="upload"
          onClick={(event) => {
            uploadTo.current = rememberedUpload();
            uploadAsked.current = true;
            uploadFrom.current = event.currentTarget;
            uploadInput.current?.click();
          }}
        >
          <UploadIcon />
        </IconButton>
        <IconButton
          label={t("查找文件", "Find a file")}
          title={t("查找文件", "Find a file")}
          on={searching}
          aria-expanded={searching}
          data-testid="file-search-open"
          onClick={() => {
            if (searching) {
              setSearching(false);
              setQuery("");
              return;
            }
            openSearch();
          }}
        >
          <SearchIcon />
        </IconButton>
      </div>
      {searching ? (
        <div className="shrink-0 px-2 pb-1.5">
          <Field
            ref={(node) => {
              searchInput.current = node;
              if (node && wantsCaret.current) {
                wantsCaret.current = false;
                node.focus();
                node.select();
              }
            }}
            frameClassName="w-full"
            leading={<SearchIcon size={14} />}
            trailing={query ? <span className="t-meta shrink-0 tnum text-ink-3">{found}</span> : undefined}
            placeholder={t("查找文件", "Find a file")}
            aria-label={t("查找文件", "Find a file")}
            data-testid="file-search"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Escape") {
                event.stopPropagation();
                if (query) {
                  setQuery("");
                  return;
                }
                setSearching(false);
                moveFocus(focusPath ?? order.current[0]?.path ?? "");
                return;
              }
              if (event.key === "Enter") {
                const first = order.current.find((row) => !row.directory);
                if (first) onOpen(first.path);
              }
            }}
          />
        </div>
      ) : null}
      {purged ? (
        // Said once and then gone. Clearing a history is silent by nature --
        // the file does not change and the tree does not move -- so without
        // a line here the writer has no way to know it worked.
        <div className="t-micro px-2.5 py-1 text-ink-3" data-testid="purged-notice">
          {purged}
        </div>
      ) : null}
      <div
        className={`min-h-0 flex-1 overflow-auto px-2 py-0.5 ${filesOver ? "nx-tree-dropping" : ""}`}
        role="tree"
        data-dropping={filesOver || undefined}
        onDragEnter={(event) => overDrag(event, null)}
        onDragOver={(event) => overDrag(event, null)}
        onDragLeave={(event) => leaveDrag(event, null)}
        onDrop={(event) => drop(event, null)}
        onPaste={(event) => {
          // Screenshot to figure, which in chemistry writing is a loop
          // somebody runs all afternoon, and files copied in a file
          // manager, which paste as themselves. A screenshot has no real
          // filename, only the browser's "image.png", so it gets a dated
          // one; a copied file keeps its own. Either way it goes through
          // the same chooser as everything else rather than landing
          // somewhere by surprise.
          const items = Array.from(event.clipboardData?.files ?? []);
          if (!items.length) return;
          event.preventDefault();
          const day = new Date().toISOString().slice(0, 10);
          const unnamed = items.filter(
            (file) => file.type.startsWith("image/") && /^(image\.[a-z]+)?$/i.test(file.name),
          );
          const named = items.map((file) => {
            const index = unnamed.indexOf(file);
            if (index < 0) return file;
            const extension = file.type.split("/")[1]?.split("+")[0] ?? "png";
            return new File(
              [file],
              `pasted-${day}${unnamed.length > 1 ? `-${index + 1}` : ""}.${extension}`,
              { type: file.type },
            );
          });
          stage(named, rememberedUpload(), true, { x: 120, y: 120 }, null);
        }}
        onKeyDown={(event) => {
          // Type-ahead: the reason there is no filter box.  A printable
          // character jumps to the next visible row that starts with what
          // has been typed, and the buffer clears after a pause.
          if (event.key.length !== 1 || event.metaKey || event.ctrlKey) return;
          if ((event.target as HTMLElement).tagName === "INPUT") return;
          const now = Date.now();
          const buffer =
            now - typed.current.at < 700 ? typed.current.text + event.key : event.key;
          typed.current = { text: buffer, at: now };
          const rows = order.current;
          const from = rows.findIndex((row) => row.path === focusPath);
          const search = buffer.toLowerCase();
          const hit =
            rows.slice(from + 1).find((row) => nameOf(row.path).startsWith(search)) ??
            rows.find((row) => nameOf(row.path).startsWith(search));
          if (hit) moveFocus(hit.path);
        }}
      >
        {rows}
      </div>
      {filesOver ? (
        <p className="nx-note shrink-0" data-testid="drop-note">
          {t(
            "松开即可添加到项目，拖到文件夹上可放入该文件夹。",
            "Drop to add them to the project, or onto a folder to put them there.",
          )}
        </p>
      ) : null}
      {rootMenuAt ? (
        <Menu
          open
          wanted={rootMenuAt}
          testid="tree-root-menu"
          role="none"
          width={232}
          onClose={() => setRootMenuAt(null)}
        >
          {/* The heading row's buttons in the heading row's order, with the
              one that finds rather than adds after a rule. */}
          <MenuItem role="none" onClick={() => actAtRoot("newfile")}>{t("新建文件", "New file")}</MenuItem>
          <MenuItem role="none" onClick={() => actAtRoot("newfolder")}>{t("新建文件夹", "New folder")}</MenuItem>
          <MenuItem role="none" onClick={() => actAtRoot("upload")}>{t("上传文件", "Upload files")}</MenuItem>
          <MenuDivider />
          <MenuItem role="none" onClick={() => actAtRoot("search")}>{t("查找文件", "Find a file")}</MenuItem>
        </Menu>
      ) : null}
      {/* Named, because it is no longer the only file input in the app: the
          agent panel has one for attaching an image, and a spec reaching
          for "the file input" was relying on there being exactly one, which
          was never a promise. */}
      <input
        ref={uploadInput}
        id="nx-upload"
        type="file"
        multiple
        className="hidden"
        onChange={(event) => {
          const files = Array.from(event.target.files ?? []);
          // Reset, or picking the same file twice fires no change event.
          event.target.value = "";
          const box = uploadFrom.current?.getBoundingClientRect();
          stage(
            files,
            uploadTo.current,
            uploadAsked.current,
            { x: box ? toShell(box.left) : 120, y: box ? toShell(box.bottom) + 4 : 120 },
            uploadFrom.current,
          );
        }}
      />
      {papersFor ? (
        <Suspense fallback={null}>
        <PapersChooser
          bibName={papersFor.name}
          onClose={() => setPapersFor(null)}
          onStarted={() => setPapersFor(null)}
        />
        </Suspense>
      ) : null}
      {moving ? (
        <MoveTo
          moving={moving}
          onChange={(to) => setMoving((current) => current && { ...current, to })}
          onCancel={() => setMoving(null)}
          onMove={async () => {
            const { path, to } = moving;
            setMoving(null);
            await moveEntry(path, to ?? "");
          }}
        />
      ) : null}
      {card && menu === null ? (
        <Suspense fallback={null}>
          <FileCard node={card.node} anchor={card.anchor} />
        </Suspense>
      ) : null}
      {staging ? (
        <Suspense fallback={null}>
        <UploadStaging
          staging={staging}
          onClose={() => setStaging(null)}
          onDone={(written) => {
            setStaging(null);
            onRefresh();
            reveal(written);
          }}
        />
        </Suspense>
      ) : null}
    </div>
  );
}

/** Where the last upload in this project went.  A thesis writer uploads
 *  to `figures/` two hundred times and anywhere else five. */
function rememberedUpload(): string {
  const projectId = get().projectId;
  if (!projectId) return "";
  return readStored(`nexttex.upload.${projectId}`) ?? "";
}

function nameOf(path: string): string {
  return (path.split("/").pop() ?? "").toLowerCase();
}

/** A file without an extension is almost always a .tex file somebody was
 *  in a hurry about.  A folder called `v1.2` is not. */
const HAS_EXTENSION = /\.[A-Za-z0-9]{1,8}$/;

export function finishedName(typed: string, directory: boolean): string {
  const name = typed.trim();
  if (directory || !name || HAS_EXTENSION.test(name)) return name;
  return `${name}.tex`;
}

export function nameProblem(typed: string): string {
  const name = typed.trim();
  if (!name) return "";
  if (name.includes("/") || name.includes("\\")) {
    return pick("名称不能包含斜杠。", "A name cannot contain a slash.");
  }
  if (name.startsWith(".")) return pick("名称不能以点开头。", "A name cannot start with a dot.");
  if (name === "." || name === "..") return pick("名称不能只包含点。", "A name cannot be just dots.");
  return "";
}

function NewName({
  depth,
  directory,
  prefix,
  onCommit,
  onCancel,
}: {
  depth: number;
  directory: boolean;
  /** Shown when the row was started from the bar rather than from a row,
   *  where an indent alone does not say which folder it landed in --
   *  especially if that folder is scrolled out of sight. */
  prefix?: string;
  /** Returns a message to show in place, or "" when it worked.  A
   *  collision belongs at the point of the mistake rather than in a strip
   *  at the other end of the app. */
  onCommit: (name: string) => Promise<string>;
  onCancel: () => void;
}) {
  const t = usePick();
  const [value, setValue] = useState("");
  const [problem, setProblem] = useState("");
  const [busy, setBusy] = useState(false);

  const commit = async (typed: string) => {
    const trouble = nameProblem(typed);
    if (trouble) {
      setProblem(trouble);
      return;
    }
    const name = finishedName(typed, directory);
    if (!name) {
      onCancel();
      return;
    }
    setBusy(true);
    const failed = await onCommit(name);
    setBusy(false);
    if (failed) setProblem(failed);
  };

  const adding = !directory && value.trim() && !HAS_EXTENSION.test(value.trim());

  return (
    <div
      className={`flex flex-col justify-center bg-surface-2 ${
        problem ? "h-11" : "h-6.5"
      }`}
      style={{ paddingLeft: 10 + depth * INDENT, paddingRight: 10 }}
    >
      <div className="flex min-w-0 items-center gap-1">
        {prefix ? (
          <span className="t-ui shrink-0 truncate text-ink-3">{prefix}/</span>
        ) : null}
        <Input
          autoFocus
          disabled={busy}
          value={value}
          placeholder={directory ? "figures" : "new-file.tex"}
          className={`t-ui min-w-0 flex-1 border-b bg-transparent outline-none placeholder:text-ink-3 ${
            problem ? "border-error" : "border-pen"
          }`}
          onChange={(event) => {
            setValue(event.target.value);
            if (problem) setProblem("");
          }}
          onKeyDown={(event) => {
            if (event.key === "Enter") void commit(event.currentTarget.value);
            if (event.key === "Escape") onCancel();
          }}
          // No commit on blur: a name that fails validation would vanish
          // along with what was typed the moment the message was read.
          onBlur={() => {
              if (!value.trim() && !problem) onCancel();
          }}
        />
        {adding ? (
          <span aria-hidden className="t-micro shrink-0 text-ink-3">
            {t("自动补 .tex", "adds .tex")}
          </span>
        ) : null}
      </div>
      {problem ? <p className="t-micro truncate text-error">{problem}</p> : null}
    </div>
  );
}

/** The node at a path in the tree, or undefined. */
function findNode(node: TreeNode | null | undefined, path: string): TreeNode | undefined {
  if (!node) return undefined;
  if (node.path === path) return node;
  for (const child of node.children ?? []) {
    const found = findNode(child, path);
    if (found) return found;
  }
  return undefined;
}

function isDir(node: TreeNode): boolean {
  return node.type === "dir";
}

function dirname(path: string): string {
  const cut = path.lastIndexOf("/");
  return cut < 0 ? "" : path.slice(0, cut);
}

/** Where this file should live instead. */
function MoveTo({
  moving,
  onChange,
  onCancel,
  onMove,
}: {
  moving: { path: string; to: string; at: { x: number; y: number } };
  onChange: (to: string) => void;
  onCancel: () => void;
  onMove: () => void;
}) {
  const t = usePick();
  const tree = useStore((s) => s.tree);
  const [open, setOpen] = useState(true);
  const card = useRef<HTMLDivElement | null>(null);
  useDismiss(card, true, onCancel);
  const wanted = useMemo<Wanted>(
    () => ({ left: moving.at.x, top: moving.at.y, flip: moving.at.y }),
    [moving.at.x, moving.at.y],
  );
  const placed = useOnScreen(card, wanted, open) ?? wanted;
  const name = moving.path.split("/").pop() ?? moving.path;

  return (
    <div
      ref={card}
      role="dialog"
      aria-labelledby="move-heading"
      data-testid="move-to"
      className="nx-arrive fixed z-40 w-66 rounded-drop border border-line bg-surface shadow-float"
      style={{
        left: placed.left,
        top: placed.top,
      }}
    >
      <div id="move-heading" className="t-ui truncate px-2.5 pt-2 text-ink">
        {t(`移动 ${name}`, `Move ${name}`)}
      </div>
      <FolderChooser
        tree={tree}
        directory={moving.to}
        open={open}
        onToggle={() => setOpen((value) => !value)}
        onSelect={(path, confirm) => {
          onChange(path);
          if (confirm) setOpen(false);
        }}
      />
      <div className="nx-sheet-foot">
        <Button variant="quiet" onClick={onCancel}>{t("取消", "Cancel")}</Button>
        <Button variant="ghost" onClick={onMove}>{t("移动", "Move")}</Button>
      </div>
    </div>
  );
}
