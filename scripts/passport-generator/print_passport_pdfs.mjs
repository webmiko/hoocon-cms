#!/usr/bin/env node
/**
 * Print per-SKU passport HTML files to GOST PDF files with headless Chromium.
 *
 * Usage:
 *   node scripts/passport-generator/print_passport_pdfs.mjs --out-dir DIR SKU [SKU...]
 *   node scripts/passport-generator/print_passport_pdfs.mjs --write-live SKU [SKU...]
 *
 * Environment:
 *   HOOCON_MANUALS_RU_DIR       local _manuals-ru tree (default: repo/_manuals-ru)
 *   HOOCON_INSTRUCTION_PDF_DIR  local instruction PDF root (default: repo/_инструкции-pdf)
 *   PLAYWRIGHT_CHROMIUM_EXECUTABLE  optional explicit Chromium/headless-shell binary
 */
import {
  existsSync,
  mkdirSync,
  readdirSync,
  realpathSync,
  renameSync,
  unlinkSync,
} from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "..", "..");

function usage() {
  console.log(
    "Usage: node scripts/passport-generator/print_passport_pdfs.mjs (--out-dir DIR | --write-live) [--html-root DIR] SKU [SKU...]",
  );
}

function parseArgs(argv) {
  const skus = [];
  let outDir = "";
  let htmlRoot = "";
  let writeLive = false;
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      usage();
      process.exit(0);
    }
    if (arg === "--write-live") {
      writeLive = true;
      continue;
    }
    if (arg === "--out-dir") {
      const next = argv[i + 1];
      if (!next || next.startsWith("-")) {
        throw new Error("--out-dir requires a directory path");
      }
      outDir = next;
      i += 1;
      continue;
    }
    if (arg === "--html-root") {
      const next = argv[i + 1];
      if (!next || next.startsWith("-")) {
        throw new Error("--html-root requires a directory path");
      }
      htmlRoot = next;
      i += 1;
      continue;
    }
    if (arg.startsWith("-")) {
      throw new Error(`unknown option: ${arg}`);
    }
    const sku = arg.toUpperCase();
    if (!/^[A-Z0-9-]+$/.test(sku)) {
      throw new Error(`unsafe SKU code: ${arg}`);
    }
    skus.push(sku);
  }
  if (skus.length === 0) {
    throw new Error("at least one SKU is required");
  }
  if (!outDir && !writeLive) {
    throw new Error(
      "refusing to overwrite live PDFs: pass --out-dir DIR or explicit --write-live",
    );
  }
  return { skus, outDir, htmlRoot, writeLive };
}

function realishPath(target) {
  const abs = path.resolve(target);
  if (existsSync(abs)) {
    return realpathSync.native(abs);
  }
  const parent = path.dirname(abs);
  if (parent === abs) {
    return abs;
  }
  return path.join(realishPath(parent), path.basename(abs));
}

