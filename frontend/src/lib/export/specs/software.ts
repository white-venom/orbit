// Control -> Software: the software library (installers, versions, silent-install arguments).
import { shortSha } from '@/lib/scripts'
import { formatBytes, listPackages, type SoftwarePackage } from '@/lib/software'
import { custom, defineSpec, mono, section, text, time } from '../fields'

export const spec = defineSpec<{ items: SoftwarePackage[]; total: number }>({
  page: 'software',
  title: 'Software library',
  load: () => listPackages(),
  sections: [
    section<{ items: SoftwarePackage[]; total: number }, SoftwarePackage>({
      key: 'packages',
      title: 'Software library',
      rows: (d) => d.items,
      fields: [
        text('name', 'Software', (p) => p.name, { width: 'wide' }),
        mono('version', 'Version', (p) => p.version),
        text('kind', 'Type', (p) => p.kind.toUpperCase(), { width: 'narrow' }),
        text('size', 'Size', (p) => formatBytes(p.size_bytes), { align: 'right', width: 'narrow' }),
        custom(
          'state',
          'State',
          (p) =>
            !p.is_active
              ? { status: 'unknown', text: 'Off' }
              : !p.file_present
                ? { status: 'warn', text: 'File missing' }
                : { status: 'ok', text: 'On' },
          { width: 'narrow' },
        ),
        mono('args', 'Silent-install arguments', (p) => p.install_args, { width: 'wide' }),
        text('detect', 'Skip PCs that already have', (p) => p.detect_name || null, { optional: true }),
        text('notes', 'Notes', (p) => p.notes || null, { optional: true, width: 'wide', multiline: true }),
        text('file', 'File name', (p) => p.file_name, { optional: true, width: 'wide' }),
        mono('sha', 'SHA-256', (p) => shortSha(p.sha256), { optional: true }),
        time('uploaded', 'Uploaded', (p) => p.created_at),
        text('by', 'Uploaded by', (p) => p.created_by || null, { optional: true }),
      ],
      empty: 'No software yet.',
    }),
  ],
})
