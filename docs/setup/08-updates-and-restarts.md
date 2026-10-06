# What users see while Orbit is updated

A deploy restarts the backend container for a few seconds to a minute. Nothing needs to be done by the admin or the users.

- **A page is opened or reloaded during the update.** Caddy first asks the backend's `/api/health`. If it does not answer (502/503/504), Caddy shows a small "Orbit is being updated" page (HTTP 503, `Retry-After: 30`). The page checks `/api/health` every 5 seconds and reloads by itself when the backend is back.
- **The dashboard is already open.** When the backend stops answering, the dashboard shows a full-screen "Orbit is being updated" card. It waits for a failure that lasts about 2 seconds (or 2 failures in a row), so one slow request never flashes it. Every 5 seconds it checks `/api/health`. When the same version answers, the card hides and all data is refreshed. If the version changed (a new release), the page reloads itself so it loads the new files.
- **API calls during the update** get `503` with `{"status":"updating","detail":"Orbit is being updated. Try again in a minute."}` and `Retry-After: 30`, not a raw proxy error. This also holds on the outside entrance (port 8444) for the paths it passes on; PC agents simply retry later.
- Only the dashboard site and the outside entrance changed. The `mesh.orbit` and `zabbix.orbit` sites are not touched.

Where it lives: `infra/caddy/Caddyfile` (snippets `orbit_updating`, `orbit_updating_json`, `orbit_updating_outside`), `frontend/src/lib/updating.ts` and `frontend/src/components/updating-overlay.tsx`.

Check it with a real Caddy and stand-ins (changes nothing on the VM): `infra\caddy\Test-MaintenancePage.ps1` (both `MESH_TLS_MODE` settings) and `infra\caddy\Test-OutsideEntrance.ps1`.
