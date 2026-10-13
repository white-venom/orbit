// Control -> Messages: the sent messages (each one is a job with a result per PC).
import { countsText, jobStatusView, listJobs, type Job } from '@/lib/jobs'
import { jobText } from '@/lib/messages'
import { cutNote, fetchAllPages } from '../model'
import { defineSpec, section, status, text, time } from '../fields'

interface MessagesData {
  items: Job[]
  total: number
}

export const spec = defineSpec<MessagesData>({
  page: 'messages',
  title: 'Messages to PCs',
  load: ({ signal, progress }) =>
    fetchAllPages((offset, limit) => listJobs({ kind: 'message', limit, offset }), {
      pageSize: 200,
      signal,
      onProgress: (n, total) => progress(`Loading messages: ${n} of ${total}`),
    }),
  sections: [
    section<MessagesData, Job>({
      key: 'messages',
      title: 'Sent messages',
      description: 'Newest first. The page shows the last 20; this export has more.',
      rows: (d) => d.items,
      note: (d) => cutNote(d.items.length, d.total, 'messages', 'newest', 'Older messages are on the Jobs page.'),
      total: (d) => d.total,
      fields: [
        time('sent', 'Sent', (j) => j.created_at),
        text('text', 'Message', (j) => jobText(j) || null, { width: 'wide', multiline: true }),
        text('to', 'To', (j) => j.devices_label || null, { width: 'wide' }),
        text('by', 'By', (j) => j.created_by || null),
        status('result', 'Result', (j) => jobStatusView(j)),
        text('counts', 'PCs', (j) => countsText(j.counts), { optional: true }),
        text('minutes', 'Shown for (minutes)', (j) => (typeof j.params.minutes === 'number' ? j.params.minutes : null), { optional: true, align: 'right', width: 'narrow' }),
      ],
      empty: 'No messages sent yet.',
    }),
  ],
})
