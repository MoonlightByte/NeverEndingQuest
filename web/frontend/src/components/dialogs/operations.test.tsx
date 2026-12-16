// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useDialogs } from '../../stores'
import { CompressionOverlay } from './CompressionOverlay'
import { ModuleProgressOverlay } from './ModuleProgressOverlay'

const initialDialogs = useDialogs.getState()

beforeEach(() => {
  useDialogs.setState(initialDialogs, true)
})

afterEach(() => {
  cleanup()
  vi.useRealTimers()
})

describe('terminal operation feedback', () => {
  it('shows a compression error restored without a preceding start event', () => {
    useDialogs.getState().compressionFailed({ error: 'Provider unavailable' })
    render(<CompressionOverlay />)
    expect(screen.getByText('Chronicle compression failed: Provider unavailable')).toBeTruthy()
  })

  it('keeps chronicle work in the store without a player banner', () => {
    const dialogs = useDialogs.getState()
    const { container } = render(<CompressionOverlay />)
    act(() => dialogs.compressionStart({ total_sections: 2 }))
    expect(container.firstChild).toBeNull()
    act(() => dialogs.compressionProgress({ completed: 1, total: 2, from_cache: true }))
    expect(container.firstChild).toBeNull()
    act(() => dialogs.compressionComplete({ reduction_percentage: 42, original_size: 100, compressed_size: 58 }))
    expect(useDialogs.getState().compression.result?.reduction_percentage).toBe(42)
    expect(container.firstChild).toBeNull()
  })

  it.each(['live', 'snapshot'])('keeps a failure until timeout on an unstamped %s success', (mode) => {
    vi.useFakeTimers()
    const dialogs = useDialogs.getState()
    dialogs.compressionFailed({ error: 'disk' })
    const { container } = render(<CompressionOverlay />)
    act(() => vi.advanceTimersByTime(500))
    const result = { reduction_percentage: 42, original_size: 100, compressed_size: 58 }
    act(() => {
      if (mode === 'live') dialogs.compressionComplete(result)
      else dialogs.applyOperationSnapshot({ compression: { event: 'compression_complete', ...result } })
    })
    act(() => vi.advanceTimersByTime(500))
    expect(screen.getByRole('status').textContent).toContain('disk')
    act(() => vi.advanceTimersByTime(1000))
    expect(container.firstChild).toBeNull()
  })

  it('clears a previous failure on a newer stamped reconnect success', () => {
    useDialogs.getState().compressionFailed({ error: 'Provider unavailable' })
    const { container } = render(<CompressionOverlay />)
    expect(screen.getByRole('status')).toBeTruthy()
    act(() => useDialogs.getState().applyOperationSnapshot({
      compression: { event: 'compression_complete', status: 'complete', compression_sequence: 3, reduction_percentage: 42 },
    }))
    expect(container.firstChild).toBeNull()
  })

  it('marks compression failure as an explicit red safety state', () => {
    useDialogs.getState().compressionFailed({ error: 'Provider unavailable' })
    const { container } = render(<CompressionOverlay />)

    expect(container.querySelector('.neq-compression-progress-parity')?.classList.contains('failed')).toBe(true)
    expect(container.querySelector('.neq-compression-bar-parity')?.classList.contains('failed')).toBe(true)
  })

  it('renders changing companion-memory recovery progress', () => {
    useDialogs.getState().memoryUpgradeStart({ completed: 0, total: 10, message: 'recovering companion memories', stage: 'start' })
    useDialogs.getState().memoryUpgradeProgress({ completed: 4, total: 10, message: 'recovering memories', stage: 'journal' })
    render(<CompressionOverlay />)

    expect(screen.getByText('Companion Memory Recovery')).toBeTruthy()
    expect(screen.getByText('recovering memories (4/10)')).toBeTruthy()
  })

  it('renders a companion-memory terminal restored from a reconnect snapshot', () => {
    useDialogs.getState().applyOperationSnapshot({
      compression: {
        event: 'episodic_upgrade_complete',
        status: 'running',
        completed: 10,
        total: 10,
        message: 'companions remember the journey',
        stage: 'complete',
      },
    })
    render(<CompressionOverlay />)

    expect(screen.getByText('Companion Memory Recovery')).toBeTruthy()
    expect(screen.getByText('companions remember the journey')).toBeTruthy()
  })

  it('renders failed module terminal state with the legacy red treatment', () => {
    useDialogs.getState().moduleProgress({
      build_id: 'failed-build',
      stage: 7,
      total_stages: 9,
      stage_name: 'Publication Failed',
      percentage: 100,
      message: 'Could not publish the next module.',
      status: 'failed',
      terminal: true,
      success: false,
      error: 'disk error',
    })
    const { container } = render(<ModuleProgressOverlay />)
    // #2067: a non-blocking line in the story column; the reason stays in the story's error card.
    expect(screen.getByText('The new adventure could not be prepared.').style.color).toBe('rgb(255, 138, 128)')
    expect(screen.getByRole('button', { name: 'Close' })).toBeTruthy()
    expect(screen.queryByText('Could not publish the next module.')).toBeNull()
    expect(container.querySelector('[aria-modal="true"]')).toBeNull()
  })
})
