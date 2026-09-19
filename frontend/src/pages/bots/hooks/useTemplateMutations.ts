import { useMutation, useQueryClient } from '@tanstack/react-query'
import { templatesApi, type BotTemplate } from '../../../services/api'
import { useNotifications } from '../../../contexts/NotificationContext'

// Saving a bot's current config as a reusable template (Quick-Start repo's
// "Save as template" action) — a straight POST to the existing per-user
// Templates API, invalidating the shared ['templates'] query on success so
// the new template shows up immediately everywhere templates are listed
// (this modal, and the create-form's Template dropdown).
export function useTemplateMutations() {
  const queryClient = useQueryClient()
  const { addToast } = useNotifications()

  const saveAsTemplate = useMutation({
    mutationFn: (template: BotTemplate) => templatesApi.create(template),
    onSuccess: (template) => {
      queryClient.invalidateQueries({ queryKey: ['templates'] })
      addToast({ type: 'info', title: 'Template Saved', message: `"${template.name}" is now available as a template.` })
    },
    onError: (error: Error & { response?: { data?: { detail?: string } } }) => {
      const message = error.response?.data?.detail || error.message || 'Failed to save template'
      addToast({ type: 'error', title: 'Save Template Failed', message })
    },
  })

  return { saveAsTemplate }
}
