# grant-local-admin.ps1 - [LOCAL ONLY] Give an existing account the Platform Admin role.
#   cd "D:\syeda Gulzar Bano\azinco"
#   powershell -ExecutionPolicy Bypass -File .\setup\grant-local-admin.ps1 -Email you@example.com
# The account must be registered at http://localhost:3000/register and its e-mail confirmed
# (http://localhost:8025). The grant is written to the audit log. Safe to run again.
# No password is asked for or shown. This is not the way roles are granted in production.

param([Parameter(Mandatory = $true)][string]$Email)

Set-Location (Split-Path -Parent $PSScriptRoot)
$Email = $Email.Trim()
if ($Email -notmatch '^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+$') { Write-Host "NOT DONE: that is not an e-mail address."; exit 1 }
# The value may be followed by a comment: AZINCO_ENV=local   # local | ci | dev
$envLine = Select-String -Path ".env" -Pattern '^\s*AZINCO_ENV\s*=\s*["'']?([A-Za-z]*)' | Select-Object -Last 1
$envName = "local"
if ($envLine -and $envLine.Matches[0].Groups[1].Value) { $envName = $envLine.Matches[0].Groups[1].Value }
if ($envName -ne "local") {
    Write-Host "NOT DONE: AZINCO_ENV in .env is '$envName', not local."; exit 1
}

$sql = @'
BEGIN;
SELECT set_config('azinco.grant_email', :'email', true);
DO $do$
DECLARE
    v_id uuid;
    v_status text;
    v_new integer;
BEGIN
    SELECT id, status::text INTO v_id, v_status FROM app.users
     WHERE lower(email::text) = lower(current_setting('azinco.grant_email'));
    IF v_id IS NULL THEN
        RAISE EXCEPTION 'no account with this e-mail: register it first at /register';
    END IF;
    IF v_status <> 'active' THEN
        RAISE EXCEPTION 'confirm the e-mail first: open the link at http://localhost:8025';
    END IF;
    INSERT INTO app.platform_roles (user_id, role) VALUES (v_id, 'platform_admin')
        ON CONFLICT DO NOTHING;
    GET DIAGNOSTICS v_new = ROW_COUNT;
    IF v_new = 1 THEN
        PERFORM audit.append_event(NULL, 'system', NULL, 'platform_role.granted', 'user',
            v_id::text, NULL, '{"role": "platform_admin", "via": "setup/grant-local-admin.ps1"}');
    END IF;
END $do$;
COMMIT;
\echo GRANTED
'@

$inner = 'PGPASSWORD=$POSTGRES_PASSWORD exec psql -X -q -v ON_ERROR_STOP=1 -v email=$0 -U $POSTGRES_USER -d $POSTGRES_DB'
$out = $sql | & docker compose --env-file .env -f infra/docker/compose.yml exec -T postgres sh -c $inner $Email
if ($LASTEXITCODE -eq 0 -and ($out -join "`n") -match "GRANTED") {
    Write-Host "RESULT: $Email is now a Platform Admin. Sign in at http://localhost:3000/login"
}
else { Write-Host "RESULT: not done - see the message above"; exit 1 }
