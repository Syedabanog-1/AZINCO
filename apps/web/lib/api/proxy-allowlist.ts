// Paths the browser may reach on the API through the same-origin proxy (/api/v1/...).
// Each pattern is anchored and names exact segments; identifiers must be lowercase UUIDs.
const UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}";

export const PROXY_ALLOWED: readonly RegExp[] = [
  /^auth\/(register|verify-email|login|logout|mfa\/setup|mfa\/confirm)$/,
  /^me$/,
  /^me\/reviewer-licences$/,
  new RegExp(`^tenants\\/${UUID}$`),
  /^onboarding\/(status|start|profile|engagement-letter|sign-agreement)$/,
  // Reviewer of Record workspace (ADR-0018). Access is enforced by the API (RBAC, MFA, RLS).
  new RegExp(`^tenants\\/${UUID}\\/review\\/(journals|periods|queries)$`),
  new RegExp(`^tenants\\/${UUID}\\/review\\/journals\\/${UUID}$`),
  new RegExp(
    `^tenants\\/${UUID}\\/review\\/journals\\/${UUID}\\/(approve|reject|ask-client|escalate|edit)$`,
  ),
  new RegExp(`^tenants\\/${UUID}\\/review\\/queries\\/${UUID}\\/resolve$`),
];

export function isProxyAllowed(path: string): boolean {
  return PROXY_ALLOWED.some((re) => re.test(path));
}
