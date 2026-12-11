import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import api, { type Engine } from "../api";
import { optional } from "../Boundary";
import { get, set, useStore } from "../store";
import { agentName } from "../agent-name";
import {
  APPEARANCE_CHANGED,
  DEFAULTS,
  EDITOR_SIZES,
  EDITOR_WEIGHTS,
  HOVER_KINDS,
  SCALES,
  WEIGHT_NAMES,
  applyAppearance,
  applyThemePreset,
  interfacePreset,
  interfaceTheme,
  isDefault,
  readStored,
  storedAppearance,
  writeStored,
  type Appearance,
  type HoverKind,
} from "../appearance";
import { shortcut } from "../keys";
import { Button, IconButton } from "../ui/Button";
import { Chip, ChipToggle, Field, Heading, Pressable, Segmented, Stepper, Switch, useLabelId } from "../ui/controls";
import { Sheet } from "../ui/Sheet";
import { CloseIcon } from "../ui/icons";
import { KEEP_ALL_OFF, KEEP_ALL_ON } from "../keep-all";
import { setNotShared } from "../not-shared";
import { showWarnings } from "../hidden-warnings";
import { COMPACT_STEPS } from "./session-words";
import { DARK_PRESETS, LIGHT_PRESETS, presetClassOf, themeMetaOf } from "../themes";
import {
  codeStyleMetaOf,
  codeStylePolicyOf,
  editorGroundModeOf,
  resolveCodeStyle,
} from "../code-styles";
import ThemePreviewThumb from "./ThemePreviewThumb";
import { CheckIcon } from "../ui/icons";
import { applyLocale, useLocale, usePick } from "../i18n";

const QuickInputSettings = optional("QuickInputSettings", () => import("./QuickInputSettings"));

/** Everything the writer gets to choose, in one sheet, master-detail.
 *
 *  It was a popover 248 pixels wide, then a two-column sheet, and by the
 *  time it held a theme, two sizes, a weight, a ground, two highlighting
 *  choices, spelling and its variety, a keymap, a preview quality, four
 *  per-project switches and two ways out, two columns were twenty rows
 *  to read before finding one. The direction page drew this instead: a
 *  narrow list of groups at the left, each named for the
 *  question it answers and saying where its choices live, and one group's
 *  rows at the right. The group is remembered per browser, and opening
 *  inside a project lands on "This project" when that is where the sheet
 *  was last closed.
 *
 *  Below 720 px the list becomes a row of segments above the rows.
 *  The list is a tablist: arrows move between groups, Tab enters the
 *  rows.
 *
 *  Split from its own trigger so it is fetched when it is opened. The cog
 *  is on screen in every session and this is opened in very few of them,
 *  and `bundle.initial_kb` counts only what a first visit downloads.
 */

type GroupId = "look" | "write" | "quick-input" | "project" | "install";

const GROUPS: {
  id: GroupId;
  titleZh: string;
  titleEn: string;
  whereZh: string;
  whereEn: string;
  whereLongZh: string;
  whereLongEn: string;
}[] = [
  { id: "look", titleZh: "外观与语言", titleEn: "How it looks", whereZh: "仅限本机", whereEn: "on this computer", whereLongZh: "仅限本机，适用于所有项目", whereLongEn: "on this computer, in every project" },
  { id: "write", titleZh: "写作与辅助", titleEn: "While you write", whereZh: "仅限本机", whereEn: "on this computer", whereLongZh: "仅限本机，适用于所有项目", whereLongEn: "on this computer, in every project" },
  { id: "quick-input", titleZh: "快捷输入", titleEn: "Quick Input", whereZh: "同步至服务器", whereEn: "on this server", whereLongZh: "保存于服务器，适用于所有项目", whereLongEn: "on this server, in every project" },
  { id: "project", titleZh: "当前项目", titleEn: "This project", whereZh: "随项目保存", whereEn: "kept with the project", whereLongZh: "随项目保存，多端同步", whereLongEn: "kept with the project, on every computer" },
  { id: "install", titleZh: "当前实例", titleEn: "This install", whereZh: "", whereEn: "", whereLongZh: "访问权限与写作助手配置", whereLongEn: "who may open it, and who writes with you" },
];

const GROUP_KEY = "nexttex.settings.group";

const HOVER_LABELS_ZH: Record<HoverKind, string> = {
  maths: "数学公式",
  tables: "表格",
  figures: "插图",
  refs: "交叉引用",
  cites: "文献引用",
  files: "文件",
};

const HOVER_LABELS: Record<HoverKind, string> = {
  maths: "Equations",
  tables: "Tables",
  figures: "Figures",
  refs: "Cross-references",
  cites: "Citations",
  files: "Files",
};
const WEIGHT_LABELS_ZH: Record<number, string> = {
  300: "纤细",
  400: "常规",
  500: "中等",
};
const NARROW = 720;

