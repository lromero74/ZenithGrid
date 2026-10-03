/**
 * Accessibility contract for the app-wide confirm dialog (ConfirmProvider).
 *
 * The dialog is shared by every destructive / money-affecting action in the
 * app, so it must expose dialog semantics, pull focus in on open, hold focus
 * while it is modal, close on Escape, and give focus back to the trigger.
 */

import { describe, test, expect, beforeEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { ConfirmProvider } from './ConfirmProvider'
import { useConfirm } from './ConfirmContext'

function Harness({ onResult }: { onResult?: (value: boolean) => void }) {
  const confirm = useConfirm()
  return (
    <div>
      <button
        data-testid="trigger"
        onClick={() => {
          void confirm({ title: 'Delete Item', message: 'This is permanent.' }).then((v) => {
            onResult?.(v)
          })
        }}
      >
        Trigger
      </button>
      <button data-testid="behind">Behind</button>
    </div>
  )
}

async function openDialog(onResult?: (value: boolean) => void) {
  const user = userEvent.setup()
  render(
    <ConfirmProvider>
      <Harness onResult={onResult} />
    </ConfirmProvider>
  )
  await user.click(screen.getByTestId('trigger'))
  return user
}

describe('ConfirmProvider dialog accessibility', () => {
  beforeEach(() => {
    document.body.innerHTML = ''
  })

  test('exposes dialog role, aria-modal and the title as its accessible name', async () => {
    await openDialog()

    const dialog = screen.getByRole('dialog', { name: 'Delete Item' })
    expect(dialog).toHaveAttribute('aria-modal', 'true')
  })

  test('gives the icon-only close button an accessible name', async () => {
    await openDialog()

    expect(screen.getByRole('button', { name: /^close /i })).toBeInTheDocument()
  })

  test('moves focus into the dialog when it opens', async () => {
    await openDialog()

    const dialog = screen.getByRole('dialog', { name: 'Delete Item' })
    expect(dialog.contains(document.activeElement)).toBe(true)
  })

  test('Tab and Shift+Tab cycle inside the dialog', async () => {
    const user = await openDialog()
    const dialog = screen.getByRole('dialog', { name: 'Delete Item' })
    const focusable = [
      screen.getByRole('button', { name: /^close /i }),
      screen.getByRole('button', { name: 'Cancel' }),
      screen.getByRole('button', { name: 'Confirm' }),
    ]
    const outside = screen.getByTestId('behind')

    // Walk forward one full cycle plus the wrap from the last control to the
    // first: close -> cancel -> confirm -> close.
    for (const expected of [focusable[0], focusable[1], focusable[2], focusable[0]]) {
      await user.tab()
      expect(dialog.contains(document.activeElement)).toBe(true)
      expect(document.activeElement).not.toBe(outside)
      expect(document.activeElement).toBe(expected)
    }

    // And backwards, also staying inside.
    await user.tab({ shift: true })
    expect(document.activeElement).toBe(focusable[focusable.length - 1])
    expect(dialog.contains(document.activeElement)).toBe(true)
  })

  test('Escape closes the dialog and resolves false', async () => {
    let resolved: boolean | undefined
    const user = await openDialog((v) => {
      resolved = v
    })

    await user.keyboard('{Escape}')

    expect(screen.queryByRole('dialog')).toBeNull()
    expect(resolved).toBe(false)
  })

  test('restores focus to the trigger after the dialog closes', async () => {
    const user = await openDialog()
    const trigger = screen.getByTestId('trigger')

    await user.keyboard('{Escape}')
    expect(document.activeElement).toBe(trigger)

    await user.click(trigger)
    expect(screen.getByRole('dialog', { name: 'Delete Item' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Confirm' }))
    expect(document.activeElement).toBe(trigger)
  })

  test('does not leave focus trapped after the dialog unmounts', async () => {
    const user = await openDialog()
    const behind = screen.getByTestId('behind')

    await user.click(screen.getByRole('button', { name: 'Confirm' }))
    expect(screen.queryByRole('dialog')).toBeNull()

    // Focus went back to the trigger, and tabbing continues into page content.
    expect(document.activeElement).toBe(screen.getByTestId('trigger'))
    await user.tab()
    expect(document.activeElement).toBe(behind)
  })
})