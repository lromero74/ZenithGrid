/**
 * Admin Management Page
 *
 * Tab-based interface for RBAC administration:
 * - Users: view/edit users, assign groups, enable/disable accounts
 * - Groups: CRUD groups with role assignments
 * - Roles: CRUD roles with permission assignments
 *
 * Requires admin-level permissions. Superusers have full access.
 */

import { useState } from 'react'
import { Shield, User, Users, KeyRound, Heart, ShieldBan } from 'lucide-react'
import { useIsAdmin } from '../hooks/usePermission'
import { useAuth } from '../contexts/AuthContext'
import { AdminUsers } from './admin/AdminUsers'
import { AdminGroups } from './admin/AdminGroups'
import { AdminRoles } from './admin/AdminRoles'
import { AdminDonations } from './admin/AdminDonations'
import { AdminSecurity } from './admin/AdminSecurity'
import { StreamWarmupCard } from './admin/StreamWarmupCard'

type AdminTab = 'users' | 'groups' | 'roles' | 'donations' | 'security'

const TABS: { id: AdminTab; label: string; icon: typeof Users }[] = [
  { id: 'users', label: 'Users', icon: User },
  { id: 'groups', label: 'Groups', icon: Users },
  { id: 'roles', label: 'Roles', icon: KeyRound },
  { id: 'donations', label: 'Donations', icon: Heart },
  { id: 'security', label: 'Security', icon: ShieldBan },
]

export default function Admin() {
  const isAdmin = useIsAdmin()
  // Stream telemetry is superuser-only; delegated admins would only get a 403.
  const isSuperuser = useAuth().user?.is_superuser === true
  const [activeTab, setActiveTab] = useState<AdminTab>('users')

  if (!isAdmin) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[400px] text-slate-400">
        <Shield className="w-12 h-12 mb-4 text-red-400" />
        <h2 className="text-xl font-semibold text-white mb-2">Access Denied</h2>
        <p>You do not have permission to access admin management.</p>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center gap-3">
        <Shield className="w-6 h-6 text-yellow-400" />
        <h1 className="text-2xl font-bold">Admin Management</h1>
      </div>

      {isSuperuser && <StreamWarmupCard />}

      {/* Tab Navigation */}
      <div className="flex flex-wrap gap-1 bg-slate-800 rounded-lg p-1 border border-slate-700 w-fit max-w-full">
        {TABS.map(tab => {
          const Icon = tab.icon
          return (
            <button
              key={tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`flex items-center gap-1.5 px-3 sm:px-4 py-2 rounded-md text-xs sm:text-sm font-medium transition-colors ${
                activeTab === tab.id
                  ? 'bg-blue-600 text-white'
                  : 'text-slate-400 hover:text-white hover:bg-slate-700'
              }`}
            >
              <Icon className="w-4 h-4" />
              <span className="hidden sm:inline">{tab.label}</span>
            </button>
          )
        })}
      </div>

      {/* Tab Content */}
      {activeTab === 'users' && <AdminUsers />}
      {activeTab === 'groups' && <AdminGroups />}
      {activeTab === 'roles' && <AdminRoles />}
      {activeTab === 'donations' && <AdminDonations />}
      {activeTab === 'security' && <AdminSecurity />}
    </div>
  )
}
