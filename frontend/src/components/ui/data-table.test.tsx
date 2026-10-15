import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { DataTable, type Column } from './data-table'

interface Row {
  id: number
  name: string
  ip: string
  note: string
}
const rows: Row[] = Array.from({ length: 60 }, (_, i) => ({ id: i, name: `PC-${i}`, ip: `10.0.0.${i}`, note: i === 0 ? '' : 'ok' }))
const columns: Column<Row>[] = [
  { key: 'name', header: 'Name', cell: (r) => r.name },
  { key: 'ip', header: 'IP', cell: (r) => r.ip },
  { key: 'note', header: 'Note', cell: (r) => r.note },
  { key: 'actions', header: '', cell: (r) => <button>Act {r.id}</button> },
]
const rowKey = (r: Row) => r.id

describe('DataTable toolbar', () => {
  beforeEach(() => window.localStorage.clear())
  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
    vi.unstubAllGlobals()
  })

  it('pages with the default size and changes the page size', () => {
    render(<DataTable rows={rows} columns={columns} rowKey={rowKey} storageKey="t1" />)
    expect(screen.getByText('1–50 of 60')).toBeInTheDocument()
    fireEvent.click(screen.getByLabelText('Next page'))
    expect(screen.getByText('51–60 of 60')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Rows per page'), { target: { value: '25' } })
    expect(screen.getByText('1–25 of 60')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Rows per page'), { target: { value: '0' } })
    expect(screen.getByText('1–60 of 60')).toBeInTheDocument()
    expect(screen.queryByLabelText('Next page')).toBeNull()
  })

  it('Cards view shows a title, label: value lines and the action cell; blank values are skipped', () => {
    render(<DataTable rows={rows.slice(0, 2)} columns={columns} rowKey={rowKey} storageKey="t2" />)
    fireEvent.click(screen.getByRole('button', { name: /Cards/ }))
    expect(screen.queryByRole('table')).toBeNull()
    const cards = document.querySelectorAll('[data-card]')
    expect(cards).toHaveLength(2)
    expect(cards[0]).toHaveTextContent('PC-0')
    expect(cards[0]).toHaveTextContent('IP')
    expect(cards[0]).toHaveTextContent('10.0.0.0')
    expect(cards[0]).not.toHaveTextContent('Note') // empty note: no line
    expect(cards[1]).toHaveTextContent('Note')
    expect(screen.getByText('Act 1')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: /Table/ }))
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  it('starts in Table view even at phone width; Cards only when picked', () => {
    vi.stubGlobal('matchMedia', (q: string) => ({ matches: true, media: q, addEventListener() {}, removeEventListener() {} }))
    render(<DataTable rows={rows.slice(0, 2)} columns={columns} rowKey={rowKey} storageKey="t-phone" />)
    expect(screen.getByRole('table')).toBeInTheDocument()
    expect(document.querySelectorAll('[data-card]')).toHaveLength(0)
  })

  it('a card click acts like a row click', () => {
    const onRowClick = vi.fn()
    render(<DataTable rows={rows.slice(0, 2)} columns={columns} rowKey={rowKey} onRowClick={onRowClick} storageKey="t3" />)
    fireEvent.click(screen.getByRole('button', { name: /Cards/ }))
    fireEvent.click(screen.getByText('PC-1'))
    expect(onRowClick).toHaveBeenCalledWith(rows[1])
  })

  it('remembers the choice per storageKey', () => {
    const { unmount } = render(<DataTable rows={rows} columns={columns} rowKey={rowKey} storageKey="a" />)
    fireEvent.click(screen.getByRole('button', { name: /Cards/ }))
    fireEvent.change(screen.getByLabelText('Rows per page'), { target: { value: '100' } })
    unmount()
    render(<DataTable rows={rows} columns={columns} rowKey={rowKey} storageKey="a" />)
    expect(screen.getByLabelText('Rows per page')).toHaveValue('100')
    expect(document.querySelectorAll('[data-card]')).toHaveLength(60)
    cleanup()
    render(<DataTable rows={rows} columns={columns} rowKey={rowKey} storageKey="b" />)
    expect(screen.getByLabelText('Rows per page')).toHaveValue('50')
    expect(screen.getByRole('table')).toBeInTheDocument()
  })

  it('still works when storage throws', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked')
    })
    render(<DataTable rows={rows} columns={columns} rowKey={rowKey} storageKey="x" />)
    fireEvent.click(screen.getByRole('button', { name: /Cards/ }))
    expect(document.querySelectorAll('[data-card]').length).toBe(50)
    fireEvent.change(screen.getByLabelText('Rows per page'), { target: { value: '25' } })
    expect(screen.getByText('1–25 of 60')).toBeInTheDocument()
  })
})

describe('DataTable "Sort by"', () => {
  afterEach(() => cleanup())
  const sortCols: Column<Row>[] = [
    { key: 'name', header: 'Name', cell: (r) => r.name, sort: (r) => r.name },
    { key: 'id', header: <span>Number</span>, sortLabel: 'Number', cell: (r) => String(r.id), sort: (r) => r.id, sortDescFirst: true },
    { key: 'ip', header: 'IP', cell: (r) => r.ip },
  ]

  it('lists the sortable columns, sorts by the chosen one and flips the direction', () => {
    render(<DataTable rows={rows.slice(0, 5)} columns={sortCols} rowKey={rowKey} storageKey="s1" />)
    const select = screen.getByLabelText('Sort by') as HTMLSelectElement
    expect(Array.from(select.options).map((o) => o.text)).toEqual(['Default order', 'Name', 'Number'])
    fireEvent.change(select, { target: { value: 'id' } })
    // "Number" sorts biggest first (sortDescFirst), like a first header click.
    expect(screen.getAllByRole('row')[1]).toHaveTextContent('PC-4')
    fireEvent.click(screen.getByLabelText(/switch to lowest first/))
    expect(screen.getAllByRole('row')[1]).toHaveTextContent('PC-0')
  })

  it('is not shown when the list has at most one sortable column', () => {
    render(<DataTable rows={rows.slice(0, 5)} columns={columns} rowKey={rowKey} storageKey="s2" />)
    expect(screen.queryByLabelText('Sort by')).toBeNull()
  })
})