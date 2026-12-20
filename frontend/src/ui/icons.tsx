import type { ReactNode, SVGAttributes } from "react";

/** The one icon set.
 *
 *  Every icon in the interface is drawn here, on a 16 px grid at a 1.5 px
 *  stroke, in `currentColor` so it takes the ink of whatever holds it and
 *  never carries a colour of its own.  Named exports and no table of
 *  them, deliberately: an icon that a lazy pane imports stays in that
 *  pane's chunk, and a table would pull every icon into the entry the
 *  first time one was used there.  `size` is 16 unless a bar wants 18 or
 *  20; nothing else about an icon is a caller's to choose. */
type IconProps = SVGAttributes<SVGSVGElement> & { size?: number };

function icon(paths: ReactNode) {
  return function Icon({ size = 16, className, ...rest }: IconProps) {
    return (
      <svg
        width={size}
        height={size}
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.5"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden="true"
        className={className}
        {...rest}
      >
        {paths}
      </svg>
    );
  };
}

export const FileIcon = icon(<><path d="M4 2h6l3 3v9H4z" /><path d="M10 2v3h3" /></>);
export const FolderIcon = icon(<path d="M2 4h4l1.5 1.5H14v8H2z" />);
export const FolderOpenIcon = icon(<><path d="M2 4h4l1.5 1.5H13v2" /><path d="M2 13l1.6-5.5H14.5L13 13z" /></>);
export const UploadIcon = icon(<><path d="M8 11V3" /><path d="M5 6l3-3 3 3" /><path d="M3 13h10" /></>);
export const SearchIcon = icon(<><circle cx="7" cy="7" r="4" /><path d="M10 10l3.5 3.5" /></>);
export const TerminalIcon = icon(<><rect x="1.5" y="2" width="13" height="12" rx="2.5" /><path d="m4.5 6 2 2-2 2M8.5 10h3" /></>);
export const PencilIcon = icon(<><path d="m2 14 1-4L10.5 2.5a2.12 2.12 0 0 1 3 3L6 13z" /><path d="m9 4 3 3" /></>);
export const SectionsIcon = icon(<path d="M3 4h10M5 8h8M7 12h6" />);
export const PapersIcon = icon(<><path d="M3 3h7a2 2 0 0 1 2 2v9H5a2 2 0 0 1-2-2z" /><path d="M12 5h1v9" /></>);
export const HistoryIcon = icon(<><circle cx="8" cy="8" r="5.5" /><path d="M8 5v3l2 1.5" /></>);
/** A speech bubble with two lines in it, for comments. The report icon is
 *  the same bubble with a mark of exclamation, so the lines are what tell
 *  them apart. */
