// Jobs list: every control action as a job, with its progress (filters as on the page).
import {
  countsText,
  jobKindLabel,
  jobStatusView,
  KIND_FILTERS,
  listJobs,
  type Job,
} from '@/lib/jobs'
import { defineSpec, section, status, text, time } from '../fields'
import { cutNote, fetchAllPages } from '../model'

interface JobsData {
  items: Job[]
  total: number
}

export const spec = defineSpec<JobsData>({
  page: 'jobs',
  title: 'Jobs',
  filters: [
    {
      key: 'kind',
      label: 'Kind',
      type: 'select',
      allLabel: 'All kinds',
      options: KIND_FILTERS.filter((k) => k.value !== '').map((k) => ({ value: k.value, label: k.label })),
    },
    {
      key: 'status',
      label: 'Status',
      type: 'select',
      allLabel: 'Any status',
      options: [
        { value: 'open', label: 'Still running or waiting' },
        { value: 'done', label: 'Finished' },
        { value: 'cancelled', label: 'Cancelled' },
      ],
    },
    { key: 'mine', label: 'Started by', type: 'select', allLabel: 'Anyone', options: [{ value: 'me', label: 'Only jobs I started' }] },
    { key: 'device_id', label: 'Device number', type: 'text', placeholder: 'Only jobs that include this device id' },
  ],
  load: ({ filters, signal, progress }) => {
    const device = Number(filters.device_id)
    return fetchAllPages(
      (offset, limit) =>
        listJobs({
          kind: filters.kind || undefined,
          status: (filters.status || undefined) as 'open' | 'done' | 'cancelled' | undefined,
          created_by: filters.mine === 'me' ? 'me' : undefined,
          device_id: Number.isInteger(device) && device > 0 ? device : undefined,
          limit,
          offset,
        }),
      { signal, pageSize: 200, onProgress: (n, total) => progress(`Loading jobs: ${n} of ${total}`) },
    )
  },
  sections: [
    section<JobsData, Job>({
      key: 'jobs',
      title: 'Control jobs',
      rows: (d) => d.items,
      note: (d) => cutNote(d.items.length, d.total, 'jobs', 'newest', 'Pick one kind or status to export the rest.'),
      total: (d) => d.total,
      fields: [
        text('id', 'Job number', (j) => `#${j.id}`, { width: 'narrow' }),
        text('title', 'Job', (j) => j.title, { width: 'wide' }),
        text('kind', 'Kind', (j) => jobKindLabel(j.kind)),
        text('devices', 'Devices', (j) => j.devices_label || null, { width: 'wide' }),
        text('progress', 'Progress', (j) => countsText(j.counts), { width: 'wide' }),
        status('status', 'Status', (j) => jobStatusView(j)),
        text('by', 'Started by', (j) => j.created_by || null),
        time('created', 'Created', (j) => j.created_at),
        time('finished', 'Finished', (j) => j.finished_at, { optional: true }),
      ],
      empty: 'No jobs match these filters.',
    }),
  ],
})
