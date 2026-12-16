// @vitest-environment jsdom
import { act, cleanup, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { useDialogs, useSession } from '../../stores'
import { PhoneActivity } from './PhoneActivity'

beforeEach(() => {
  vi.useFakeTimers()
  useSession.setState({ connected: true })
})

afterEach(() => {
  cleanup()
  useDialogs.setState(useDialogs.getInitialState(), true)
  useSession.setState(useSession.getInitialState(), true)
  vi.useRealTimers()
})

it('skips short work and groups ongoing activity without concealing a warning', () => {
  const { container, rerender } = render(<PhoneActivity busy status="Working…" />)
  act(() => vi.advanceTimersByTime(200))
  expect(container.firstChild).toBeNull()
  rerender(<PhoneActivity busy status="Listening to companion voices (0/1 complete, 6 seconds elapsed)..." />)
  act(() => vi.advanceTimersByTime(200))
  expect(screen.getByRole('status').textContent).toBe('The tale unfolds…')
  expect(container.querySelector('details')?.open).toBe(false)
  rerender(<PhoneActivity busy status="Please reconnect." />)
  expect(screen.getByRole('status').textContent).toBe('Please reconnect.')
  rerender(<PhoneActivity busy={false} status={null} />)
  expect(container.firstChild).toBeNull()
})

it('keeps the raw status available and surfaces a retry, failure or unusually long wait', () => {
  const wait = {
    kind: 'provider_call' as const,
    purpose: 'turn',
    taskId: 'turn-1',
    provider: null,
    providerName: null,
    attempt: 1,
    maxAttempts: null,
    elapsedMs: 3500,
    phase: 'working',
    lastActivityMs: null,
    retryInMs: null,
  }
  useSession.setState({ wait, waitReceivedAt: performance.now() })
  const { container } = render(<PhoneActivity busy status="Turn details" />)
  act(() => vi.advanceTimersByTime(500))
  expect(screen.getByRole('status').textContent).toBe('The tale unfolds…')
  expect(container.querySelector('details')?.textContent).toContain('Turn details')
  for (const update of [{ retryInMs: 4000 }, { phase: 'failed' }, { elapsedMs: 61000 }]) {
    act(() => useSession.setState({ wait: { ...wait, ...update } }))
    expect(screen.getByRole('status').textContent).toBe('Turn details')
  }
})

it('shows one animated book with actual progress for sustained compaction only', () => {
  const dialogs = useDialogs.getState()
  const { container } = render(<PhoneActivity busy status="Working…" />)
  act(() => dialogs.compressionStart({ total_sections: 7 }))
  act(() => vi.advanceTimersByTime(500))
  expect(container.querySelector('.chronicle-seal')).toBeNull()
  act(() => dialogs.compressionProgress({ completed: 6, total: 7, from_cache: true }))
  act(() => vi.advanceTimersByTime(200))
  expect(screen.getByRole('status').textContent).toContain('6 of 7')
  expect(container.querySelector('.mq-activity, progress')).toBeNull()
  act(() => dialogs.compressionComplete({ reduction_percentage: 42, original_size: 100, compressed_size: 58 }))
  expect(container.querySelector('.chronicle-seal')).toBeNull()
  expect(screen.getByRole('status').textContent).toBe('The tale unfolds…')
})
