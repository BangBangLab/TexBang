import { generateKeyPairSync } from "node:crypto";
import { createServer } from "node:net";
import { test, expect } from "../fixtures";
import { seedProject, startServer } from "../server";

test.use({ language: "default" });

/** End-to-end coverage for:
 *  1. Streamlined "Other ways in" (no duplicate Upload zip) and zip-free "Bring one from elsewhere".
 *  2. Streamlined empty-host "Open an SSH folder" -> jump to "Manage keys & hosts".
 *  3. Dual-tab SSH manager, project-level Git-over-SSH panel (auto browser hostname),
 *     client SSH key registration, and OS-switchable (Windows/macOS/Linux) 2.5D visual guide.
 */

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const srv = createServer();
    srv.listen(0, "127.0.0.1", () => {
      const addr = srv.address();
      const port = typeof addr === "object" && addr ? addr.port : 0;
      srv.close(() => resolve(port));
    });
    srv.on("error", reject);
  });
}

function makeEd25519PublicKey(): string {
  const { publicKey } = generateKeyPairSync("ed25519");
  const der = publicKey.export({ format: "der", type: "spki" }) as Buffer;
  // Last 32 bytes of Ed25519 SPKI DER are the raw public key bytes.
  const raw = der.subarray(der.length - 32);
  const typeBuf = Buffer.from("ssh-ed25519", "ascii");
  const len = (n: number) => {
    const b = Buffer.alloc(4);
    b.writeUInt32BE(n, 0);
    return b;
  };
  const wire = Buffer.concat([len(typeBuf.length), typeBuf, len(raw.length), raw]);
  return `ssh-ed25519 ${wire.toString("base64")} e2e@laptop`;
}

test("streamlines Other ways in, removes zip from Bring, and opens empty-host SSH setup and visual guide", async ({ tab }) => {
  await tab.getByTestId("switch-project").click();
  await expect(tab.getByTestId("project-views")).toBeVisible();

  // 1. "其他方式" has exactly 2 entries (no Upload zip).
  await tab.getByTestId("ways-open").click();
  const menu = tab.getByTestId("ways-menu");
  await expect(menu).toBeVisible();
  await expect(menu.getByRole("menuitem")).toHaveCount(2);
  await expect(menu.getByRole("menuitem", { name: /打开 SSH 文件夹/ })).toBeVisible();
  await expect(menu.getByRole("menuitem", { name: /从外部导入/ })).toBeVisible();

  // 2. "从外部导入" has no zip copy or browse button, and refuses plain invalid text.
  await menu.getByRole("menuitem", { name: /从外部导入/ }).click();
  const bringSheet = tab.getByTestId("way-form");
  await expect(bringSheet).toBeVisible();
  await expect(bringSheet.getByTestId("bring-source")).toBeVisible();
  await expect(bringSheet.getByTestId("browse-folder")).toHaveCount(0);
  await expect(bringSheet).not.toContainText(".zip");
  await bringSheet.getByTestId("bring-source").fill("my thesis");
  await bringSheet.getByRole("button", { name: "开始导入" }).click();
  await expect(bringSheet).toContainText("请输入有效的 arXiv 编号或 Git 仓库链接");
  await tab.keyboard.press("Escape");
  await expect(bringSheet).toHaveCount(0);

  // 3. "新建项目" still keeps optional zip upload.
  await tab.getByTestId("new-project").click();
  const createSheet = tab.getByTestId("way-form");
  await expect(createSheet.getByTestId("browse-folder")).toBeVisible();
  await tab.keyboard.press("Escape");

  // 4. "打开 SSH 文件夹" with no configured hosts shows clean prompt + jump button.
  await tab.getByTestId("ways-open").click();
  await tab.getByTestId("ways-menu").getByRole("menuitem", { name: /打开 SSH 文件夹/ }).click();
  const picker = tab.getByTestId("ssh-project-picker");
  await expect(picker).toBeVisible();
  await expect(picker.getByTestId("ssh-no-hosts")).toBeVisible();
  await expect(picker.locator("select")).toHaveCount(0);
  await expect(picker).not.toContainText("~/.ssh/config");

  // 5. Jump directly into "管理密钥与主机" on Campus server tab, generate a key, and open Visual guide.
  await picker.getByTestId("manage-ssh-keys").click();
  const keysSheet = tab.getByTestId("ssh-keys-sheet");
  await expect(keysSheet).toBeVisible();
  await expect(keysSheet.getByTestId("ssh-remote-server-panel")).toBeVisible();

  await keysSheet.getByTestId("ssh-key-name").fill("campus-gpu");
  await keysSheet.getByTestId("ssh-key-generate").click();
  await expect(keysSheet.getByTestId("ssh-key-list")).toContainText("campus-gpu");

  await keysSheet.getByTestId("open-ssh-guide").click();
  const guide = tab.getByTestId("ssh-guide-sheet");
  await expect(guide).toBeVisible();
  await expect(guide.getByTestId("ssh-campus-warning")).toContainText("校园网");
  // Real generated public key is embedded right into the ready-to-run server command.
  await expect(guide.getByTestId("guide-cmd-authorize")).toContainText("ssh-ed25519 ");
  await expect(guide.getByTestId("guide-cmd-authorize")).not.toContainText("<PASTE_TEXBANG_PUBLIC_KEY_HERE>");

  // Switch across Windows, macOS, and Linux terminal views.
  await guide.getByTestId("ssh-guide-os-windows").click();
  await expect(guide.getByTestId("mini-terminal-windows")).toBeVisible();
  await guide.getByTestId("ssh-guide-os-macos").click();
  await expect(guide.getByTestId("mini-terminal-macos")).toBeVisible();
  await guide.getByTestId("ssh-guide-os-linux").click();
  await expect(guide.getByTestId("mini-terminal-linux")).toBeVisible();

  // Switch to Local Git push guide and verify OS-specific commands.
  await guide.getByTestId("ssh-guide-mode-git").click();
  await guide.getByTestId("ssh-guide-os-windows").click();
  await expect(guide.getByTestId("guide-cmd-keygen")).toContainText("Set-Clipboard");
  await expect(guide.getByTestId("guide-cmd-push")).toContainText(";");
  await guide.getByTestId("ssh-guide-os-macos").click();
  await expect(guide.getByTestId("guide-cmd-keygen")).toContainText("pbcopy");
  await expect(guide.getByTestId("guide-cmd-push")).toContainText("&&");

  // Confirm flat 2.5D styling with zero CSS gradients inside the visual guide.
  const hasGradient = await guide.evaluate((root) => {
    for (const el of root.querySelectorAll<HTMLElement>("*")) {
      if (getComputedStyle(el).backgroundImage.includes("gradient(")) return true;
    }
    return false;
  });
  expect(hasGradient).toBe(false);
});

