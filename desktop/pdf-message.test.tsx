import { createHash } from 'node:crypto'
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { cleanup, fireEvent, render, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { textPart, toChatMessages } from '@/lib/chat-messages'
import { toRuntimeMessage } from '@/lib/chat-runtime'

import { readFileDataUrlForIpc } from '../../../../electron/hardening'
import { assistantMessage, stubThreadEnvironment, stubThreadViewportSize, ThreadRuntime } from '../test-utils'
import { Thread } from '.'

stubThreadEnvironment()
stubThreadViewportSize()

afterEach(() => {
  cleanup()
  delete (window as { hermesDesktop?: unknown }).hermesDesktop
})

const states = ['restored', 'legacy']
if (process.env.BRIDGE_PDF_LIVE_ROW) states.push('started')

it.each(states)('opens the original PDF from one %s user turn', async state => {
  const { text, path, cover, digest } = JSON.parse(readFileSync(process.env.BRIDGE_PDF_PROBE!, 'utf8'))
  const id = JSON.stringify(['plugin', 'dingtalk-bridge', 'paired-route', 'synthetic:pdf-replay'])
  // Before v1.4 the caption came first and the only reference was the original.
  const content = state === 'legacy' ? '[钉钉] [文件] two-pages.pdf\n\n' + text.split('\n')[0] : text
  const [stored] = toChatMessages([
    { id: 12, role: 'user', content, display_metadata: JSON.stringify({ submission_id: id }) }
  ])
  const message = state === 'started'
    ? { id: 'user-' + id, role: 'user' as const, parts: [textPart(text)], submissionId: id }
    : stored
  const openExternal = vi.fn().mockResolvedValue(undefined)
  window.hermesDesktop = {
    openExternal,
    readFileDataUrl: (requested: string) => readFileDataUrlForIpc(requested, { mimeType: 'image/jpeg' })
  } as unknown as Window['hermesDesktop']

  const { container } = render(
    <ThreadRuntime messages={[toRuntimeMessage(message), assistantMessage()]}>
      <Thread />
    </ThreadRuntime>
  )
  expect(container.querySelectorAll('[data-slot="aui_user-message-root"]')).toHaveLength(1)
  const turn = container.querySelector('[data-slot="aui_turn-pair"]')!
  const imageSelector = '[data-slot="aui_directive-image"] img'
  if (state === 'legacy') {
    expect(turn.querySelectorAll(imageSelector)).toHaveLength(0)
  } else {
    const jpeg = 'data:image/jpeg;base64,' + readFileSync(cover).toString('base64')
    await waitFor(() => {
      const images = turn.querySelectorAll(imageSelector)
      expect(images).toHaveLength(1)
      expect(images[0].getAttribute('src')).toBe(jpeg)
    })
  }
  const originals = Array.from(turn.querySelectorAll<HTMLElement>('[data-ref="file"]'))
    .filter(chip => chip.dataset.directiveId === path)
  expect(originals).toHaveLength(1)
  expect(within(turn as HTMLElement).queryByRole('button', { name: /open preview/i })).toBeNull()
  fireEvent.click(originals[0])
  expect(openExternal).toHaveBeenCalledTimes(1)
  const file = fileURLToPath(openExternal.mock.calls[0][0])
  expect(file).toBe(path)
  expect(createHash('sha256').update(readFileSync(file)).digest('hex')).toBe(digest)
})