export default function SettingsSheet({
  onClose,
  onTutorial,
  onChangeAgent,
  onOpenAccess,
  inProject,
}: {
  onClose: () => void;
  /** Opens the tutorial sheet.  Absent on the projects screen, which has a
   *  question mark of its own for the same job. */
  onTutorial?: () => void;
  /** Goes back to the screen that chose the agent. */
  onChangeAgent?: () => void;
  onOpenAccess: () => void;
  /** Whether a project is on screen.  Asked of the mount point rather than
   *  read from the store: leaving the editor for the project list does not
   *  clear `projectId`, the app keeps it so a reload comes back to the
   *  document, so the store cannot tell the two screens apart, and this
   *  would offer four per-project rows on a screen listing every project. */
  inProject: boolean;
}) {
  const locale = useLocale();
  const t = usePick();
  const [look, setLook] = useState<Appearance>(() => storedAppearance());
  const projectId = useStore((s) => s.projectId);
  const provider = useStore((s) => s.agent)?.provider;
  const project = useStore((s) => s.settings);
  const projectLanguage = project.language;
  const hasProject = inProject && Boolean(projectId);
  const groups = GROUPS.filter((group) => group.id !== "project" || hasProject);
  const [group, setGroup] = useState<GroupId>(() => {
    const kept = readStored(GROUP_KEY) as GroupId | null;
    return kept && groups.some((candidate) => candidate.id === kept) ? kept : "look";
  });
  const tabs = useRef<Map<GroupId, HTMLButtonElement>>(new Map());
  const [narrow, setNarrow] = useState(() => window.innerWidth < NARROW);
  const [galleryOpen, setGalleryOpen] = useState(false);
  const headingId = useLabelId();

  useEffect(() => {
    const onTheme = () => {
      const theme = interfaceTheme();
      const preset = interfacePreset();
      const fresh = storedAppearance();
      setLook((current) =>
        current.theme === theme &&
        current.preset === preset &&
        current.editorTheme === fresh.editorTheme &&
        current.codeStyle === fresh.codeStyle &&
        current.wordWrap === fresh.wordWrap &&
        current.terminalPosition === fresh.terminalPosition
          ? current
          : {
              ...current,
              theme,
              preset,
              editorTheme: fresh.editorTheme,
              codeStyle: fresh.codeStyle,
              syntax: fresh.syntax,
              wordWrap: fresh.wordWrap,
              terminalPosition: fresh.terminalPosition,
            },
      );
    };
    window.addEventListener(APPEARANCE_CHANGED, onTheme);
    return () => window.removeEventListener(APPEARANCE_CHANGED, onTheme);
  }, []);

  useEffect(() => {
    const onResize = () => setNarrow(window.innerWidth < NARROW);
    window.addEventListener("resize", onResize);
    return () => window.removeEventListener("resize", onResize);
  }, []);

  const choose = (next: GroupId, focus = false) => {
    setGroup(next);
    writeStored(GROUP_KEY, next);
    if (focus) tabs.current.get(next)?.focus();
  };

  // Arrows move between the groups; Home and End to the ends. Tab leaves
  // the list for the rows, which is what a tablist does.
  const onTabKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    const at = groups.findIndex((candidate) => candidate.id === group);
    const forward = narrow ? "ArrowRight" : "ArrowDown";
    const back = narrow ? "ArrowLeft" : "ArrowUp";
    let to = -1;
    if (event.key === forward) to = (at + 1) % groups.length;
    else if (event.key === back) to = (at - 1 + groups.length) % groups.length;
    else if (event.key === "Home") to = 0;
    else if (event.key === "End") to = groups.length - 1;
    if (to < 0) return;
    event.preventDefault();
    choose(groups[to].id, true);
  };

  const change = (patch: Partial<Appearance>) => {
    const next = { ...look, ...patch };
    setLook(next);
    applyAppearance(next);
  };

  const toggle = (
    patch: Partial<{
      autocompile: boolean;
      markErrors: boolean;
      markWarnings: boolean;
      engine: Engine | "";
      language: string;
      keepAllVersions: boolean;
    }>,
  ) => {
    if (!projectId) return;
    // Applied here and confirmed by the server's `project_changed`, so the
    // switch answers the click rather than the round trip.
    // What the switches said before, so a refusal can put them back.  The
    // refusal used to set the settings to themselves, which by then were
    // the refused values, so the switch stayed where the server said no.
    const was = get().settings;
    set({ settings: { ...was, ...patch } });
    api.setProjectSettings(projectId, patch).catch(() => {
      const back = Object.fromEntries(Object.keys(patch).map((key) => [key, was[key as keyof typeof was]]));
      set({ settings: { ...get().settings, ...back }, error: t("无法保存该设置。", "Could not save that setting.") });
    });
  };

  const current = groups.find((candidate) => candidate.id === group) ?? groups[0];
  const activePresetMeta = themeMetaOf(look.preset);
  const activePresetName = locale === "zh-CN" ? activePresetMeta.nameZh : activePresetMeta.nameEn;
  const codePolicy = codeStylePolicyOf(look.preset, look.editorTheme);
  const defaultCodeMeta = codeStyleMetaOf(codePolicy.defaultStyle);
  const resolvedCodeId = resolveCodeStyle(look.codeStyle, look.preset, look.editorTheme);
  const codeGroundMode = editorGroundModeOf(look.preset, look.editorTheme);
  const autoActive = look.codeStyle === "auto" || !codePolicy.available.includes(look.codeStyle);

  return (
    <Sheet
      open
      onClose={onClose}
      label={t("设置", "Settings")}
      testid="settings-sheet"
      width={780}
      className="nx-settings"
      data-narrow={narrow || undefined}
    >
      <div className="nx-settings-nav">
        <Heading level={2} display className="nx-settings-title">{t("设置", "Settings")}</Heading>
        {/* The tabs alone in the tablist: a tablist may hold nothing else. */}
        <div className="nx-settings-tabs" role="tablist" aria-label={t("设置", "Settings")} aria-orientation={narrow ? "horizontal" : "vertical"}>
        {groups.map((candidate) => (
          <Pressable
            key={candidate.id}
            ref={(node) => {
              if (node) tabs.current.set(candidate.id, node);
              else tabs.current.delete(candidate.id);
            }}
            type="button"
            role="tab"
            id={`settings-tab-${candidate.id}`}
            aria-selected={candidate.id === current.id}
            aria-controls="settings-pane"
            tabIndex={candidate.id === current.id ? 0 : -1}
            data-on={candidate.id === current.id || undefined}
            data-testid={`settings-group-${candidate.id}`}
            className="nx-settings-tab"
            onClick={() => choose(candidate.id)}
            onKeyDown={onTabKey}
          >
            <span>{t(candidate.titleZh, candidate.titleEn)}</span>
            {candidate.whereEn ? <small>{t(candidate.whereZh, candidate.whereEn)}</small> : null}
          </Pressable>
        ))}
        </div>
        <span className="nx-settings-grow" />
        {hasProject && onTutorial ? (
          <Button
            variant="quiet"
            data-testid="tutorial-open"
            onClick={() => {
              onClose();
              onTutorial();
            }}
          >
            {t("使用指南", "Tutorial")}
          </Button>
        ) : null}
        {current.id !== "quick-input" ? <Button
          variant="quiet"
          disabled={isDefault(look)}
          onClick={() => {
            setLook(DEFAULTS);
            applyAppearance(DEFAULTS);
          }}
        >
          {t("恢复本机默认设置", "Reset this computer\u2019s choices")}
        </Button> : null}
      </div>

      <div
        className="nx-settings-pane"
        role="tabpanel"
        id="settings-pane"
        aria-labelledby={`settings-tab-${current.id}`}
      >
        <div className="nx-settings-head">
          <Heading level={2} id={headingId} className="!text-sheet-title">{t(current.titleZh, current.titleEn)}</Heading>
          <span className="nx-settings-where">{t(current.whereLongZh, current.whereLongEn)}</span>
          <IconButton label={t("关闭", "Close")} data-testid="settings-close" className="ml-auto" onClick={onClose}>
            <CloseIcon />
          </IconButton>
        </div>

        {current.id === "look" ? (
          <>
            <SRow title={t("界面语言", "Language")} note={t("实时切换简体中文与英文界面。", "Switch between Simplified Chinese and English immediately.")}>
              <Segmented
                label={t("界面语言", "Language")}
                value={locale}
                options={[
                  { value: "zh-CN", label: "简体中文", testid: "lang-zh", ariaLabel: "简体中文" },
                  { value: "en", label: "English", testid: "lang-en", ariaLabel: "English" },
                ]}
                onChange={(next) => applyLocale(next)}
              />
            </SRow>
            <SRow title={t("主题明暗", "Theme")}>
              <Segmented
                label={t("主题明暗", "Theme")}
                value={look.theme}
                options={[
                  { value: "light", label: t("浅色", "Light"), testid: "theme-light", ariaLabel: t("浅色主题", "Theme light") },
                  { value: "dark", label: t("深色", "Dark"), testid: "theme-dark", ariaLabel: t("深色主题", "Theme dark") },
                ]}
                onChange={(theme) => change({ theme })}
              />
            </SRow>
            <SRow title={t("主题配色", "Colour palette")} note={t("12 套浅色与 4 套深色 2.5D 撞色主题。", "12 light and 4 dark flat 2.5D themes.")}>
              <div className="nx-settings-palette" data-testid="settings-palette-row">
                <Button
                  variant="ghost"
                  data-testid="settings-theme-gallery"
                  aria-expanded={galleryOpen}
                  onClick={() => setGalleryOpen((open) => !open)}
                >
                  <span
                    className={`nx-theme-swatches nx-theme-${activePresetMeta.mode} ${presetClassOf(look.preset)}`}
                    aria-hidden="true"
                  >
                    <span className="nx-theme-dot nx-theme-dot-pen" />
                    <span className="nx-theme-dot nx-theme-dot-hint" />
                    <span className="nx-theme-dot nx-theme-dot-tint" />
                  </span>
                  <span>{activePresetName}</span>
                </Button>
              </div>
            </SRow>
            {galleryOpen ? (
              <div className="nx-settings-theme-box" data-testid="settings-theme-grid">
                <div className="nx-theme-section-head">
                  <span>{t("浅色主题", "Light themes")}</span>
                  <span className="nx-theme-section-count">{LIGHT_PRESETS.length}</span>
                </div>
                <div className="nx-theme-grid nx-theme-grid-settings">
                  {LIGHT_PRESETS.map((meta) => {
                    const active = meta.id === look.preset;
                    return (
                      <Pressable
                        key={meta.id}
                        className="nx-theme-card"
                        data-active={active || undefined}
                        aria-pressed={active}
                        onClick={() => applyThemePreset(meta.id)}
                      >
                        <ThemePreviewThumb meta={meta} />
                        <div className="nx-theme-card-foot">
                          <span className="nx-theme-card-name">
                            <span className="nx-theme-card-title">{locale === "zh-CN" ? meta.nameZh : meta.nameEn}</span>
                          </span>
                          {active ? (
                            <span className="nx-theme-active-badge" aria-hidden="true">
                              <CheckIcon size={11} />
                            </span>
                          ) : null}
                        </div>
                      </Pressable>
                    );
                  })}
                </div>
                <div className="nx-theme-section-head">
                  <span>{t("深色主题", "Dark themes")}</span>
                  <span className="nx-theme-section-count">{DARK_PRESETS.length}</span>
                </div>
                <div className="nx-theme-grid nx-theme-grid-settings">
                  {DARK_PRESETS.map((meta) => {
                    const active = meta.id === look.preset;
                    return (
                      <Pressable
                        key={meta.id}
                        className="nx-theme-card"
                        data-active={active || undefined}
                        aria-pressed={active}
                        onClick={() => applyThemePreset(meta.id)}
                      >
                        <ThemePreviewThumb meta={meta} />
                        <div className="nx-theme-card-foot">
                          <span className="nx-theme-card-name">
                            <span className="nx-theme-card-title">{locale === "zh-CN" ? meta.nameZh : meta.nameEn}</span>
                          </span>
                          {active ? (
                            <span className="nx-theme-active-badge" aria-hidden="true">
                              <CheckIcon size={11} />
                            </span>
                          ) : null}
                        </div>
                      </Pressable>
                    );
                  })}
                </div>
              </div>
            ) : null}
            <SRow title={t("界面缩放", "Interface size")} note={t("除排版页面外的全部界面元素。", "Everything but the typeset page.")}>
              <Stepper
                what={t("界面缩放", "interface")}
                value={look.scale}
                steps={SCALES}
                display={`${look.scale}%`}
                onChange={(scale) => change({ scale })}
              />
            </SRow>
            <SRow title={t("编辑器字号", "Editor text")}>
              <Stepper
                what={t("编辑器字号", "editor text")}
                value={look.editor}
                steps={EDITOR_SIZES}
                display={`${look.editor} px`}
                onChange={(editor) => change({ editor })}
              />
            </SRow>
            <SRow title={t("编辑器字重", "Editor weight")}>
              <Segmented
                label={t("编辑器字重", "Editor weight")}
                value={String(look.weight)}
                options={EDITOR_WEIGHTS.map((weight) => ({
                  value: String(weight),
                  label: t(WEIGHT_LABELS_ZH[weight] ?? String(weight), WEIGHT_NAMES[weight] ?? String(weight)),
                  testid: `weight-${(WEIGHT_NAMES[weight] ?? String(weight)).toLowerCase()}`,
                  ariaLabel: t(`${WEIGHT_LABELS_ZH[weight] ?? weight}字重`, `${WEIGHT_NAMES[weight] ?? weight} editor weight`),
                }))}
                onChange={(weight) => change({ weight: Number(weight) })}
              />
            </SRow>
            <SRow title={t("编辑器底色", "Editor page")} note={t("跟随当前主题底色，或使用纯白纸面。", "The theme's own ground, or the white of the typeset page.")}>
              <Segmented
                label={t("编辑器底色", "Editor page")}
                value={look.editorTheme}
                options={[
                  { value: "match", label: t("跟随主题", "Theme"), testid: "editor-theme-match", ariaLabel: t("编辑器跟随主题底色", "Editor page theme") },
                  { value: "white", label: t("纯白", "White"), testid: "editor-theme-white", ariaLabel: t("编辑器纯白底色", "Editor page white") },
                ]}
                onChange={(editorTheme) => change({ editorTheme })}
              />
            </SRow>
            <SRow
              title={t("代码显示策略", "Code display style")}
              note={t(
                `当前底色默认「${defaultCodeMeta.nameZh}」，可按需切换适配策略组。`,
                `Theme default: ${defaultCodeMeta.nameEn}. Switch among palettes tuned for this ground.`,
              )}
              testid="settings-code-style-row"
            >
              <span className="t-meta text-ink-2">
                {autoActive
                  ? t(`跟随主题（${defaultCodeMeta.nameZh}）`, `Theme default (${defaultCodeMeta.nameEn})`)
                  : (locale === "zh-CN" ? codeStyleMetaOf(resolvedCodeId).nameZh : codeStyleMetaOf(resolvedCodeId).nameEn)}
              </span>
            </SRow>
            <div className="nx-code-style-box" data-testid="settings-code-style-grid">
              <Pressable
                type="button"
                className="nx-code-style-card"
                data-testid="code-style-auto"
                data-active={autoActive || undefined}
                aria-pressed={autoActive}
                onClick={() => change({ codeStyle: "auto" })}
              >
                <div className="nx-code-style-top">
                  <span className="nx-code-style-name">{t("跟随主题默认", "Theme default")}</span>
                  <span
                    className="nx-code-style-dots"
                    data-code-mode={codeGroundMode}
                    data-code-style={codePolicy.defaultStyle}
                    aria-hidden="true"
                  >
                    <span className="nx-code-dot nx-code-dot-comment" />
                    <span className="nx-code-dot nx-code-dot-structure" />
                    <span className="nx-code-dot nx-code-dot-math" />
                    <span className="nx-code-dot nx-code-dot-cite" />
                  </span>
                </div>
                <span className="nx-code-style-tag">
                  {t(`推荐：${defaultCodeMeta.nameZh}`, `Recommended: ${defaultCodeMeta.nameEn}`)}
                </span>
              </Pressable>
              {codePolicy.available.map((id) => {
                const meta = codeStyleMetaOf(id);
                const selected = look.codeStyle === id;
                const isThemeDefault = id === codePolicy.defaultStyle;
                return (
                  <Pressable
                    key={id}
                    type="button"
                    className="nx-code-style-card"
                    data-testid={`code-style-${id}`}
                    data-active={selected || undefined}
                    aria-pressed={selected}
                    onClick={() => change({ codeStyle: id })}
                  >
                    <div className="nx-code-style-top">
                      <span className="nx-code-style-name">
                        {locale === "zh-CN" ? meta.nameZh : meta.nameEn}
                      </span>
                      <span
                        className="nx-code-style-dots"
                        data-code-mode={codeGroundMode}
                        data-code-style={id}
                        aria-hidden="true"
                      >
                        <span className="nx-code-dot nx-code-dot-comment" />
                        <span className="nx-code-dot nx-code-dot-structure" />
                        <span className="nx-code-dot nx-code-dot-math" />
                        <span className="nx-code-dot nx-code-dot-cite" />
                      </span>
                    </div>
                    <span className="nx-code-style-tag">
                      {isThemeDefault
                        ? t("当前底色推荐", "Default for ground")
                        : (locale === "zh-CN" ? meta.descZh : meta.descEn)}
                    </span>
                  </Pressable>
                );
              })}
            </div>
            <SRow
              title={t("命令强调", "Emphasis")}
              note={t("仅对章节与环境骨架加粗，普通命令以配色区分。", "Bold structural landmarks only; regular commands rely on colour.")}
            >
              <Segmented
                label={t("命令强调", "Command emphasis")}
                value={look.emphasis}
                options={[
                  { value: "bold", label: t("加粗骨架", "Structural bold"), testid: "emphasis-bold", ariaLabel: t("加粗结构骨架命令", "Emphasis structural bold") },
                  { value: "plain", label: t("常规", "Plain"), testid: "emphasis-plain", ariaLabel: t("常规命令字重", "Emphasis plain") },
                ]}
                onChange={(emphasis) => change({ emphasis })}
              />
            </SRow>
            <SRow
              title={t("自动折行", "Word wrap")}
              note={t("开启后长行在编辑区内自动换行，关闭后可横向滚动查看。", "Wrap long lines within the editor viewport, or scroll horizontally when off.")}
              testid="settings-word-wrap-row"
            >
              <Segmented
                label={t("自动折行", "Word wrap")}
                value={look.wordWrap ? "on" : "off"}
                options={[
                  { value: "on", label: t("开启", "On"), testid: "word-wrap-on", ariaLabel: t("开启自动折行", "Word wrap on") },
                  { value: "off", label: t("关闭", "Off"), testid: "word-wrap-off", ariaLabel: t("关闭自动折行", "Word wrap off") },
                ]}
                onChange={(val) => change({ wordWrap: val === "on" })}
              />
            </SRow>
            <SRow
              title={t("终端位置", "Terminal position")}
              note={t("停靠在右侧分栏，或置于编辑器与预览下方的类 VS Code 终端布局。", "Dock on the right column, or below the editor and preview like VS Code.")}
              testid="settings-terminal-position"
            >
              <Segmented
                label={t("终端位置", "Terminal position")}
                value={look.terminalPosition}
                options={[
                  { value: "right", label: t("右侧", "Right"), testid: "terminal-position-right", ariaLabel: t("终端位于右侧", "Terminal on right") },
                  { value: "bottom", label: t("下方", "Bottom"), testid: "terminal-position-bottom", ariaLabel: t("终端位于下方", "Terminal at bottom") },
                ]}
                onChange={(terminalPosition) => change({ terminalPosition })}
              />
            </SRow>
          </>
        ) : null}

        {current.id === "write" ? (
          <>
            <SRow title={t("拼写检查", "Spelling")}>
              <Segmented
                label={t("拼写检查", "Spell checking")}
                value={look.spelling ? "on" : "off"}
                options={[
                  { value: "off", label: t("关闭", "Off"), testid: "spelling-off", ariaLabel: t("关闭拼写检查", "Spelling off") },
                  { value: "on", label: t("开启", "On"), testid: "spelling-on", ariaLabel: t("开启拼写检查", "Spelling on") },
                ]}
                onChange={(spelling) => change({ spelling: spelling === "on" })}
              />
            </SRow>
            {look.spelling ? (
              <>
                <SRow title={t("英语拼写变体", "Variety")} note={t("「随文档」将遵循导言区中的 babel 或 polyglossia 设置。", "Document follows the preamble's babel or polyglossia line.")}>
                  <Segmented
                    label={t("英语拼写变体", "English variety")}
                    value={look.spellingVariety}
                    options={[
                      { value: "follow", label: t("随文档", "Document"), testid: "variety-follow", ariaLabel: t("随文档拼写变体", "Variety document") },
                      { value: "british", label: t("英式", "British"), testid: "variety-british", ariaLabel: t("英式英语", "Variety British") },
                      { value: "american", label: t("美式", "American"), testid: "variety-american", ariaLabel: t("美式英语", "Variety American") },
                    ]}
                    onChange={(spellingVariety) => change({ spellingVariety })}
                  />
                </SRow>
                <SRow title={t("学术专业词库", "Science terms")} note={t("涵盖数学、物理、化学、生物与计算机学科术语（仅限英语）。", "Words from mathematics, physics, chemistry, biology and computing. English only.")}>
                  <Segmented
                    label={t("学术专业词库", "Science terms")}
                    value={look.spellingScience ? "on" : "off"}
                    options={[
                      { value: "off", label: t("关闭", "Off"), testid: "science-off", ariaLabel: t("关闭学术词库", "Science terms off") },
                      { value: "on", label: t("开启", "On"), testid: "science-on", ariaLabel: t("开启学术词库", "Science terms on") },
                    ]}
                    onChange={(science) => change({ spellingScience: science === "on" })}
                  />
                </SRow>
                {hasProject ? <AddedWords /> : null}
              </>
            ) : null}
            <SRow
              title={t("语法检查", "Grammar")}
              note={
                projectLanguage && projectLanguage !== "en"
                  ? t("仅支持英文文档，当前项目为其他语言时将自动暂停。", "English only, so it rests while this project is spelled in another language.")
                  : t("完全在浏览器本地运行，不上传文本。首次启用需下载约 16 MB 词典。", "Checked in the browser, nothing sent. Fetched the first time, 16 MB.")
              }
            >
              <Segmented
                label={t("语法检查", "Grammar checking")}
                value={look.grammar ? "on" : "off"}
                options={[
                  { value: "off", label: t("关闭", "Off"), testid: "grammar-off", ariaLabel: t("关闭语法检查", "Grammar off") },
                  { value: "on", label: t("开启", "On"), testid: "grammar-on", ariaLabel: t("开启语法检查", "Grammar on") },
                ]}
                onChange={(grammar) => change({ grammar: grammar === "on" })}
              />
            </SRow>
            <SwitchRow
              title={t("悬停预览卡片", "Hover cards")}
              checked={look.hover}
              off={t(`仍可使用 ${shortcut("Mod-click").both} 跳转引用或文件。`, `${shortcut("Mod-click").both} still follows a reference or a file.`)}
              onChange={(hover) => change({ hover })}
              testid="hover-cards"
            />
            {look.hover ? (
              <SRow title={t("启用范围", "Show for")} stack testid="hover-kinds">
                <div className="nx-settings-chips">
                  {HOVER_KINDS.map((kind) => (
                    <ChipToggle
                      key={kind}
                      pressed={look.hoverKinds[kind]}
                      data-testid={`hover-${kind}`}
                      onChange={(pressed) => change({ hoverKinds: { ...look.hoverKinds, [kind]: pressed } })}
                    >
                      {t(HOVER_LABELS_ZH[kind], HOVER_LABELS[kind])}
                    </ChipToggle>
                  ))}
                </div>
              </SRow>
            ) : null}
            <SRow
              title={t("键位方案", "Keymap")}
              note={
                look.keymap !== "default"
                  ? t("任何键位下的撤销操作都仅撤销您的输入，不会影响协作者的修改。", "Undo stays the document's under either: it undoes what you typed, never what a collaborator did.")
                  : undefined
              }
            >
              <Segmented
                label={t("编辑器键位方案", "Editor keymap")}
                value={look.keymap}
                options={[
                  { value: "default", label: t("默认", "Default"), testid: "keymap-default", ariaLabel: t("默认键位", "Keymap default") },
                  { value: "vim", label: "Vim", testid: "keymap-vim", ariaLabel: "Keymap Vim" },
                  { value: "emacs", label: "Emacs", testid: "keymap-emacs", ariaLabel: "Keymap Emacs" },
                ]}
                onChange={(keymap) => change({ keymap })}
              />
            </SRow>
            <SRow title={t("预览清晰度", "Preview")}>
              <Segmented
                label={t("预览清晰度", "Preview quality")}
                value={look.preview}
                options={[
                  { value: "faster", label: t("流畅", "Faster"), testid: "preview-faster", ariaLabel: t("流畅预览", "Preview faster") },
                  { value: "balanced", label: t("均衡", "Balanced"), testid: "preview-balanced", ariaLabel: t("均衡预览", "Preview balanced") },
                  { value: "sharper", label: t("高清", "Sharper"), testid: "preview-sharper", ariaLabel: t("高清预览", "Preview sharper") },
                ]}
                onChange={(preview) => change({ preview })}
              />
            </SRow>
          </>
        ) : null}

        {current.id === "quick-input" ? <QuickInputSettings keymap={look.keymap} /> : null}

        {current.id === "project" && projectId ? (
          <>
            <SwitchRow
              title={t("输入时自动编译", "Compile as you type")}
              checked={project.autocompile}
              off={t(`按 ${shortcut("Mod-S").both} 或点击底部状态栏「编译」。`, `${shortcut("Mod-S").both} compiles. Or Compile in the strip.`)}
              onChange={(autocompile) => toggle({ autocompile })}
            />
            <SwitchRow
              title={t("在正文中标记错误", "Mark errors in the text")}
              checked={project.markErrors}
              off={t("状态栏仍会统计错误数量。", "The status strip still counts them.")}
              onChange={(markErrors) => toggle({ markErrors })}
            />
            <SwitchRow
              title={t("在正文中标记警告", "Mark warnings in the text")}
              checked={project.markWarnings}
              off={t("警告仍保留在诊断列表中。", "They stay in the diagnostics list.")}
              onChange={(markWarnings) => toggle({ markWarnings })}
            />
            {Object.keys(project.hiddenWarnings).length ? (
              <HiddenWarningsRow projectId={projectId} table={project.hiddenWarnings} />
            ) : null}
            <SwitchRow
              title={t("保留全部历史版本", "Keep every version")}
              checked={project.keepAllVersions}
              on={t(
                "保留每一次保存快照，不自动清理（不包含未追踪的大文件或缓存目录）。",
                KEEP_ALL_ON,
              )}
              off={t(
                "较早的密集快照会自动精简以节省空间，但重要里程碑会保留。",
                KEEP_ALL_OFF,
              )}
              onChange={(keepAllVersions) => toggle({ keepAllVersions })}
              testid="settings-keep-all"
            />
            <NotSharedRow projectId={projectId} list={project.notShared} />
            <SwitchRow
              title={t("忽略编译产物", "Leave out build files")}
              checked={project.notSharedDefaults}
              on={t("不同步 build、out 目录及与 .tex 同名的 .aux、.log 等临时文件。", "build and out folders, and .aux, .log and the like beside a .tex of the same name.")}
              off={t("编译产物将像普通文件一样参与同步。", "They are shared like any other file.")}
              onChange={(notSharedDefaults) => void setNotShared(projectId, { notSharedDefaults })}
              testid="settings-not-shared-defaults"
            />
            {provider === "claude" ? <RemoteRow projectId={projectId} /> : null}
            <SRow
              title={t("编译引擎", "Engine")}
              stack
              note={
                <>
                  {t("文档顶部的 ", "A ")}
                  <span className="font-mono">% !TeX program = xelatex</span>
                  {t(" 声明优先级高于此处设置。", " line at the top of a document wins over this.")}
                </>
              }
            >
              <Segmented
                label={t("编译引擎", "Engine")}
                className="nx-segmented-wrap nx-engine-segmented"
                value={(project.engine || "") as Engine | ""}
                options={[
                  { value: "", label: t("自动", "Auto"), testid: "engine-auto" },
                  { value: "pdflatex", label: "pdflatex", testid: "engine-pdflatex" },
                  { value: "xelatex", label: "xelatex", testid: "engine-xelatex" },
                  { value: "lualatex", label: "lualatex", testid: "engine-lualatex" },
                  {
                    value: "bangtex",
                    label: "BangTex",
                    testid: "engine-bangtex",
                    badge: "Beta",
                    tooltip: t(
                      "这是 TexBang 基于 XeTeX 重构的引擎，提升了编译速度。",
                      "A TexBang engine refactored from XeTeX for faster compilation.",
                    ),
                    ariaLabel: t(
                      "BangTex（Beta）：这是 TexBang 基于 XeTeX 重构的引擎，提升了编译速度。",
                      "BangTex (Beta): A TexBang engine refactored from XeTeX for faster compilation.",
                    ),
                  },
                ]}
                onChange={(engine) => toggle({ engine })}
              />
            </SRow>
            <LanguageRow
              projectId={projectId}
              chosen={project.language}
              onChange={(language) => toggle({ language })}
            />
            {project.shellEscape !== "off" ? (
              <ShellEscapeRow state={project.shellEscape} projectId={projectId} />
            ) : null}
          </>
        ) : null}

        {current.id === "install" ? (
          <>
            <SRow title={t("密码与已授权浏览器", "Password and browsers")}>
              <Button
                variant="ghost"
                data-testid="open-access"
                onClick={() => {
                  onClose();
                  onOpenAccess();
                }}
              >
                {t("打开", "Open")}
              </Button>
            </SRow>
            {onChangeAgent ? (
              <SRow
                title={t("写作助手", "Writing agent")}
                note={provider === "none" ? t("未配置。", "Not set up.") : `${agentName(provider)}.`}
              >
                <Button
                  variant={provider === "none" ? "pen" : "ghost"}
                  data-testid="change-agent"
                  onClick={() => {
                    onClose();
                    onChangeAgent();
                  }}
                >
                  {provider === "none" ? t("配置", "Set up") : t("更改", "Change")}
                </Button>
              </SRow>
            ) : null}
            {provider === "claude" ? <CompactRow /> : null}
            <ContactRow />
          </>
        ) : null}

        <div className="nx-sheet-foot nx-settings-foot">
          <Button variant="ghost" onClick={onClose}>{t("完成", "Done")}</Button>
        </div>
      </div>
    </Sheet>
  );
}

