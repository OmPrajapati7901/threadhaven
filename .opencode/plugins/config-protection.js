// Threadhaven: OpenCode version of the config-protection hook.
// Blocks edits to EXISTING lint/format config files so agents fix code instead of weakening checks.
// Creating a new config is allowed. Does not inspect multi-file patch payloads.
import fs from "node:fs"
import path from "node:path"

const PROTECTED = new Set([
  ".eslintrc",
  ".eslintrc.js",
  ".eslintrc.cjs",
  ".eslintrc.json",
  ".eslintrc.yml",
  ".eslintrc.yaml",
  "eslint.config.js",
  "eslint.config.mjs",
  "eslint.config.cjs",
  "eslint.config.ts",
  "eslint.config.mts",
  "eslint.config.cts",
  ".prettierrc",
  ".prettierrc.js",
  ".prettierrc.cjs",
  ".prettierrc.json",
  ".prettierrc.yml",
  ".prettierrc.yaml",
  "prettier.config.js",
  "prettier.config.cjs",
  "prettier.config.mjs",
  "biome.json",
  "biome.jsonc",
  ".biome.json",
  ".biome.jsonc",
  ".ruff.toml",
  "ruff.toml",
  ".shellcheckrc",
  ".stylelintrc",
  ".stylelintrc.json",
  ".stylelintrc.yml",
  ".stylelintrc.yaml",
  ".stylelintrc.js",
  ".stylelintrc.cjs",
  ".stylelintrc.mjs",
  "stylelint.config.js",
  "stylelint.config.cjs",
  "stylelint.config.mjs",
  "stylelint.config.ts",
  "stylelint.config.mts",
  "stylelint.config.cts",
  ".markdownlint.json",
  ".markdownlint.jsonc",
  ".markdownlint.yaml",
  ".markdownlint.yml",
  ".markdownlint.cjs",
  ".markdownlint.mjs",
  ".markdownlintrc",
  ".markdownlint-cli2.jsonc",
  ".markdownlint-cli2.yaml",
  ".markdownlint-cli2.cjs",
  ".markdownlint-cli2.mjs",
  ".eslintignore",
  ".prettierignore",
  ".stylelintignore",
  ".markdownlintignore"
])

const EDIT_TOOLS = new Set(["edit", "write", "multiedit"])

export const ConfigProtection = async () => ({
  "tool.execute.before": async (input, output) => {
    if (!EDIT_TOOLS.has(String(input?.tool ?? "").toLowerCase())) return
    const filePath = output?.args?.filePath ?? output?.args?.file_path
    if (typeof filePath !== "string" || !filePath) return
    const base = path.basename(filePath).toLowerCase()
    if (!PROTECTED.has(base)) return
    try {
      fs.lstatSync(path.resolve(filePath))
    } catch (err) {
      if (err && err.code === "ENOENT") return
    }
    throw new Error(
      `BLOCKED: modifying ${base} is not allowed. Fix the source code instead of weakening the config. ` +
      "If this change is legitimate, ask the user to make it."
    )
  },
})