export const CommentIcon = icon(<><path d="M3 3h10a1 1 0 0 1 1 1v6a1 1 0 0 1-1 1H7.5l-3 2.5V11H3a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1z" /><path d="M5 6h6M5 8.2h3.5" /></>);
/** An always-on host: two stacked units with a light each. */
export const HostIcon = icon(<><rect x="2.5" y="2.5" width="11" height="4.5" rx="1" /><rect x="2.5" y="9" width="11" height="4.5" rx="1" /><circle cx="5" cy="4.75" r="0.6" fill="currentColor" /><circle cx="5" cy="11.25" r="0.6" fill="currentColor" /></>);
export const PeopleIcon = icon(<><circle cx="6" cy="5.5" r="2.5" /><path d="M1.5 13.5c0-2.5 2-4 4.5-4s4.5 1.5 4.5 4" /><circle cx="11.5" cy="6" r="2" /><path d="M12 9.5c1.7.2 2.8 1.5 2.8 3.5" /></>);
export const BuildIcon = icon(<><path d="M9 3.5l3.5 3.5" /><path d="M8 4.5l1-1 4 4-1 1z" /><path d="M8.5 6.5L3 12l1.5 1.5L10 8" /></>);
export const GitIcon = icon(<><circle cx="5" cy="4" r="1.5" /><circle cx="5" cy="12" r="1.5" /><circle cx="11" cy="6" r="1.5" /><path d="M5 5.5v5M11 7.5c0 2-6 1-6 3" /></>);
export const SubmitIcon = icon(<path d="M3 8.5l3 3 7-7" />);
/** The same stroke as Submit's, for a menu item that is on. */
export const CheckIcon = SubmitIcon;
export const TrashIcon = icon(<path d="M3 4h10M6 4V2.5h4V4M4.5 4l.7 9h5.6l.7-9" />);
export const ShareIcon = icon(<><circle cx="12" cy="3.5" r="1.5" /><circle cx="4" cy="8" r="1.5" /><circle cx="12" cy="12.5" r="1.5" /><path d="M5.4 7.3l5.2-3M5.4 8.7l5.2 3" /></>);
export const DownloadIcon = icon(<path d="M8 2v8M5 7l3 3 3-3M3 13h10" />);
export const SettingsIcon = icon(<><path d="M3 5h10M3 11h10" /><circle cx="6" cy="5" r="1.6" /><circle cx="10" cy="11" r="1.6" /></>);
export const ChevronLeftIcon = icon(<path d="M10 3L5 8l5 5" />);
/** Back to where a jump began; a chevron there would read as Previous page. */
export const ArrowLeftIcon = icon(<path d="M13 8H3M7 4L3 8l4 4" />);
export const ArrowUpRightIcon = icon(<path d="M3.5 12.5l9-9M4.5 3.5h8v8" />);
export const ChevronRightIcon = icon(<path d="M6 3l5 5-5 5" />);
export const ChevronDownIcon = icon(<path d="M3 6l5 5 5-5" />);
export const ChevronUpIcon = icon(<path d="M3 10l5-5 5 5" />);
export const HighlightIcon = icon(<><rect x="2" y="2" width="12" height="12" rx="1.5" strokeDasharray="3 2" /><path d="M6 8h4M8 6v4" /></>);
export const PlusIcon = icon(<path d="M8 3v10M3 8h10" />);
export const SendIcon = icon(<path d="M8 13V3M4 7l4-4 4 4" />);
export const CloseIcon = icon(<path d="M4 4l8 8M12 4l-8 8" />);
export const ContextIcon = icon(<><path d="M3 3h10v10H3z" /><path d="M5.5 6h5M5.5 8.5h5M5.5 11h3" /></>);
export const ClipIcon = icon(<path d="M10.5 4.5l-5 5a1.8 1.8 0 0 0 2.5 2.5l5.5-5.5a3 3 0 0 0-4.2-4.2L4 7.5" />);
export const FoldIcon = icon(<path d="M2 3h12M2 8h12M2 13h12" />);
export const MoreIcon = icon(<><circle cx="4" cy="8" r="1.2" fill="currentColor" stroke="none" /><circle cx="8" cy="8" r="1.2" fill="currentColor" stroke="none" /><circle cx="12" cy="8" r="1.2" fill="currentColor" stroke="none" /></>);
export const SlidersIcon = icon(<><path d="M3 4h10M3 8h10M3 12h10" /><circle cx="6" cy="4" r="1.4" /><circle cx="10" cy="8" r="1.4" /><circle cx="5" cy="12" r="1.4" /></>);
export const ImageIcon = icon(<><path d="M2.5 3.5h11v9h-11z" /><path d="M4 11l3-3 2 2 1.5-1.5L12 11" /></>);
export const DocIcon = icon(<><path d="M4 2h8v12H4z" /><path d="M6 6h4M6 8.5h4M6 11h2" /></>);
/** The session: a gauge, for how full it is and what it may use. */
export const GaugeIcon = icon(<><path d="M2.5 11.5a5.5 5.5 0 1 1 11 0" /><path d="M8 11.5l2.6-3.2" /><circle cx="8" cy="11.5" r="0.9" fill="currentColor" stroke="none" /></>);
/** A page the agent published. */
export const PageIcon = icon(<><path d="M3.5 2.5h9v11h-9z" /><path d="M5.5 5.5h5M5.5 8h5M5.5 10.5h3" /></>);
export const UpdateIcon = icon(<><path d="M13 8a5 5 0 1 1-1.5-3.6" /><path d="M13 2.5v3h-3" /></>);
export const ReportIcon = icon(<><path d="M2.5 3h11v8H7l-3 2.5V11H2.5z" /><path d="M8 5.5v2.5" /><circle cx="8" cy="9.6" r="0.5" fill="currentColor" /></>);
export const HelpIcon = icon(<><circle cx="8" cy="8" r="5.5" /><path d="M6.3 6.5a1.7 1.7 0 1 1 2.4 1.6c-.5.3-.7.6-.7 1.1" /><circle cx="8" cy="11.2" r="0.5" fill="currentColor" /></>);
export const LockIcon = icon(<><rect x="3.5" y="7" width="9" height="6.5" rx="1" /><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" /></>);
export const RunIcon = icon(<path d="M5 3l8 5-8 5z" />);
export const StopIcon = icon(<rect x="4" y="4" width="8" height="8" rx="1" />);
export const SparkIcon = icon(<path d="M8 2v12M2 8h12M4 4l8 8M12 4l-8 8" />);
export const BoltIcon = icon(<path d="M9 2L4 9h4l-1 5 5-7H8z" />);
/** A compact palette silhouette for the 16-theme gallery trigger. */
export const PaletteIcon = icon(
  <>
    <path d="M8 2.2a5.8 5.8 0 1 0 0 11.6h1.2a1.6 1.6 0 0 0 1.2-2.6 1.3 1.3 0 0 1 1-2.1h.8a1.6 1.6 0 0 0 1.6-1.6A5.4 5.4 0 0 0 8 2.2z" />
    <circle cx="5.4" cy="6.6" r="0.7" fill="currentColor" stroke="none" />
    <circle cx="8" cy="5.2" r="0.7" fill="currentColor" stroke="none" />
    <circle cx="10.6" cy="6.6" r="0.7" fill="currentColor" stroke="none" />
    <circle cx="5.6" cy="9.6" r="0.7" fill="currentColor" stroke="none" />
  </>,
);
/** A globe for the Simplified Chinese / English language switcher. */
export const GlobeIcon = icon(
  <>
    <circle cx="8" cy="8" r="5.6" />
    <path d="M2.6 8h10.8" />
    <path d="M8 2.4c1.7 1.6 2.5 3.5 2.5 5.6S9.7 12 8 13.6C6.3 12 5.5 10.1 5.5 8S6.3 4 8 2.4z" />
  </>,
);
/** A single user silhouette for the account menu trigger and header. */
export const UserIcon = icon(
  <>
    <circle cx="8" cy="5.5" r="2.6" />
    <path d="M3 13.5c0-2.6 2.2-4.2 5-4.2s5 1.6 5 4.2" />
  </>,
);
/** Door and outward arrow for signing out of the current session. */
export const LogOutIcon = icon(
  <>
    <path d="M6.5 2.5H4a1.5 1.5 0 0 0-1.5 1.5v8A1.5 1.5 0 0 0 4 13.5h2.5" />
    <path d="M10.5 5.2L13.3 8l-2.8 2.8" />
    <path d="M6.5 8h6.5" />
  </>,
);
/** Dock terminal on the right side. */
export const PanelRightIcon = icon(
  <>
    <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.4" />
    <path d="M9.8 2.8v10.4" />
  </>,
);
/** Dock terminal at the bottom (VS Code-style). */
export const PanelBottomIcon = icon(
  <>
    <rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.4" />
    <path d="M2.2 9.2h11.6" />
  </>,
);
/** Open in a new browser tab. */
export const ExternalLinkIcon = icon(
  <>
    <path d="M9.2 2.8h4v4" />
    <path d="M13 3L7.6 8.4" />
    <path d="M12.2 9v3.2a1 1 0 0 1-1 1H3.8a1 1 0 0 1-1-1V4.8a1 1 0 0 1 1-1H7" />
  </>,
);
