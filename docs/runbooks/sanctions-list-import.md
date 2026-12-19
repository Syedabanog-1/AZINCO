# Runbook: import the sanctions lists

Step 1.3d, ADR-0023. Run when setting up a database and then at least every 2 days (the screening
pack's `max_import_age_days`).

## 1. Download the official files (Windows PowerShell, from the repository folder)

```powershell
$folder = "$PWD\.data\sanctions"
New-Item -ItemType Directory -Force -Path $folder | Out-Null
Invoke-WebRequest -Uri "https://scsanctions.un.org/resources/xml/en/consolidated.xml" -OutFile "$folder\consolidated.xml"
Invoke-WebRequest -Uri "https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.csv" -OutFile "$folder\UK-Sanctions-List.csv"
```

`.data/` is ignored by git; the files never go to the repository.

`docker compose run` takes `-v`, not `--mount`. Give the full path (`${PWD}`): a relative path is
read from `infra/docker`, the folder of the compose file.

## 2. Import them

```powershell
docker compose --env-file .env -f infra/docker/compose.yml run --rm -v "${PWD}\.data\sanctions:/data/sanctions:ro" migrate python -m azinco_api.sanctions.importer --source un_consolidated --file /data/sanctions/consolidated.xml --operator "Your Name"
docker compose --env-file .env -f infra/docker/compose.yml run --rm -v "${PWD}\.data\sanctions:/data/sanctions:ro" migrate python -m azinco_api.sanctions.importer --source uk_sanctions_list --file /data/sanctions/UK-Sanctions-List.csv --operator "Your Name"
```

Expected output, one line per file:

```
IMPORTED: un_consolidated generated <date>, <n> entries, <n> names, 0 without a name, sha256 <hash>
```

`ALREADY ACTIVE (nothing changed)` means that exact file is already in use. `REFUSED: ...` means
the file is not the expected list (for example an error page saved instead of the file); nothing
was changed. Download it again.

## 3. Rescreen

After a new import, every client's current screening shows `rescreen_needed = true`; a reviewer
runs the screening again from the client's KYC page (`POST /api/v1/tenants/{id}/sanctions/screenings`).