/** One setting: a title, a subtitle only where it earns its place, and
 *  the control at the right. */
function SRow({
  title,
  note,
  children,
  testid,
  stack = false,
}: {
  title: string;
  note?: ReactNode;
  children: ReactNode;
  testid?: string;
  /** The control under the title rather than at its right: for a run of
   *  chips, which is wider than a row's tail. */
  stack?: boolean;
}) {
  return (
    <div className="nx-settings-row" data-testid={testid} data-stack={stack ? "" : undefined}>
      <div className="nx-settings-text">
        <span>{title}</span>
        {note ? <small>{note}</small> : null}
      </div>
      {children}
    </div>
  );
}

function SwitchRow({
  title,
  checked,
  on,
  off,
  onChange,
  testid,
}: {
  title: string;
  checked: boolean;
  /** What a switch that is on still does not do, where that needs saying. */
  on?: string;
  /** What still happens once this is off. */
  off: string;
  onChange: (checked: boolean) => void;
  testid?: string;
}) {
  const id = useLabelId();
  return (
    <div className="nx-settings-row">
      <div className="nx-settings-text">
        <span id={id}>{title}</span>
        {checked ? (on ? <small>{on}</small> : null) : <small>{off}</small>}
      </div>
      <Switch checked={checked} onChange={onChange} aria-labelledby={id} data-testid={testid} />
    </div>
  );
}

