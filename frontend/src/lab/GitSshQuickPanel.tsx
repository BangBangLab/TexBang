import { lazy, Suspense, useEffect, useState } from "react";
import { usePick } from "../i18n";
import { Button } from "../ui/Button";
import { Chip, Field } from "../ui/controls";
import { labApi, type GitSshInfo, type ProjectRole } from "./api";
import { gitCloneCommand, gitSshProjectUrl, resolveGitSshHost } from "./ssh-guide/commands";

const SshKeysSheet = lazy(() => import("./SshKeysSheet"));
const SshGuideSheet = lazy(() => import("./ssh-guide/SshGuideSheet"));

/** Reusable project-scoped Git-over-SSH panel embedded in the Share sheet/drawer. */
export default function GitSshQuickPanel({
  projectId,
  myRole,
}: {
  projectId: string;
  myRole?: ProjectRole;
}) {
  const t = usePick();
  const [info, setInfo] = useState<GitSshInfo | null>(null);
  const [copied, setCopied] = useState<"url" | "clone" | "">("");
  const [keysOpen, setKeysOpen] = useState(false);
  const [guideOpen, setGuideOpen] = useState(false);

  useEffect(() => {
    let alive = true;
    void labApi
      .gitSshInfo()
      .then((res) => {
        if (alive) setInfo(res);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, []);

  if (!info || !info.enabled) return null;

  const host = resolveGitSshHost(info);
  const repoUrl = gitSshProjectUrl(host, info.port, projectId, info.username);
  const cloneCmd = gitCloneCommand(host, info.port, projectId, info.username);
  const readOnly = myRole === "viewer";

  const copy = async (kind: "url" | "clone", value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(kind);
      window.setTimeout(() => setCopied(""), 1800);
    } catch {
      setCopied("");
    }
  };

  return (
    <div className="nx-git-ssh-card" data-testid="git-ssh-quick-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <span className="t-meta font-semibold text-ink">
            {t("本机 Git over SSH 同步", "Local Git over SSH sync")}
          </span>
          <Chip>{readOnly ? t("只读 (clone/pull)", "Read-only") : t("可读写 (push/pull)", "Read & push")}</Chip>
        </div>
        <div className="flex items-center gap-1.5">
          <Button
            variant="quiet"
            size="sm"
            data-testid="project-git-ssh-keys"
            onClick={() => setKeysOpen(true)}
          >
            {t("管理本机公钥…", "My SSH keys…")}
          </Button>
          <Button
            variant="ghost"
            size="sm"
            data-testid="project-git-ssh-guide"
            onClick={() => setGuideOpen(true)}
          >
            {t("图文教程", "Visual guide")}
          </Button>
        </div>
      </div>

      <Field
        readOnly
        value={cloneCmd}
        aria-label={t("Git SSH 克隆命令", "Git SSH clone command")}
        className="nx-field-mono"
        frameClassName="mt-2 w-full"
        trailing={
          <span className="flex items-center gap-1">
            <Button
              variant="quiet"
              size="inline"
              data-testid="copy-git-ssh-url"
              onClick={() => void copy("url", repoUrl)}
            >
              {copied === "url" ? t("已复制地址", "Copied URL") : t("复制地址", "Copy URL")}
            </Button>
            <Button
              variant={copied === "clone" ? "pen" : "ghost"}
              size="inline"
              data-testid="copy-git-ssh-clone"
              onClick={() => void copy("clone", cloneCmd)}
            >
              {copied === "clone" ? t("已复制", "Copied") : t("复制命令", "Copy clone")}
            </Button>
          </span>
        }
      />

      {keysOpen ? (
        <Suspense fallback={null}>
          <SshKeysSheet
            initialTab="git-push"
            projectId={projectId}
            onClose={() => setKeysOpen(false)}
          />
        </Suspense>
      ) : null}

      {guideOpen ? (
        <Suspense fallback={null}>
          <SshGuideSheet
            initialMode="git-push"
            gitInfo={info}
            projectId={projectId}
            onClose={() => setGuideOpen(false)}
          />
        </Suspense>
      ) : null}
    </div>
  );
}
