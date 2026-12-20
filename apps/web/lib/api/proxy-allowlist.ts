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
  new RegExp(`^tenants\\/${UUID}\\/review\\/(journals|periods|queries|accounts)$`),
  new RegExp(`^tenants\\/${UUID}\\/review\\/journals\\/${UUID}$`),
  new RegExp(
    `^tenants\\/${UUID}\\/review\\/journals\\/${UUID}\\/(approve|reject|ask-client|escalate|edit)$`,
  ),
  new RegExp(`^tenants\\/${UUID}\\/review\\/queries\\/${UUID}\\/resolve$`),
  // The client's inbox of reviewer questions (TENANT_READ to read, TENANT_MANAGE to answer).
  new RegExp(`^tenants\\/${UUID}\\/questions$`),
  new RegExp(`^tenants\\/${UUID}\\/questions\\/${UUID}\\/answer$`),
  // Client documents (ADR-0019): upload permission to start/complete, read permission to list/link.
  new RegExp(`^tenants\\/${UUID}\\/documents$`),
  new RegExp(`^tenants\\/${UUID}\\/documents\\/${UUID}$`),
  new RegExp(`^tenants\\/${UUID}\\/documents\\/${UUID}\\/(complete|download-link)$`),
  // KYC parties and document checklist (ADR-0021): client manages, reviewer decides.
  new RegExp(`^tenants\\/${UUID}\\/kyc\\/(parties|checklist|pep)$`),
  new RegExp(`^tenants\\/${UUID}\\/kyc\\/parties\\/${UUID}$`),
  new RegExp(`^tenants\\/${UUID}\\/kyc\\/checklist\\/items\\/${UUID}\\/(document|decision)$`),
  new RegExp(`^tenants\\/${UUID}\\/kyc\\/pep\\/${UUID}\\/(declaration|determination)$`),
  // Risk, sanctions and acceptance (ADR-0022 to ADR-0024). Reviewer-only except the status.
  new RegExp(`^tenants\\/${UUID}\\/risk$`),
  new RegExp(`^tenants\\/${UUID}\\/risk\\/assessments$`),
  new RegExp(`^tenants\\/${UUID}\\/risk\\/assessments\\/${UUID}\\/confirm$`),
  new RegExp(`^tenants\\/${UUID}\\/sanctions$`),
  new RegExp(`^tenants\\/${UUID}\\/sanctions\\/screenings$`),
  new RegExp(`^tenants\\/${UUID}\\/sanctions\\/results\\/${UUID}\\/decision$`),
  new RegExp(`^tenants\\/${UUID}\\/acceptance$`),
  new RegExp(`^tenants\\/${UUID}\\/acceptance\\/(status|decisions)$`),
  // Licence officers (platform:reviewer_licences_manage, step-up MFA).
  /^platform\/reviewer-licences$/,
  new RegExp(`^platform\\/reviewer-licences\\/${UUID}\\/(verify|revoke)$`),
];

export function isProxyAllowed(path: string): boolean {
  return PROXY_ALLOWED.some((re) => re.test(path));
}