/** What a share leaves out: the project's list from `nexttex.toml`, as
 *  removable chips, and a field to add a name, a `folder/` or a `*.ext`.
 *  Every member keeps their own copy of what is on it. */
function NotSharedRow({ projectId, list }: { projectId: string; list: string[] }) {
  const t = usePick();
  const [entry, setEntry] = useState("");
  const add = async () => {
    const pattern = entry.trim();
    if (!pattern || list.includes(pattern)) {
      setEntry("");
      return;
    }
    if (await setNotShared(projectId, { notShared: [...list, pattern] })) setEntry("");
  };
  return (
    <SRow
      title={t("不与协作者同步的文件", "Not shared with collaborators")}
      note={t("每位成员各自保留本地副本。", "Each member keeps their own copy of these.")}
      testid="settings-not-shared"
    >
      <div className="flex max-w-[60%] flex-col items-end gap-1.5">
        {list.length ? (
          <div className="flex flex-wrap justify-end gap-1.5">
            {list.map((pattern) => (
              <Chip
                key={pattern}
                mono
                onRemove={() =>
                  void setNotShared(projectId, { notShared: list.filter((item) => item !== pattern) })
                }
                removeLabel={t(`重新共享 ${pattern}`, `Share ${pattern} again`)}
              >
                {pattern}
              </Chip>
            ))}
          </div>
        ) : null}
        <div className="flex w-65 items-center gap-1.5">
          <Field
            frameClassName="min-w-0 flex-1"
            value={entry}
            placeholder={t("文件名、folder/ 或 *.ext", "A name, a folder/ or *.ext")}
            aria-label={t("添加不同步规则", "Add to what is not shared")}
            onChange={(event) => setEntry(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                event.preventDefault();
                void add();
              }
            }}
          />
          <Button variant="ghost" onClick={() => void add()} disabled={!entry.trim()}>
            {t("添加", "Add")}
          </Button>
        </div>
      </div>
    </SRow>
  );
}