function isInsideDir(target, root) {
  let realRoot = realishPath(root);
  let realTarget = realishPath(target);
  if (process.platform === "darwin" || process.platform === "win32") {
    realRoot = realRoot.toLowerCase();
    realTarget = realTarget.toLowerCase();
  }
  const rel = path.relative(realRoot, realTarget);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

function seriesForSku(sku) {
  if (sku.startsWith("H81")) return "H81";
  if (sku.startsWith("DA")) return "DA";
  if (sku.startsWith("SA")) return "SA";
  if (sku.startsWith("HV")) return "HV";
  throw new Error(`cannot infer passport series for SKU: ${sku}`);
}

function playwrightCacheRoot() {
  if (process.platform === "darwin") {
    return path.join(os.homedir(), "Library", "Caches", "ms-playwright");
  }
  if (process.platform === "win32") {
    return path.join(os.homedir(), "AppData", "Local", "ms-playwright");
  }
  return path.join(os.homedir(), ".cache", "ms-playwright");
}

function headlessShellRelativePaths() {
  if (process.platform === "darwin") {
    return [
      path.join("chrome-headless-shell-mac-arm64", "chrome-headless-shell"),
      path.join("chrome-headless-shell-mac-x64", "chrome-headless-shell"),
    ];
  }
  if (process.platform === "win32") {
    return [path.join("chrome-headless-shell-win64", "chrome-headless-shell.exe")];
  }
  return [
    path.join("chrome-headless-shell-linux", "chrome-headless-shell"),
    path.join("chrome-headless-shell-linux-arm64", "chrome-headless-shell"),
  ];
}

function installedHeadlessShell() {
  const cacheRoot = playwrightCacheRoot();
  let entries = [];
  try {
    entries = readdirSync(cacheRoot, { withFileTypes: true });
  } catch {
    return "";
  }
  const revisions = entries
    .map((entry) => /^chromium_headless_shell-(\d+)$/.exec(entry.name))
    .filter((match) => match !== null)
    .map((match) => Number(match[1]))
    .sort((a, b) => b - a);
  for (const revision of revisions) {
    for (const relativePath of headlessShellRelativePaths()) {
      const candidate = path.join(
        cacheRoot,
        `chromium_headless_shell-${revision}`,
        relativePath,
      );
      if (existsSync(candidate)) return candidate;
    }
  }
  return "";
}

async function launchChromium() {
  const { chromium } = require("playwright");
  const executablePath = process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE;
  if (executablePath) {
    return chromium.launch({ executablePath });
  }
  try {
    return await chromium.launch();
  } catch (error) {
    const fallbackPath = installedHeadlessShell();
    if (!fallbackPath) throw error;
    console.warn(`Playwright browser revision missing; using ${fallbackPath}`);
    return chromium.launch({ executablePath: fallbackPath });
  }
}

async function main() {
  const args = parseArgs(process.argv.slice(2));
  const manualsRoot = process.env.HOOCON_MANUALS_RU_DIR
    ? path.resolve(process.env.HOOCON_MANUALS_RU_DIR)
    : path.join(repoRoot, "_manuals-ru");
  const defaultInstructionRoot = path.join(repoRoot, "_инструкции-pdf");
  const instructionRoot = process.env.HOOCON_INSTRUCTION_PDF_DIR
    ? path.resolve(process.env.HOOCON_INSTRUCTION_PDF_DIR)
    : defaultInstructionRoot;
  const htmlRoot = args.htmlRoot
    ? path.resolve(args.htmlRoot)
    : path.join(manualsRoot, "passports");
  const outDir = args.outDir
    ? path.resolve(args.outDir)
    : path.join(instructionRoot, "паспорт изделия");
  const protectedRoots = [instructionRoot, defaultInstructionRoot];
  if (!args.writeLive && protectedRoots.some((root) => isInsideDir(outDir, root))) {
    throw new Error(
      `refusing to write inside live instruction PDF dir (${outDir}) without --write-live`,
    );
  }

  mkdirSync(outDir, { recursive: true });
  const browser = await launchChromium();
  const errors = [];
  let done = 0;

  try {
    const page = await browser.newPage();
    for (const sku of args.skus) {
      const series = seriesForSku(sku);
      const htmlPath = path.join(htmlRoot, series, `${sku.toLowerCase()}.html`);
      const pdfPath = path.join(outDir, `${sku} — паспорт (RU).pdf`);
      const tmpPath = path.join(outDir, `.${sku}.${process.pid}.tmp.pdf`);
      try {
        if (!existsSync(htmlPath)) {
          throw new Error(`passport HTML not found: ${htmlPath}`);
        }
        await page.goto(pathToFileURL(htmlPath).href, { waitUntil: "networkidle" });
        await page.emulateMedia({ media: "print" });
        await page.pdf({
          path: tmpPath,
          format: "A4",
          printBackground: true,
          margin: { top: "0", right: "0", bottom: "0", left: "0" },
        });
        renameSync(tmpPath, pdfPath);
        done += 1;
      } catch (error) {
        try {
          if (existsSync(tmpPath)) unlinkSync(tmpPath);
        } catch {
          // ignore cleanup failure
        }
        errors.push(`${sku}: ${error.message}`);
      }
    }
  } finally {
    await browser.close();
  }
  console.log(`wrote ${done}/${args.skus.length} PDF → ${outDir}`);
  if (errors.length > 0) {
    console.error(errors.join("\n"));
    process.exitCode = 1;
  }
}

main().catch((error) => {
  console.error(error.message);
  process.exitCode = 1;
});
