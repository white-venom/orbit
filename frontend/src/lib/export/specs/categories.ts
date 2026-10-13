// Categories: the device categories in order, with market-hours protection and the devices in each.
import { categoryApi, colorLabel, type DeviceCategory } from '@/lib/categories'
import { defineSpec, num, section, status, text, yesNo } from '../fields'

interface CategoriesData {
  items: DeviceCategory[]
}

export const spec = defineSpec<CategoriesData>({
  page: 'categories',
  title: 'Device categories',
  load: async () => ({ items: (await categoryApi.list()).items }),
  sections: [
    section<CategoriesData, DeviceCategory>({
      key: 'categories',
      title: 'Categories',
      superOnly: true,
      rows: (d) => d.items,
      fields: [
        text('name', 'Category', (c) => c.name, { width: 'wide' }),
        text('color', 'Colour', (c) => colorLabel(c.color), { width: 'narrow', optional: true }),
        status('guard', 'Protected during market hours', (c) =>
          c.market_hours_guard ? { kind: 'ok', label: 'Protected' } : { kind: 'unknown', label: 'No' },
        ),
        yesNo('built_in', 'Built in', (c) => c.built_in, { optional: true }),
        num('devices', 'Devices', (c) => c.devices),
      ],
      empty: 'No categories yet.',
    }),
  ],
})