function HiddenWarningsRow({
  projectId,
  table,
}: {
  projectId: string;
  table: Record<string, string[]>;
}) {
  const t = usePick();
  return (
    <SRow
      title={t("已隐藏的警告", "Hidden warnings")}
      note={t("此类警告将不显示在编译结果中，错误永远不会隐藏。", "Warnings like these are left out of this project's builds. Errors never are.")}
      testid="settings-hidden-warnings"
    >
      <div className="flex max-w-[60%] flex-wrap justify-end gap-1.5">
        {Object.entries(table).flatMap(([document, shapes]) =>
          shapes.map((shape) => (
            <Chip
              key={`${document}\u0000${shape}`}
              mono
              title={`${document}: ${shape}`}
              onRemove={() => void showWarnings(projectId, document, shape)}
              removeLabel={t(`恢复显示 ${document} 中的 ${shape}`, `Show ${shape} in ${document} again`)}
            >
              <span className="block max-w-60 truncate">{`${document}: ${shape}`}</span>
            </Chip>
          )),
        )}
      </div>
    </SRow>
  );
}

function RemoteRow({ projectId }: { projectId: string }) {
  const t = usePick();
  const session = useStore((s) => s.session);
  useEffect(() => {
    if (session === null) api.agentSession(projectId).then((answer) => set({ session: answer })).catch(() => undefined);
  }, [projectId, session]);
  if (!session?.available || session.account?.remoteAvailable === false) return null;
  const note = t(
    "仅限本机生效，此选项会从您的 Claude 账号建立连接。远程发起的轮次不会弹出授权确认卡片。",
    REMOTE_NOTE,
  );
  return (
    <SwitchRow
      title={t("远程控制", "Remote control")}
      checked={Boolean(session.remote?.enabled)}
      on={note}
      off={note}
      testid="settings-remote"
      onChange={async (remote) => {
        try {
          set({ session: await api.setAgentSession(projectId, { remote }) });
        } catch (error: any) {
          set({ error: error.message });
        }
      }}
    />
  );
}

