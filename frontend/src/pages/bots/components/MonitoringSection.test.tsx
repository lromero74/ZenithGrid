import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { MonitoringSection } from './BotFormModalSections'
import { getDefaultFormData } from '../../../components/bots/botUtils'

describe('streaming preference', () => {
  it('defaults new bots to streaming and explains candle timing and fallback', () => {
    render(<MonitoringSection formData={getDefaultFormData()} setFormData={vi.fn()} isNewBot />)
    expect(screen.getByRole('switch', { name: 'Use streaming when supported' })).toBeChecked()
    expect(screen.getByText(/Unsupported exchanges or conditions use polling/)).toBeInTheDocument()
  })

  it('saves an explicit opt-out without changing strategy settings', () => {
    const formData = getDefaultFormData()
    formData.strategy_config = { streaming_enabled: true, base_order_percentage: 3 }
    const setFormData = vi.fn()
    render(<MonitoringSection formData={formData} setFormData={setFormData} />)
    fireEvent.click(screen.getByRole('switch', { name: 'Use streaming when supported' }))
    expect(setFormData).toHaveBeenCalledWith({
      ...formData, strategy_config: { streaming_enabled: false, base_order_percentage: 3 },
    })
  })

  it('restores an existing opt-out and can enable it', () => {
    const formData = getDefaultFormData()
    formData.strategy_config = { streaming_enabled: false }
    const setFormData = vi.fn()
    render(<MonitoringSection formData={formData} setFormData={setFormData} isNewBot />)
    expect(screen.getByRole('switch')).not.toBeChecked()
    fireEvent.click(screen.getByRole('switch'))
    expect(setFormData).toHaveBeenCalledWith({
      ...formData, strategy_config: { streaming_enabled: true },
    })
  })

  it('identifies legacy settings instead of claiming a saved preference', () => {
    render(<MonitoringSection formData={getDefaultFormData()} setFormData={vi.fn()} />)
    expect(screen.getByText(/No preference saved/)).toBeInTheDocument()
  })
})
