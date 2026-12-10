/** What the dot beside the preview says, as a function of what is known.
 *
 *  Split out of the component so it can be reasoned about and tested
 *  without a browser: nine states, evaluated in order, first match wins.
 *
 *  The dot answers one question -- **does the picture match the text** --
 *  and the label beside it answers the other, which is what the last build
 *  had to say.  That split is what makes the ordinary writing loop quiet.
 *  Compiling and out-of-date are the same yellow, and the breathe waits
 *  400ms, so a normal keystroke-to-build cycle is
 *
 *      green -> (keystroke) yellow -> (build) green
 *
 *  Two colour changes and no animation at all.  The dot only ever moves
 *  when a build is genuinely slow, which is the same argument the sweeping
 *  hairline was making before it -- said in a dot instead of across the
 *  full width of the strip, in the corner of the eye, for as long as the
 *  build took.
 *
 *  It also means yellow no longer means "there are warnings".  Warnings are
 *  a fact about the source and they have three other places to say so; the
 *  preview being behind is a fact about the preview, which is what the dot
 *  beside the preview should be describing.  A document with chktex noise
 *  and a current build therefore shows a green dot reading `2 warnings`,
 *  which is true on both counts.
 */

import { shortcut } from "../keys";
import { pick } from "../i18n";

export type Outcome = "ok" | "errors" | "cancelled" | "timeout" | "failed" | "no_engine";

export type StatusInput = {
  compiling: boolean;
  /** Whether the build has been running long enough to be worth animating. */
  slow: boolean;
  /** Whether anything has been edited since the last build started. */
  stale: boolean;
  /** The last build that said anything, or null if there has not been one. */
  result: { durationMs: number; outcome?: Outcome; engine?: string } | null;
  errors: number;
  warnings: number;
  /** Errors from a build whose file changed while it ran, which `errors`
   *  leaves out: TeX read half an edit, and the next build reads it whole. */
  transient?: number;
  /** Only used to say how to get a build when none is coming by itself. */
  autocompile: boolean;
};

export type StatusDot = {
  /** Read by tests and by the e2e suite; the colour classes are not. */
  state: "compiling" | "stale" | "timeout" | "failed" | "errors" | "built" | "ready";
  dot: string;
  label: string;
  clickable: boolean;
  hint: string;
};

/** What the strip says when it is not saying anything about a build in
 *  flight: errors first, then warnings, then how long the last one took. */
function restingLabel(input: StatusInput): string {
  if (input.errors) {
    return pick(
      `${input.errors} 个错误`,
      `${input.errors} ${input.errors === 1 ? "error" : "errors"}`,
    );
  }
  if (input.warnings) {
    return pick(
      `${input.warnings} 个警告`,
      `${input.warnings} ${input.warnings === 1 ? "warning" : "warnings"}`,
    );
  }
  if (input.result) {
    const secs = (input.result.durationMs / 1000).toFixed(2);
    return pick(`已编译 ${secs}s`, `Built ${secs}s`);
  }
  return pick("尚未编译", "Not built yet");
}

export function statusFor(input: StatusInput): StatusDot {
  const findings = input.errors > 0 || input.warnings > 0;
  const outcome = input.result?.outcome;

  if (input.compiling) {
    return {
      state: "compiling",
      dot: input.slow ? "nx-breathe" : "bg-warn",
      label: pick("编译中", "Compiling"),
      clickable: false,
      hint: pick("正在编译", "Building"),
    };
  }

  if (input.stale) {
    return {
      state: "stale",
      dot: "bg-warn",
      label: restingLabel(input),
      clickable: findings,
      hint: input.autocompile
        ? pick("预览落后于源码", "The preview is older than the source")
        : pick(
            `预览落后于源码。按 ${shortcut("Mod-S").both} 编译`,
            `The preview is older than the source. ${shortcut("Mod-S").both} to compile`,
          ),
    };
  }

  if (outcome === "timeout") {
    return {
      state: "timeout",
      dot: "bg-error",
      label: pick("编译超时", "Build timed out"),
      clickable: findings,
      hint: pick("latexmk 未能在时限内完成", "latexmk did not finish"),
    };
  }

  if (outcome === "failed" || outcome === "no_engine") {
    const engine = outcome === "no_engine" && input.result?.engine;
    return {
      state: "failed",
      dot: "bg-error",
      label: pick("编译失败", "Build failed"),
      clickable: findings,
      hint: engine
        ? pick(`未安装 ${engine}`, `${engine} is not installed`)
        : pick("编译未能启动", "The build did not run"),
    };
  }

  if (input.errors) {
    return {
      state: "errors",
      dot: "bg-error",
      label: restingLabel(input),
      clickable: true,
      hint: pick("当前预览来自上一次成功编译", "The preview is from the last build that worked"),
    };
  }

  if (outcome === "errors" && input.transient) {
    return {
      state: "stale",
      dot: "bg-warn",
      label: restingLabel(input),
      clickable: true,
      hint: pick("编译期间文件已修改", "The file changed while this was building"),
    };
  }

  if (outcome === "errors") {
    return {
      state: "failed",
      dot: "bg-error",
      label: pick("编译失败", "Build failed"),
      clickable: false,
      hint: pick("LaTeX 中止且日志未指明出错行", "LaTeX stopped and the log gave no line"),
    };
  }

  if (input.result) {
    return {
      state: "built",
      dot: "bg-ok",
      label: restingLabel(input),
      clickable: input.warnings > 0,
      hint: pick("预览与源码一致", "The preview matches the source"),
    };
  }

  return {
    state: "ready",
    dot: "border border-ink-3",
    label: pick("就绪", "Ready"),
    clickable: false,
    hint: "",
  };
}

/** Whether the page a writer is looking at still has `??` in it.
 *
 *  A fast build is one pdflatex pass, which is what makes typing feel
 *  immediate, and one pass cannot resolve a reference or a citation. So the
 *  preview shows `??` where a number should be, and until now the only
 *  thing on any screen about it was a warning count in a strip a pane away,
 *  with `mark_warnings` off by default and the drawer never opening itself.
 *  The writer sees `??` on the page and nothing telling them it is the
 *  build rather than their document.
 *
 *  Both halves are needed. A full pass that still has undefined references
 *  means a label really is missing, which is the writer's problem and a
 *  different sentence; a fast pass with no `??` has nothing to say.
 */
export function referencesPending(
  result: { enginePass?: string } | null,
  diagnostics: { message?: string }[],
): boolean {
  if (!result || result.enginePass !== "fast") return false;
  return diagnostics.some((item) =>
    /undefined|Citation .*undefined|Reference .*undefined/i.test(item.message ?? ""),
  );
}
