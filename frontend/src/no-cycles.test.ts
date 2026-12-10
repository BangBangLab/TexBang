import fs from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";

const SRC_ROOT = path.resolve(__dirname);

function listSourceFiles(dir: string): string[] {
  const out: string[] = [];
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name);
    if (entry.isDirectory()) {
      out.push(...listSourceFiles(full));
    } else if (
      (entry.name.endsWith(".ts") || entry.name.endsWith(".tsx")) &&
      !entry.name.endsWith(".test.ts") &&
      !entry.name.endsWith(".test.tsx")
    ) {
      out.push(path.relative(SRC_ROOT, full).replace(/\\/g, "/"));
    }
  }
  return out.sort();
}

function resolveRelative(fromRel: string, spec: string, known: Set<string>): string | null {
  if (!spec.startsWith(".")) return null;
  const base = path.posix.normalize(path.posix.join(path.posix.dirname(fromRel), spec));
  const candidates = [base, `${base}.ts`, `${base}.tsx`, `${base}/index.ts`, `${base}/index.tsx`];
  for (const candidate of candidates) {
    if (known.has(candidate)) return candidate;
  }
  return null;
}

describe("frontend module architecture", () => {
  it("has zero circular imports across frontend/src", () => {
    const files = listSourceFiles(SRC_ROOT);
    const known = new Set(files);
    const adj = new Map<string, Set<string>>();
    const importRe =
      /(?:import|export)\s+(?:type\s+)?(?:[\s\S]*?\s+from\s+)?["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/g;

    for (const rel of files) {
      const content = fs.readFileSync(path.join(SRC_ROOT, rel), "utf8");
      const deps = new Set<string>();
      for (const match of content.matchAll(importRe)) {
        const spec = match[1] || match[2];
        const target = resolveRelative(rel, spec, known);
        if (target && target !== rel) deps.add(target);
      }
      adj.set(rel, deps);
    }

    const index = new Map<string, number>();
    const lowlink = new Map<string, number>();
    const onStack = new Set<string>();
    const stack: string[] = [];
    const cycles: string[][] = [];
    let nextIndex = 0;

    function strongConnect(v: string) {
      index.set(v, nextIndex);
      lowlink.set(v, nextIndex);
      nextIndex += 1;
      stack.push(v);
      onStack.add(v);

      for (const w of adj.get(v) ?? []) {
        if (!index.has(w)) {
          strongConnect(w);
          lowlink.set(v, Math.min(lowlink.get(v)!, lowlink.get(w)!));
        } else if (onStack.has(w)) {
          lowlink.set(v, Math.min(lowlink.get(v)!, index.get(w)!));
        }
      }

      if (lowlink.get(v) === index.get(v)) {
        const component: string[] = [];
        while (true) {
          const w = stack.pop()!;
          onStack.delete(w);
          component.push(w);
          if (w === v) break;
        }
        if (component.length > 1) {
          cycles.push(component.sort());
        }
      }
    }

    for (const file of files) {
      if (!index.has(file)) strongConnect(file);
    }

    expect(cycles).toEqual([]);
  });
});