test("exposes project Git-over-SSH clone URL using browser host and registers client public keys", async ({ browser }) => {
  const sshPort = await freePort();
  const app = await startServer({
    TEXBANG_SSH_PORT: String(sshPort),
    TEXBANG_SSH_HOST: "127.0.0.1",
  });
  const ctx = await browser.newContext();
  try {
    const project = await seedProject(app, "git-ssh-paper");
    const parsed = new URL(app.base);
    await ctx.addCookies([
      {
        name: "nexttex_token",
        value: app.token,
        domain: parsed.hostname,
        path: "/",
        httpOnly: true,
        sameSite: "Lax",
      },
    ]);
    const page = await ctx.newPage();
    await page.goto(`${app.base}/`);
    await expect(page.getByTestId("project-views")).toBeVisible();

    // Open Share sheet on the seeded project row.
    const row = page.locator(`[data-project-id="${project.id}"]`);
    await expect(row).toBeVisible();
    await row.hover();
    await row.getByTestId("row-share").click();

    const share = page.getByTestId("lab-share-sheet");
    await expect(share).toBeVisible();
    const quick = share.getByTestId("git-ssh-quick-panel");
    await expect(quick).toBeVisible();
    const expectedUrl = `ssh://texbang@${parsed.hostname}:${sshPort}/${project.id}.git`;
    await expect(quick.locator("input")).toHaveValue(`git clone ${expectedUrl}`);

    // Open "管理本机公钥…" from the Share sheet and register a real Ed25519 public key.
    await quick.getByTestId("project-git-ssh-keys").click();
    const keysSheet = page.getByTestId("ssh-keys-sheet");
    await expect(keysSheet.getByTestId("ssh-git-push-panel")).toBeVisible();
    await expect(keysSheet).toContainText(`ssh://texbang@${parsed.hostname}:${sshPort}`);

    const pubKey = makeEd25519PublicKey();
    await keysSheet.getByTestId("client-ssh-key-name").fill("My Laptop");
    await keysSheet.getByTestId("client-ssh-key-pub").fill(pubKey);
    await keysSheet.getByTestId("client-ssh-key-add").click();
    await expect(keysSheet.getByTestId("client-ssh-key-list")).toContainText("My Laptop");
    await expect(keysSheet.getByTestId("client-ssh-key-list")).toContainText("SHA256:");

    // Open Visual guide from the keys sheet and verify the exact project URL is prefilled.
    await keysSheet.getByTestId("open-ssh-guide").click();
    const guide = page.getByTestId("ssh-guide-sheet");
    await expect(guide.getByTestId("guide-cmd-clone")).toContainText(expectedUrl);
  } finally {
    await ctx.close();
    await app.stop();
  }
});
