import { describe, expect, it } from "vitest";
import { isProxyAllowed } from "@/lib/api/proxy-allowlist";

describe("API proxy allow-list", () => {
  it.each([
    "auth/login",
    "auth/logout",
    "auth/register",
    "auth/verify-email",
    "auth/mfa/setup",
    "auth/mfa/confirm",
    "me",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b",
    "onboarding/status",
    "onboarding/start",
    "onboarding/profile",
    "onboarding/engagement-letter",
    "onboarding/sign-agreement",
    "me/reviewer-licences",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/periods",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/queries",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/approve",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/reject",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/ask-client",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/escalate",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/edit",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/queries/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/resolve",
  ])("allows %s", (path) => expect(isProxyAllowed(path)).toBe(true));

  it.each([
    "",
    "health",
    "ready",
    "docs",
    "openapi.json",
    "auth/login/../../internal",
    "tenants/not-a-uuid",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/members",
    "me?x=1",
    "admin/kill-switch",
    "platform/reviewer-licences",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/not-a-uuid",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/post",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/journals/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d/approve/../../x",
    "tenants/0F1E2D3C-4B5A-6978-8A9B-0C1D2E3F4A5B/review/journals",
    "tenants/0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b/review/queries/1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d",
  ])("blocks %s", (path) => expect(isProxyAllowed(path)).toBe(false));
});
