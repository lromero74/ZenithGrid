import { prepareLaunchViewport } from './utils/launchViewport'
import React from 'react'
import ReactDOM from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import App from './App.tsx'
import './index.css'
import {
  getStoredAuthUserId,
  hydrateSessionQueries,
} from './utils/sessionQueryPersistence'

prepareLaunchViewport()

const queryClient = new QueryClient({
  defaultOptions: {
    queries: {
      refetchOnWindowFocus: false,
      retry: 1,
      staleTime: 30000, // 30 seconds
      gcTime: 1000 * 60 * 3, // Garbage collect unused cache after 3 min (default 5 min)
    },
  },
})

performance.mark?.('zenith:bootstrap')
const storedUserId = getStoredAuthUserId()
if (storedUserId !== null) {
  hydrateSessionQueries(queryClient, storedUserId)
}

ReactDOM.createRoot(document.getElementById('root')!).render(
  <React.StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </React.StrictMode>,
)
