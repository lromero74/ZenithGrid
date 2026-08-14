import type { ReactNode } from 'react'
import { Link } from 'react-router-dom'

interface AppNavLinkProps {
  to: string
  label: string
  className: string
  children: ReactNode
}

/** Top-nav link that keeps a name when the visible label is icon-only. */
export function AppNavLink({ to, label, className, children }: AppNavLinkProps) {
  return (
    <Link to={to} title={label} aria-label={label} className={className}>
      {children}
    </Link>
  )
}
