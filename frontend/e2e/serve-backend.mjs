// Starts a throw-away Orbit backend for the e2e tests.
// Fresh SQLite file in the OS temp folder, demo data, fixed dev admin login.
// Used by playwright.config.ts (webServer); it never touches the normal dev database.
import { spawn, spawnSync } from 'node:child_process'
import { mkdirSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { dirname, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const backend = resolve(here, '../../backend')
const port = process.env.ORBIT_E2E_API_PORT ?? '8050'
const dir = join(tmpdir(), 'orbit-e2e')
mkdirSync(dir, { recursive: true })
// One file per API port, so two e2e runs on different ports never share a database.
const db = join(dir, port === '8050' ? 'orbit-e2e.db' : `orbit-e2e-${port}.db`)
for (const f of [db, `${db}-journal`, `${db}-wal`, `${db}-shm`]) rmSync(f, { force: true })
const installerDir = join(dir, `agent-installer-${port}`)
rmSync(installerDir, { recursive: true, force: true })
// Agent releases (agent-releases.spec.ts): the host-published package folder holds a throw-away test key that the
// backend trusts, the release bundles signed with it wait in releaseFiles, uploads land in releasesDir.
const packagesDir = join(dir, `agent-packages-${port}`)
const releasesDir = join(dir, `agent-releases-${port}`)
const releaseFiles = join(dir, `release-files-${port}`)
for (const d of [packagesDir, releasesDir, releaseFiles]) rmSync(d, { recursive: true, force: true })

const python =
  process.platform === 'win32' ? join(backend, '.venv', 'Scripts', 'python.exe') : join(backend, '.venv', 'bin', 'python')

const fixtures = spawnSync(python, ['tests/release_fixtures.py', '--packages', packagesDir, '--out', releaseFiles], {
  cwd: backend,
  stdio: 'inherit',
})
if (fixtures.status !== 0) process.exit(fixtures.status ?? 1)

const child = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', port], {
  cwd: backend,
  stdio: 'inherit',
  env: {
    ...process.env,
    ORBIT_ENV: 'dev',
    ORBIT_DATABASE_URL: `sqlite:///${db.replace(/\\/g, '/')}`,
    ORBIT_DATA_SOURCE: 'demo',
    ORBIT_AUTO_MIGRATE: 'true',
    ORBIT_AUTO_SEED: 'true',
    ORBIT_COOKIE_SECURE: 'false',
    ORBIT_DISCOVERY_ENABLED: 'false',
    ORBIT_BOOTSTRAP_ADMIN_USER: 'admin',
    ORBIT_BOOTSTRAP_ADMIN_PASSWORD: 'orbit-admin-123',
    // Installer zips for "Install agent" (empty unless a spec puts one there: install-agent.spec.ts).
    ORBIT_AGENT_INSTALLER_DIR: installerDir,
    ORBIT_AGENT_PACKAGES_DIR: packagesDir,
    ORBIT_AGENT_RELEASES_DIR: releasesDir,
    // Phase 2: the demo MeshCentral's online list and the job runner answer quickly in tests.
    ORBIT_MESH_SYNC_SECONDS: '5',
    ORBIT_JOBS_SECONDS: '1',
    // The outside door's CA (request 71): a throw-away one per run, never in the backend folder.
    ORBIT_DOOR_CA_DIR: join(dir, `door-ca-${port}`),
    ORBIT_DOOR_PUB_DIR: join(dir, `door-pub-${port}`),
  },
})

const stop = () => {
  if (!child.killed) child.kill()
}
process.on('SIGINT', stop)
process.on('SIGTERM', stop)
process.on('exit', stop)
child.on('exit', (code) => process.exit(code ?? 0))
