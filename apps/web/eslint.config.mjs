// ESLint flat config for apps/web (Phase 0 security checklist: "SAST — web").
// Base: Next.js core-web-vitals + TypeScript rules. Security: eslint-plugin-security
// (risky Node/JS patterns) and eslint-plugin-no-unsanitized (DOM XSS sinks).
import { defineConfig, globalIgnores } from "eslint/config";
import nextVitals from "eslint-config-next/core-web-vitals";
import nextTs from "eslint-config-next/typescript";
import noUnsanitized from "eslint-plugin-no-unsanitized";
import security from "eslint-plugin-security";

export default defineConfig([
  ...nextVitals,
  ...nextTs,
  security.configs.recommended,
  noUnsanitized.configs.recommended,
  {
    rules: {
      // XSS: React escapes by default; raw HTML injection must never be used.
      "react/no-danger": "error",
      "no-eval": "error",
      "no-implied-eval": "error",
      "no-new-func": "error",
      // Too noisy for typed record lookups (keys come from typed constants, not user input).
      "security/detect-object-injection": "off",
    },
  },
  {
    // Tests and tooling may use fixtures and fake values.
    files: ["tests/**", "e2e/**", "*.config.*"],
    rules: { "security/detect-non-literal-fs-filename": "off" },
  },
  globalIgnores([".next/**", "out/**", "build/**", "next-env.d.ts", "playwright-report/**", "test-results/**"]),
]);
