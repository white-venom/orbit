import { lazy, Suspense, type ReactNode } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Lock } from 'lucide-react'
import { AuthProvider, useAuth } from '@/lib/auth'
import { ApiError } from '@/lib/api'
import type { Permission } from '@/lib/types'
import { JOB_PERMS, RESTRICTION_PERMS } from '@/lib/control'
import { TooltipProvider } from '@/components/ui/tooltip'
import { ToastProvider } from '@/components/ui/toast'
import { UpdatingOverlay } from '@/components/updating-overlay'
import { EmptyState, Skeleton } from '@/components/ui/feedback'
import { AppShell } from '@/components/layout/app-shell'
import { LoginPage } from '@/pages/login'
import { SetPasswordPage } from '@/pages/set-password'
import { OverviewPage } from '@/pages/overview'

const DevicesPage = lazy(() => import('@/pages/devices').then((m) => ({ default: m.DevicesPage })))
const DeviceDetailPage = lazy(() => import('@/pages/device-detail').then((m) => ({ default: m.DeviceDetailPage })))
// Remote → Files: Orbit's file explorer for one PC.
const DeviceFilesPage = lazy(() => import('@/pages/device-files').then((m) => ({ default: m.DeviceFilesPage })))
const PendingPage = lazy(() => import('@/pages/pending').then((m) => ({ default: m.PendingPage })))
const DuplicatesPage = lazy(() => import('@/pages/duplicates').then((m) => ({ default: m.DuplicatesPage })))
const DeviceMapPage = lazy(() => import('@/pages/device-map').then((m) => ({ default: m.DeviceMapPage })))
const RdpPage = lazy(() => import('@/pages/rdp').then((m) => ({ default: m.RdpPage })))
const LoginsPage = lazy(() => import('@/pages/logins').then((m) => ({ default: m.LoginsPage })))
const AlertsPage = lazy(() => import('@/pages/alerts').then((m) => ({ default: m.AlertsPage })))
// PC placement: PCs in the wrong room or used in the wrong role.
const PlacementPage = lazy(() => import('@/pages/placement').then((m) => ({ default: m.PlacementPage })))
const SecurityPage = lazy(() => import('@/pages/security').then((m) => ({ default: m.SecurityPage })))
const LinesPage = lazy(() => import('@/pages/lines').then((m) => ({ default: m.LinesPage })))
const FirewallsPage = lazy(() => import('@/pages/firewalls').then((m) => ({ default: m.FirewallsPage })))
const NetworksPage = lazy(() => import('@/pages/networks').then((m) => ({ default: m.NetworksPage })))
const NetworkDevicesPage = lazy(() => import('@/pages/network-devices').then((m) => ({ default: m.NetworkDevicesPage })))
const InternetUsagePage = lazy(() => import('@/pages/internet-usage').then((m) => ({ default: m.InternetUsagePage })))
const LocationsPage = lazy(() => import('@/pages/locations').then((m) => ({ default: m.LocationsPage })))
const StaffPage = lazy(() => import('@/pages/staff').then((m) => ({ default: m.StaffPage })))
const AuditPage = lazy(() => import('@/pages/audit').then((m) => ({ default: m.AuditPage })))
// Request 149: Orbit's own errors, grouped (super admins).
const DashboardPcsPage = lazy(() => import('@/pages/dashboard-pcs').then((m) => ({ default: m.DashboardPcsPage })))
const AntivirusGuidesPage = lazy(() => import('@/pages/antivirus-guides').then((m) => ({ default: m.AntivirusGuidesPage })))
const ServerErrorsPage = lazy(() => import('@/pages/server-errors').then((m) => ({ default: m.ServerErrorsPage })))
const CategoriesPage = lazy(() => import('@/pages/categories').then((m) => ({ default: m.CategoriesPage })))
const AgentUpdatesPage = lazy(() => import('@/pages/agent-updates').then((m) => ({ default: m.AgentUpdatesPage })))
const PcHelperInstallPage = lazy(() => import('@/pages/pc-helper-install').then((m) => ({ default: m.PcHelperInstallPage })))
const SettingsPage = lazy(() => import('@/pages/settings').then((m) => ({ default: m.SettingsPage })))
const JobsPage = lazy(() => import('@/pages/jobs').then((m) => ({ default: m.JobsPage })))
const JobDetailPage = lazy(() => import('@/pages/jobs').then((m) => ({ default: m.JobDetailPage })))
const ScriptsPage = lazy(() => import('@/pages/scripts').then((m) => ({ default: m.ScriptsPage })))
const SoftwarePage = lazy(() => import('@/pages/software').then((m) => ({ default: m.SoftwarePage })))
const PowerSchedulesPage = lazy(() => import('@/pages/power-schedules').then((m) => ({ default: m.PowerSchedulesPage })))
const MessagesPage = lazy(() => import('@/pages/messages').then((m) => ({ default: m.MessagesPage })))
const WindowsUpdatesPage = lazy(() => import('@/pages/windows-updates').then((m) => ({ default: m.WindowsUpdatesPage })))
const RestrictionsPage = lazy(() => import('@/pages/restrictions').then((m) => ({ default: m.RestrictionsPage })))
const ClipboardPage = lazy(() => import('@/pages/clipboard').then((m) => ({ default: m.ClipboardPage })))
const AppUsagePage = lazy(() => import('@/pages/app-usage').then((m) => ({ default: m.AppUsagePage })))
const WorkHoursPage = lazy(() => import('@/pages/work-hours').then((m) => ({ default: m.WorkHoursPage })))
const CompliancePage = lazy(() => import('@/pages/compliance').then((m) => ({ default: m.CompliancePage })))
const InstallCodesPage = lazy(() => import('@/pages/install-codes').then((m) => ({ default: m.InstallCodesPage })))
// Public: the "Install Orbit on this PC" page (no sign-in; a PC being set up opens it).
const GetAgentPage = lazy(() => import('@/pages/get').then((m) => ({ default: m.GetAgentPage })))

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      retry: (count, err) => !(err instanceof ApiError && err.status < 500) && count < 2,
      refetchOnWindowFocus: true,
    },
  },
})

