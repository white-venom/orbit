// One job: its summary and the result on each device (pass the job id as params.id).
import { absoluteTime } from '@/lib/format'
import {
  countsText,
  getJob,
  isJobOpen,
  jobFacts,
  jobKindLabel,
  jobStatusView,
  targetStatus,
  type JobDetail,
  type JobTarget,
  type TargetStatus,
} from '@/lib/jobs'
import { custom, defineSpec, mono, num, section, status, text, time } from '../fields'

export const spec = defineSpec<JobDetail>({
  page: 'job',
  title: 'Job',
  titleFrom: (j) => j.title,
  subtitleFrom: (j) => `${jobKindLabel(j.kind)} · job #${j.id}`,
  fileNameFrom: (j) => `job-${j.id}`,
  filters: [
    {
      key: 'target_status',
      label: 'Devices with status',
      type: 'select',
      allLabel: 'All devices',
      options: (Object.keys(targetStatus) as TargetStatus[]).map((s) => ({ value: s, label: targetStatus[s].label })),
    },
  ],
  load: ({ params }) => getJob(Number(params.id)),
  sections: [
    section<JobDetail, JobDetail>({
      key: 'summary',
      title: 'Summary',
      kind: 'details',
      rows: (j) => [j],
      fields: [
        custom('status', 'Status', (j) => {
          const s = jobStatusView(j)
          return { status: s.kind, text: s.label }
        }),
        text('kind', 'Kind', (j) => jobKindLabel(j.kind)),
        text('progress', 'Progress', (j) => countsText(j.counts)),
        text('by', 'Started by', (j) => j.created_by || 'Orbit'),
        text('created', 'Created', (j) => absoluteTime(j.created_at)),
        text('finished', 'Finished', (j) => (j.finished_at ? absoluteTime(j.finished_at) : isJobOpen(j) ? 'Not yet' : null)),
        text('expires', 'PCs that are off wait until', (j) => (isJobOpen(j) && j.expires_at ? absoluteTime(j.expires_at) : null), { optional: true }),
        text('forced', 'Safety rules', (j) => (j.forced ? 'Overridden by a super admin' : null), { optional: true }),
        text('facts', 'Details', (j) => jobFacts(j).map(([k, v]) => `${k}: ${v}`).join('; ') || null, { optional: true, width: 'wide' }),
      ],
    }),
    section<JobDetail, JobTarget>({
      key: 'targets',
      title: 'Devices',
      description: 'The result on each device.',
      rows: (j, f) => j.targets.filter((t) => !f.target_status || t.status === f.target_status),
      fields: [
        text('hostname', 'Device', (t) => t.hostname, { width: 'wide' }),
        text('where', 'Branch › Room', (t) => (t.room_name ? `${t.branch_name} › ${t.room_name}` : (t.branch_name ?? 'No room')), { width: 'wide' }),
        status('status', 'Status', (t) => targetStatus[t.status]),
        text('reason', 'Reason', (t) => t.reason, { width: 'wide', multiline: true }),
        mono('exit', 'Exit code', (t) => t.exit_code, { align: 'right', width: 'narrow' }),
        num('attempts', 'Tries', (t) => t.attempts, { optional: true }),
        time('started', 'Started', (t) => t.started_at, { optional: true }),
        time('finished', 'Finished', (t) => t.finished_at, { optional: true }),
        text('output', 'Output', (t) => t.output, { optional: true, width: 'wide', multiline: true }),
      ],
      empty: 'No devices with this status.',
    }),
  ],
})