const REMOTE_NOTE =
  "On this computer only, since it opens a connection from your Claude account. A turn sent this way gets no cards: what Claude would ask about is refused.";

function CompactRow() {
  const t = usePick();
  const [percent, setPercent] = useState<number | null>(null);
  useEffect(() => {
    api.agentStatus().then((answer) => setPercent(answer.compactPercent ?? 60)).catch(() => undefined);
  }, []);
  if (percent === null) return null;
  return (
    <SRow
      title={t("对话自动摘要阈值", "Summarize the conversation at")}
      note={t("占模型上下文窗口的比例。较低的值更省额度，较高的值可保留更多原文细节。", "Of the model's window. Lower keeps each step lighter on the plan; higher keeps more of the conversation word for word.")}
      testid="settings-compact"
    >
      <Stepper
        what={t("摘要阈值", "point")}
        verbs={[t("更早", "Earlier"), t("更晚", "Later")]}
        value={percent}
        steps={COMPACT_STEPS}
        display={`${percent}%`}
        onChange={async (next) => {
          try {
            const answer = await api.setCompactPercent(next);
            setPercent(answer.compactPercent);
            const current = get().session;
            if (current) set({ session: { ...current, compactPercent: answer.compactPercent } });
          } catch (error: any) {
            set({ error: error.message });
          }
        }}
      />
    </SRow>
  );
}