function Gate({
  perm,
  anyPerm,
  superOnly,
  children,
}: {
  perm?: Permission
  anyPerm?: Permission[]
  superOnly?: boolean
  children: ReactNode
}) {
  const { can, isSuperAdmin } = useAuth()
  const ok = superOnly ? isSuperAdmin : anyPerm ? anyPerm.some((p) => can(p)) : !perm || can(perm)
  if (!ok)
    return (
      <EmptyState icon={<Lock />} title="You don't have access to this page">
        Ask a super admin if you need access.
      </EmptyState>
    )
  return <>{children}</>
}

function PageFallback() {
  return (
    <div className="flex flex-col gap-3">
      <Skeleton className="h-7 w-48" />
      <Skeleton className="h-4 w-80" />
      <Skeleton className="mt-4 h-64 w-full" />
    </div>
  )
}

function Routed() {
  const { user, loading } = useAuth()
  // The public install page works without signing in (the PC being set up has no Orbit account).
  if (window.location.pathname === '/get' || window.location.pathname === '/get/')
    return (
      <Suspense fallback={<PageFallback />}>
        <GetAgentPage />
      </Suspense>
    )
  if (loading)
    return (
      <div className="flex h-full items-center justify-center">
        <Skeleton className="h-6 w-32" />
      </div>
    )
  if (!user) return <LoginPage />
  if (user.must_change_password) return <SetPasswordPage />
  return (
    <Routes>
      <Route element={<AppShell />}>
        <Route index element={<OverviewPage />} />
        <Route
          path="devices"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <DevicesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="devices/:id"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <DeviceDetailPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="placement"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="placement.view">
                <PlacementPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="devices/:id/files"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="remote.control">
                <DeviceFilesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="devices-duplicates"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <DuplicatesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="map"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <DeviceMapPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="pending"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.manage">
                <PendingPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="rdp"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="rdp.view">
                <RdpPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="logins"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <LoginsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="security"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <SecurityPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="alerts"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="alerts.view">
                <AlertsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="lines"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="lines.view">
                <LinesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="firewalls"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="firewalls.view">
                <FirewallsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="networks"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="networks.view">
                <NetworksPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="network-devices"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="networks.view">
                <NetworkDevicesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="usage"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <InternetUsagePage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/locations"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.manage">
                <LocationsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/staff"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <StaffPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/categories"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <CategoriesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/pc-helper"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <PcHelperInstallPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/agent-updates"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <AgentUpdatesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/dashboard-pcs"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <DashboardPcsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/antivirus-guides"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.view">
                <AntivirusGuidesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/server-errors"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate superOnly>
                <ServerErrorsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/audit"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="audit.view">
                <AuditPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="settings"
          element={
            <Suspense fallback={<PageFallback />}>
              <SettingsPage />
            </Suspense>
          }
        />
        <Route
          path="control/jobs"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate anyPerm={JOB_PERMS}>
                <JobsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/jobs/:id"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate anyPerm={JOB_PERMS}>
                <JobDetailPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/scripts"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="scripts.run">
                <ScriptsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/software"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="software.install">
                <SoftwarePage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/power"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="power.schedule">
                <PowerSchedulesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/messages"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="messages.send">
                <MessagesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/windows-updates"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="updates.install">
                <WindowsUpdatesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="control/restrictions"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate anyPerm={RESTRICTION_PERMS}>
                <RestrictionsPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="reports/app-usage"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="reports.app_usage">
                <AppUsagePage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="reports/copy-paste"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="reports.clipboard">
                <ClipboardPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="reports/work-hours"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="reports.work_hours">
                <WorkHoursPage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="reports/compliance"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="reports.compliance">
                <CompliancePage />
              </Gate>
            </Suspense>
          }
        />
        <Route
          path="admin/install-codes"
          element={
            <Suspense fallback={<PageFallback />}>
              <Gate perm="devices.install">
                <InstallCodesPage />
              </Gate>
            </Suspense>
          }
        />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  )
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <TooltipProvider delayDuration={300}>
        <ToastProvider>
          <BrowserRouter>
            <AuthProvider>
              <Routed />
            </AuthProvider>
          </BrowserRouter>
          <UpdatingOverlay />
        </ToastProvider>
      </TooltipProvider>
    </QueryClientProvider>
  )
}
