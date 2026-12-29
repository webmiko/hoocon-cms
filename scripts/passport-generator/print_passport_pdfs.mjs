#!/usr/bin/env node
/**
 * Print per-SKU passport HTML files to GOST PDF files with headless Chromium.
 *
 * Usage:
 *   node scripts/passport-generator/print_passport_pdfs.mjs [--out-dir DIR] SKU [SKU...]
 *
 * Environment:
 *   HOOCON_MANUALS_RU_DIR       local _manuals-ru tree (default: repo/_manuals-ru)
 *   HOOCON_INSTRUCTION_PDF_DIR  local instruction PDF root (default: repo/_инструкции-pdf)
 *   PLAYWRIGHT_CHROMIUM_EXECUTABLE  optional explicit Chromium/headless-shell binary
 */
import { existsSync, mkdirSync, readdirSync } from "node:fs";
import { createRequire } from "node:module";
import os from "node:os";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);
const { chromium } = require("playwright");

const scriptDir = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(scriptDir, "..", "..");

function usage() {
  console.log(
    "Usage: node scripts/passport-generator/print_passport_pdfs.mjs [--out-dir DIR] SKU [SKU...]",
  );
}

function parseArgs(argv) {
  const skus = [];
  let outDir = "";
  let htmlRoot = "";
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === "--help" || arg === "-h") {
      usage();
      process.exit(0);
    }
    if (arg === "--out-dir") {
      outDir = argv[i + 1] || "";
      i += 1;
      continue;
    }
    if (arg === "--html-root") {
      htmlRoot = argv[i + 1] || "";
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
  return { skus, outDir, htmlRoot };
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
  const instructionRoot = process.env.HOOCON_INSTRUCTION_PDF_DIR
    ? path.resolve(process.env.HOOCON_INSTRUCTION_PDF_DIR)
    : path.join(repoRoot, "_инструкции-pdf");
  const htmlRoot = args.htmlRoot
    ? path.resolve(args.htmlRoot)
    : path.join(manualsRoot, "passports");
  const outDir = args.outDir
    ? path.resolve(args.outDir)
    : path.join(instructionRoot, "паспорт изделия");

  mkdirSync(outDir, { recursive: true });
  const browser = await launchChromium();
  const page = await browser.newPage();
  const errors = [];
  let done = 0;

  for (const sku of args.skus) {
    const series = seriesForSku(sku);
    const htmlPath = path.join(htmlRoot, series, `${sku.toLowerCase()}.html`);
    const pdfPath = path.join(outDir, `${sku} — паспорт (RU).pdf`);
    try {
      if (!existsSync(htmlPath)) {
        throw new Error(`passport HTML not found: ${htmlPath}`);
      }
      await page.goto(pathToFileURL(htmlPath).href, { waitUntil: "networkidle" });
      await page.emulateMedia({ media: "print" });
      await page.pdf({
        path: pdfPath,
        format: "A4",
        printBackground: true,
        margin: { top: "0", right: "0", bottom: "0", left: "0" },
      });
      done += 1;
    } catch (error) {
      errors.push(`${sku}: ${error.message}`);
    }
  }

  await browser.close();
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