function ContactRow() {
  const t = usePick();
  const [saved, setSaved] = useState<string | null>(null);
  const [fixed, setFixed] = useState(false);
  const [entry, setEntry] = useState("");
  const [problem, setProblem] = useState("");
  useEffect(() => {
    api
      .contact()
      .then((answer) => {
        setSaved(answer.address);
        setEntry(answer.address);
        setFixed(answer.fromEnvironment);
      })
      .catch(() => undefined);
  }, []);
  if (saved === null) return null;
  const save = async () => {
    try {
      const answer = await api.setContact(entry.trim());
      setSaved(answer.address);
      setEntry(answer.address);
      setProblem("");
    } catch (error: any) {
      setProblem(error.message);
    }
  };
  const changed = entry.trim() !== saved;
  return (
    <SRow
      title={t("文献检索联系邮箱", "Contact for reference lookups")}
      note={
        problem ? (
          <span className="text-error">{problem}</span>
        ) : fixed ? (
          t("由本机环境变量 NEXTTEX_CONTACT 指定。", "Set by NEXTTEX_CONTACT on this computer.")
        ) : (
          t("附带邮箱可让 Crossref 与 OpenAlex 分配更快的礼貌池并减少限流，仅发送给这两项服务。", "Crossref and OpenAlex answer sooner, and refuse less, when a lookup says who is asking. Sent to them only.")
        )
      }
      testid="settings-contact"
    >
      <div className="flex w-65 items-center gap-1.5">
        <Field
          frameClassName="min-w-0 flex-1"
          type="email"
          value={entry}
          disabled={fixed}
          placeholder="you@example.org"
          aria-label={t("文献检索联系邮箱", "Contact for reference lookups")}
          data-testid="settings-contact-field"
          onChange={(event) => setEntry(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && changed) {
              event.preventDefault();
              void save();
            }
          }}
        />
        {changed && !fixed ? (
          <Button variant="ghost" data-testid="settings-contact-save" onClick={() => void save()}>
            {t("保存", "Save")}
          </Button>
        ) : null}
      </div>
    </SRow>
  );
}

