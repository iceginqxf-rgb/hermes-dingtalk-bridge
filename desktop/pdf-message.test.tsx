import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { textPart, toChatMessages } from '@/lib/chat-messages'
import { toRuntimeMessage } from '@/lib/chat-runtime'
import { localPreviewTarget } from '@/lib/local-preview'

import { readFileDataUrlForIpc } from '../../../../electron/hardening'
import { assistantMessage, stubThreadEnvironment, stubThreadViewportSize, ThreadRuntime } from '../test-utils'
import { Thread } from '.'

const openPreview = vi.hoisted(() => vi.fn())
vi.mock('@/store/preview', async original => ({
  ...(await original<typeof import('@/store/preview')>()),
  openPreview
}))

stubThreadEnvironment()
stubThreadViewportSize()

afterEach(() => {
  cleanup()
  openPreview.mockClear()
  delete (window as { hermesDesktop?: unknown }).hermesDesktop
})

const states = process.env.BRIDGE_PDF_LIVE_ROW ? ['restored', 'started'] : ['restored']

it.each(states)('shows the cover and opens the original in one %s user turn', async state => {
  const { text, path, cover, digest } = JSON.parse(readFileSync(process.env.BRIDGE_PDF_PROBE!, 'utf8'))
  const id = JSON.stringify(['plugin', 'dingtalk-bridge', 'paired-route', 'synthetic:pdf-replay'])
  const [stored] = toChatMessages([
    { id: 12, role: 'user', content: text, display_metadata: JSON.stringify({ submission_id: id }) }
  ])
  const message = state === 'started'
    ? { id: 'user-' + id, role: 'user' as const, parts: [textPart(text)], submissionId: id }
    : stored
  const jpeg = 'data:image/jpeg;base64,' + readFileSync(cover).toString('base64')
  const openExternal = vi.fn().mockResolvedValue(undefined)
  window.hermesDesktop = {
    openExternal,
    readFileDataUrl: (requested: string) => readFileDataUrlForIpc(requested, { mimeType: 'image/jpeg' }),
    normalizePreviewTarget: (requested: string) => localPreviewTarget(requested)
  } as unknown as Window['hermesDesktop']

  const { container } = render(
    <ThreadRuntime messages={[toRuntimeMessage(message), assistantMessage()]}>
      <Thread />
    </ThreadRuntime>
  )
  expect(container.querySelectorAll('[data-slot="aui_user-message-root"]')).toHaveLength(1)
  const turn = container.querySelector('[data-slot="aui_turn-pair"]')!
  const img = await waitFor(() => {
    const images = turn.querySelectorAll('[data-slot="aui_directive-image"] img')
    expect(images).toHaveLength(1)
    return images[0]
  })
  expect(img.getAttribute('src')).toBe(jpeg)
  const originals = Array.from(turn.querySelectorAll<HTMLElement>('[data-ref="file"]'))
    .filter(chip => chip.dataset.directiveId === path)
  const preview = within(turn as HTMLElement).queryByRole('button', { name: /open preview/i })
  expect(originals.length + Number(Boolean(preview))).toBe(1)
  let file: string
  if (preview) {
    fireEvent.click(preview)
    await waitFor(() => expect(openPreview).toHaveBeenCalledTimes(1))
    expect(openPreview.mock.calls[0][0].previewKind).toBe('pdf')
    file = openPreview.mock.calls[0][0].path
  } else {
    fireEvent.click(originals[0])
    expect(openExternal).toHaveBeenCalledTimes(1)
    file = fileURLToPath(openExternal.mock.calls[0][0])
  }
  expect(file).toBe(path)
  expect(createHash('sha256').update(readFileSync(file)).digest('hex')).toBe(digest)
})