function ShellEscapeRow({
  state,
  projectId,
}: {
  state: "asked" | "on";
  projectId: string;
}) {
  const t = usePick();
  const [busy, setBusy] = useState(false);
  const [asked, setAsked] = useState(false);
  const answer = async (allow: boolean) => {
    if (allow && !asked) {
      setAsked(true);
      return;
    }
    setBusy(true);
    try {
      const body = await api.allowShellEscape(projectId, allow);
      set({ settings: { ...get().settings, shellEscape: body.shellEscape } });
      setAsked(false);
    } catch {
      set({ error: t("无法保存该授权设置。", "Could not save that answer.") });
    } finally {
      setBusy(false);
    }
  };
  return (
    <SRow
      title="Shell escape"
      note={state === "on" ? t("已在本机允许。", "Allowed on this computer.") : t("此项目请求启用。", "The project asks for it.")}
      testid="shell-escape-row"
    >
      {state === "on" ? (
        <Button variant="ghost" data-testid="shell-escape-revoke" disabled={busy} onClick={() => void answer(false)}>
          {t("撤销授权", "Revoke")}
        </Button>
      ) : (
        <Button
          variant={asked ? "pen" : "ghost"}
          data-testid="shell-escape-allow"
          disabled={busy}
          onClick={() => void answer(true)}
        >
          {asked ? t("确认在本机允许", "Yes, allow it on this computer") : t("允许", "Allow")}
        </Button>
      )}
    </SRow>
  );
}

function AddedWords() {
  const t = usePick();
  const projectId = useStore((s) => s.projectId);
  const [words, setWords] = useState<string[] | null>(null);
  const [problem, setProblem] = useState("");

  useEffect(() => {
    if (!projectId) return;
    let dropped = false;
    api
      .dictionary(projectId)
      .then((answer) => !dropped && setWords(answer.words))
      .catch(() => !dropped && setWords([]));
    return () => {
      dropped = true;
    };
  }, [projectId]);

  const forget = async (word: string) => {
    if (!projectId) return;
    try {
      const answer = await api.forgetWord(projectId, word);
      setWords(answer.words);
      setProblem("");
      set({ dictionaryStamp: get().dictionaryStamp + 1 });
    } catch (error: any) {
      setProblem(error.message);
    }
  };

  if (!words || words.length === 0) return null;

  return (
    <SRow title={t("自定义词汇", "Words you added")} note={problem ? <span className="text-error">{problem}</span> : t("随本项目保存。", "Kept with this project.")}>
      <div className="flex max-w-[60%] flex-wrap justify-end gap-1.5">
        {words.map((word) => (
          <Chip key={word} onRemove={() => forget(word)} removeLabel={t(`移除「${word}」`, `Forget ${word}`)}>
            {word}
          </Chip>
        ))}
      </div>
    </SRow>
  );
}

const LANGUAGES = [
  { value: "en", labelZh: "英语", labelEn: "English" },
  { value: "de", labelZh: "德语", labelEn: "German" },
  { value: "fr", labelZh: "法语", labelEn: "French" },
  { value: "es", labelZh: "西班牙语", labelEn: "Spanish" },
  { value: "pt", labelZh: "葡萄牙语", labelEn: "Portuguese" },
] as const;

function LanguageRow({
  projectId,
  chosen,
  onChange,
}: {
  projectId: string;
  chosen: string;
  onChange: (language: string) => void;
}) {
  const t = usePick();
  const activePreview = useStore((s) => s.activePreview);
  const [declared, setDeclared] = useState<{ code: string; line: string } | null>(null);
  useEffect(() => {
    let live = true;
    api
      .symbols(projectId)
      .then((symbols) => {
        if (!live) return;
        const all = symbols.languages ?? {};
        setDeclared((activePreview && all[activePreview]) || Object.values(all)[0] || null);
      })
      .catch(() => live && setDeclared(null));
    return () => {
      live = false;
    };
  }, [projectId, activePreview]);
  const value = (chosen || declared?.code || "en") as (typeof LANGUAGES)[number]["value"];
  return (
    <SRow
      title={t("拼写检查语言", "Spelling language")}
      note={
        !chosen && declared ? (
          <>
            {t("由导言区推荐：", "Suggested by ")}
            <span className="whitespace-nowrap font-mono">{declared.line}</span>
            {t("。", ".")}
          </>
        ) : undefined
      }
    >
      <Segmented
        label={t("拼写检查语言", "Spelling language")}
        testid="spelling-language"
        value={value}
        options={LANGUAGES.map((option) => ({
          value: option.value,
          label: t(option.labelZh, option.labelEn),
          testid: `language-${option.value}`,
        }))}
        onChange={(language) => onChange(language === "en" ? (declared ? "en" : "") : language)}
      />
    </SRow>
  );
}
