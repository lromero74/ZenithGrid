/**
 * Admin Users Tab
 *
 * Lists all users with group memberships, MFA status, and enable/disable controls.
 */

import { useState, useEffect } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Users, Shield, ShieldCheck, ShieldOff,
  CheckCircle, XCircle, RefreshCw, Clock, X, Trash2, MessageSquare,
} from 'lucide-react'
import {
  adminApi, AdminUser, AdminGroup, SessionPolicyConfig, api,
} from '../../services/api'
import { useConfirm } from '../../contexts/ConfirmContext'
import { useAuth } from '../../contexts/AuthContext'
import { getApiErrorMessage } from '../../utils/apiError'

// A user's login session as returned by the admin sessions endpoint.
interface AdminSession {
  session_id?: string
  id?: string
  ip_address?: string | null
  created_at?: string | null
}

export function AdminUsers() {
  const [users, setUsers] = useState<AdminUser[]>([])
  const [groups, setGroups] = useState<AdminGroup[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [editingUserId, setEditingUserId] = useState<number | null>(null)
  const [selectedGroupIds, setSelectedGroupIds] = useState<number[]>([])
  // Session management modal
  const [sessionUser, setSessionUser] = useState<AdminUser | null>(null)
  const [effectivePolicy, setEffectivePolicy] = useState<SessionPolicyConfig | null>(null)
  const [overridePolicy, setOverridePolicy] = useState<SessionPolicyConfig>({})
  const [activeSessions, setActiveSessions] = useState<AdminSession[]>([])
  const [sessionLoading, setSessionLoading] = useState(false)
  const [showOffline, setShowOffline] = useState(false)
  const confirm = useConfirm()
  const navigate = useNavigate()
  const { user: currentUser } = useAuth()

  const handleMessageAsAdmin = async (targetUserId: number) => {
    try {
      const { data } = await api.post('/chat/channels', {
        type: 'admin_dm',
        friend_id: targetUserId,
      })
      navigate('/chat', { state: { openChannelId: data.id } })
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to create admin channel'))
    }
  }

  const fetchData = async () => {
    setLoading(true)
    setError(null)
    try {
      const [usersData, groupsData] = await Promise.all([
        adminApi.getUsers(),
        adminApi.getGroups(),
      ])
      setUsers(usersData)
      setGroups(groupsData)
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to load users'))
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => { fetchData() }, [])

  // Live presence updates from WebSocket (RBAC-scoped — only admins receive these)
  useEffect(() => {
    const handler = (e: Event) => {
      const { user_id, is_online } = (e as CustomEvent).detail
      setUsers(prev => prev.map(u =>
        u.id === user_id ? { ...u, is_online } : u
      ))
    }
    window.addEventListener('admin:user_presence', handler)
    return () => window.removeEventListener('admin:user_presence', handler)
  }, [])

  const handleToggleStatus = async (user: AdminUser) => {
    const action = user.is_active ? 'disable' : 'enable'
    const confirmed = await confirm({
      title: `${action === 'disable' ? 'Disable' : 'Enable'} User`,
      message: `Are you sure you want to ${action} ${user.email}?`,
      confirmLabel: action === 'disable' ? 'Disable' : 'Enable',
      variant: action === 'disable' ? 'danger' : 'default',
    })
    if (!confirmed) return

    try {
      await adminApi.updateUserStatus(user.id, !user.is_active)
      await fetchData()
    } catch (err) {
      setError(getApiErrorMessage(err, `Failed to ${action} user`))
    }
  }

  const handleEditGroups = (user: AdminUser) => {
    setEditingUserId(user.id)
    setSelectedGroupIds(user.groups.map(g => g.id))
  }

  const handleSaveGroups = async () => {
    if (editingUserId === null) return
    try {
      await adminApi.updateUserGroups(editingUserId, selectedGroupIds)
      setEditingUserId(null)
      await fetchData()
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to update groups'))
    }
  }

  const toggleGroup = (groupId: number) => {
    setSelectedGroupIds(prev =>
      prev.includes(groupId)
        ? prev.filter(id => id !== groupId)
        : [...prev, groupId]
    )
  }

  const openSessionModal = async (user: AdminUser) => {
    setSessionUser(user)
    setOverridePolicy(user.session_policy_override || {})
    setSessionLoading(true)
    try {
      const [policyResp, sessionsResp] = await Promise.all([
        adminApi.getEffectiveSessionPolicy(user.id),
        adminApi.getUserSessions(user.id),
      ])
      setEffectivePolicy(policyResp.effective_policy ?? policyResp)
      setActiveSessions(sessionsResp.sessions ?? sessionsResp)
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to load session info'))
    } finally {
      setSessionLoading(false)
    }
  }

  const closeSessionModal = () => {
    setSessionUser(null)
    setEffectivePolicy(null)
    setActiveSessions([])
  }

  const handleSaveOverride = async () => {
    if (!sessionUser) return
    try {
      await adminApi.updateUserSessionPolicy(
        sessionUser.id, overridePolicy
      )
      const policyResp =
        await adminApi.getEffectiveSessionPolicy(
          sessionUser.id
        )
      setEffectivePolicy(policyResp.effective_policy ?? policyResp)
      await fetchData()
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to save session override'))
    }
  }

  const handleForceEnd = async (sessionId: string) => {
    if (!sessionUser) return
    const confirmed = await confirm({
      title: 'End Session',
      message: 'Force-end this session? The user will be logged out.',
      confirmLabel: 'End Session',
      variant: 'danger',
    })
    if (!confirmed) return
    try {
      await adminApi.forceEndSession(
        sessionUser.id, sessionId
      )
      const sessionsResp = await adminApi.getUserSessions(
        sessionUser.id
      )
      setActiveSessions(sessionsResp.sessions ?? sessionsResp)
    } catch (err) {
      setError(getApiErrorMessage(err, 'Failed to end session'))
    }
  }

  if (loading) {
    return <div className="flex justify-center py-12"><RefreshCw className="w-6 h-6 animate-spin text-slate-400" /></div>
  }

  const filteredUsers = showOffline ? users : users.filter(u => u.is_online)

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold flex items-center gap-2">
          <Users className="w-5 h-5" /> Users ({filteredUsers.length}{!showOffline && filteredUsers.length !== users.length ? ` of ${users.length}` : ''})
        </h2>
        <div className="flex items-center gap-3">
          <label className="flex items-center gap-2 text-xs text-slate-400 cursor-pointer">
            <input
              type="checkbox"
              checked={showOffline}
              onChange={e => setShowOffline(e.target.checked)}
              className="rounded border-slate-600"
            />
            Show Offline
          </label>
          <button onClick={fetchData} className="p-2 text-slate-400 hover:text-white rounded-lg hover:bg-slate-700 transition-colors">
            <RefreshCw className="w-4 h-4" />
          </button>
        </div>
      </div>

      {error && (
        <div className="bg-red-900/30 border border-red-700 rounded-lg p-3 text-red-300 text-sm">
          {error}
          <button onClick={() => setError(null)} className="ml-2 text-red-400 hover:text-red-200">dismiss</button>
        </div>
      )}

      {/* Desktop table */}
      <div className="hidden sm:block bg-slate-800 rounded-lg border border-slate-700 overflow-hidden">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-slate-700 text-slate-400">
              <th className="text-left p-3">Email</th>
              <th className="text-left p-3">Groups</th>
              <th className="text-center p-3">MFA</th>
              <th className="text-center p-3">Status</th>
              <th className="text-right p-3">Actions</th>
            </tr>
          </thead>
          <tbody>
            {filteredUsers.map(user => (
              <tr key={user.id} className="border-b border-slate-700/50 hover:bg-slate-700/30">
                <td className="p-3">
                  <div className="flex items-center gap-2">
                    <span className={`w-2 h-2 rounded-full shrink-0 ${user.is_online ? 'bg-green-400' : 'bg-slate-600'}`} title={user.is_online ? 'Online' : 'Offline'} />
                    {user.is_superuser && <span title="Superuser"><Shield className="w-4 h-4 text-yellow-400" /></span>}
                    <div>
                      <p className="font-medium">{user.display_name || user.email}</p>
                      {user.display_name && <p className="text-xs text-slate-400">{user.email}</p>}
                      <p className="text-xs text-slate-500">
                        {user.last_login_at
                          ? `Last login: ${new Date(user.last_login_at).toLocaleDateString()} ${new Date(user.last_login_at).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}`
                          : 'Never logged in'}
                      </p>
                      {user.login_locations && user.login_locations.length > 0 && (
                        <div className="mt-0.5 space-y-0.5">
                          {user.login_locations.map((loc, i) => (
                            <p key={i} className="text-[0.65rem] text-cyan-400/70">
                              {loc.ip} — {[loc.city, loc.region, loc.country].filter(Boolean).join(', ') || 'Unknown'}
                              {loc.org && <span className="text-slate-600 ml-1">({loc.org})</span>}
                            </p>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                </td>
                <td className="p-3">
                  {editingUserId === user.id ? (
                    <div className="space-y-1">
                      {groups.map(g => (
                        <label key={g.id} className="flex items-center gap-1.5 text-xs cursor-pointer">
                          <input
                            type="checkbox"
                            checked={selectedGroupIds.includes(g.id)}
                            onChange={() => toggleGroup(g.id)}
                            className="rounded border-slate-600"
                          />
                          <span className={g.is_system ? 'text-yellow-300' : ''}>{g.name}</span>
                        </label>
                      ))}
                      <div className="flex gap-1 mt-2">
                        <button onClick={handleSaveGroups} className="px-2 py-1 bg-blue-600 hover:bg-blue-700 rounded text-xs">Save</button>
                        <button onClick={() => setEditingUserId(null)} className="px-2 py-1 bg-slate-600 hover:bg-slate-500 rounded text-xs">Cancel</button>
                      </div>
                    </div>
                  ) : (
                    <div className="flex flex-wrap gap-1">
                      {user.groups.length === 0 && <span className="text-slate-500 text-xs">No groups</span>}
                      {user.groups.map(g => (
                        <span key={g.id} className="px-2 py-0.5 bg-slate-700 rounded text-xs">{g.name}</span>
                      ))}
                    </div>
                  )}
                </td>
                <td className="p-3 text-center">
                  {user.mfa_enabled || user.mfa_email_enabled ? (
                    <span title="MFA enabled"><ShieldCheck className="w-4 h-4 text-green-400 mx-auto" /></span>
                  ) : (
                    <span title="MFA disabled"><ShieldOff className="w-4 h-4 text-slate-500 mx-auto" /></span>
                  )}
                </td>
                <td className="p-3 text-center">
                  {user.is_active ? (
                    <span title="Active"><CheckCircle className="w-4 h-4 text-green-400 mx-auto" /></span>
                  ) : (
                    <span title="Disabled"><XCircle className="w-4 h-4 text-red-400 mx-auto" /></span>
                  )}
                </td>
                <td className="p-3 text-right">
                  <div className="flex items-center justify-end gap-1">
                    {user.id !== currentUser?.id && user.is_online && (
                      <button
                        onClick={() => handleMessageAsAdmin(user.id)}
                        className="p-1 text-cyan-400 hover:text-cyan-300 hover:bg-slate-700 rounded transition-colors"
                        title="Message as Admin"
                      >
                        <MessageSquare className="w-4 h-4" />
                      </button>
                    )}
                    <button
                      onClick={() => openSessionModal(user)}
                      className="px-2 py-1 text-xs text-amber-400 hover:text-amber-300 hover:bg-slate-700 rounded transition-colors"
                    >
                      Session
                    </button>
                    <button
                      onClick={() => handleEditGroups(user)}
                      className="px-2 py-1 text-xs text-blue-400 hover:text-blue-300 hover:bg-slate-700 rounded transition-colors"
                    >
                      Groups
                    </button>
                    <button
                      onClick={() => handleToggleStatus(user)}
                      disabled={user.is_superuser}
                      className={`px-2 py-1 text-xs rounded transition-colors ${
                        user.is_superuser
                          ? 'text-slate-600 cursor-not-allowed'
                          : user.is_active
                            ? 'text-red-400 hover:text-red-300 hover:bg-slate-700'
                            : 'text-green-400 hover:text-green-300 hover:bg-slate-700'
                      }`}
                    >
                      {user.is_active ? 'Disable' : 'Enable'}
                    </button>
                  </div>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Mobile card layout */}
      <div className="sm:hidden space-y-3">
        {filteredUsers.map(user => (
          <div key={user.id} className="bg-slate-800 rounded-lg border border-slate-700 p-3 space-y-2">
            {/* User info */}
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 min-w-0">
                <span className={`w-2 h-2 rounded-full shrink-0 ${user.is_online ? 'bg-green-400' : 'bg-slate-600'}`} title={user.is_online ? 'Online' : 'Offline'} />
                {user.is_superuser && <Shield className="w-4 h-4 text-yellow-400 shrink-0" />}
                <div className="min-w-0">
                  <p className="font-medium text-sm truncate">{user.display_name || user.email}</p>
                  {user.display_name && <p className="text-[0.65rem] text-slate-400 truncate">{user.email}</p>}
                  <p className="text-[0.6rem] text-slate-500">
                    {user.last_login_at
                      ? `Last: ${new Date(user.last_login_at).toLocaleDateString()}`
                      : 'Never'}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-1.5 shrink-0">
                {user.mfa_enabled || user.mfa_email_enabled
                  ? <ShieldCheck className="w-4 h-4 text-green-400" />
                  : <ShieldOff className="w-4 h-4 text-slate-500" />}
                {user.is_active
                  ? <CheckCircle className="w-4 h-4 text-green-400" />
                  : <XCircle className="w-4 h-4 text-red-400" />}
              </div>
            </div>

            {/* Groups */}
            {editingUserId === user.id ? (
              <div className="space-y-1.5 bg-slate-900/50 rounded p-2">
                {groups.map(g => (
                  <label key={g.id} className="flex items-center gap-2 text-xs cursor-pointer">
                    <input
                      type="checkbox"
                      checked={selectedGroupIds.includes(g.id)}
                      onChange={() => toggleGroup(g.id)}
                      className="rounded border-slate-600"
                    />
                    <span className={g.is_system ? 'text-yellow-300' : ''}>{g.name}</span>
                  </label>
                ))}
                <div className="flex gap-1.5 mt-2">
                  <button onClick={handleSaveGroups} className="px-3 py-1.5 bg-blue-600 hover:bg-blue-700 rounded text-xs">Save</button>
                  <button onClick={() => setEditingUserId(null)} className="px-3 py-1.5 bg-slate-600 hover:bg-slate-500 rounded text-xs">Cancel</button>
                </div>
              </div>
            ) : (
              <div className="flex flex-wrap gap-1">
                {user.groups.length === 0 && <span className="text-slate-500 text-xs">No groups</span>}
                {user.groups.map(g => (
                  <span key={g.id} className="px-2 py-0.5 bg-slate-700 rounded text-xs">{g.name}</span>
                ))}
              </div>
            )}

            {/* Actions */}
            <div className="flex gap-1.5 pt-1 border-t border-slate-700/50">
              <button
                onClick={() => openSessionModal(user)}
                className="px-2.5 py-1 text-xs text-amber-400 hover:bg-slate-700 rounded transition-colors"
              >
                Session
              </button>
              <button
                onClick={() => handleEditGroups(user)}
                className="px-2.5 py-1 text-xs text-blue-400 hover:bg-slate-700 rounded transition-colors"
              >
                Groups
              </button>
              <button
                onClick={() => handleToggleStatus(user)}
                disabled={user.is_superuser}
                className={`px-2.5 py-1 text-xs rounded transition-colors ${
                  user.is_superuser
                    ? 'text-slate-600 cursor-not-allowed'
                    : user.is_active
                      ? 'text-red-400 hover:bg-slate-700'
                      : 'text-green-400 hover:bg-slate-700'
                }`}
              >
                {user.is_active ? 'Disable' : 'Enable'}
              </button>
            </div>
          </div>
        ))}
      </div>

      {/* Session Management Modal */}
      {sessionUser && (
        <div className="fixed inset-0 modal-viewport bg-black/60 flex items-center justify-center z-50 p-4">
          <div className="bg-slate-800 rounded-xl border border-slate-700 p-6 max-w-lg w-full max-h-[80vh] overflow-y-auto">
            <div className="flex items-center justify-between mb-4">
              <h3 className="font-semibold flex items-center gap-2">
                <Clock className="w-5 h-5 text-amber-400" />
                Sessions: {sessionUser.email}
              </h3>
              <button
                onClick={closeSessionModal}
                className="text-slate-400 hover:text-white"
              >
                <X className="w-5 h-5" />
              </button>
            </div>

            {sessionLoading ? (
              <div className="flex justify-center py-8">
                <RefreshCw className="w-5 h-5 animate-spin text-slate-400" />
              </div>
            ) : (
              <div className="space-y-4">
                {/* Effective Policy */}
                {effectivePolicy && (
                  <div className="bg-slate-900 rounded-lg p-3">
                    <p className="text-xs text-slate-400 mb-2 font-medium">
                      Effective Policy (from groups):
                    </p>
                    <div className="grid grid-cols-2 gap-1 text-xs">
                      <span className="text-slate-500">
                        Timeout:
                      </span>
                      <span>
                        {effectivePolicy
                          .session_timeout_minutes
                          ? `${effectivePolicy.session_timeout_minutes}m`
                          : 'None'}
                      </span>
                      <span className="text-slate-500">
                        Auto-logout:
                      </span>
                      <span>
                        {effectivePolicy.auto_logout
                          ? 'Yes' : 'No'}
                      </span>
                      <span className="text-slate-500">
                        Max sessions:
                      </span>
                      <span>
                        {effectivePolicy
                          .max_simultaneous_sessions
                          ?? 'Unlimited'}
                      </span>
                      <span className="text-slate-500">
                        Max per IP:
                      </span>
                      <span>
                        {effectivePolicy
                          .max_sessions_per_ip
                          ?? 'Unlimited'}
                      </span>
                      <span className="text-slate-500">
                        Cooldown:
                      </span>
                      <span>
                        {effectivePolicy
                          .relogin_cooldown_minutes
                          ? `${effectivePolicy.relogin_cooldown_minutes}m`
                          : 'None'}
                      </span>
                    </div>
                  </div>
                )}

                {/* Override Fields */}
                <div>
                  <p className="text-xs text-slate-400 mb-2 font-medium">
                    User Override:
                  </p>
                  <div className="grid grid-cols-2 gap-2">
                    <div>
                      <label className="text-xs text-slate-500">
                        Timeout (min)
                      </label>
                      <input
                        type="number" min={1}
                        value={overridePolicy
                          .session_timeout_minutes ?? ''}
                        onChange={e =>
                          setOverridePolicy(p => ({
                            ...p,
                            session_timeout_minutes:
                              e.target.value
                                ? Number(e.target.value)
                                : null,
                          }))
                        }
                        placeholder="Inherit"
                        className="w-full px-2 py-1.5 bg-slate-900 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-slate-500">
                        Max Sessions
                      </label>
                      <input
                        type="number" min={1}
                        value={overridePolicy
                          .max_simultaneous_sessions
                          ?? ''}
                        onChange={e =>
                          setOverridePolicy(p => ({
                            ...p,
                            max_simultaneous_sessions:
                              e.target.value
                                ? Number(e.target.value)
                                : null,
                          }))
                        }
                        placeholder="Inherit"
                        className="w-full px-2 py-1.5 bg-slate-900 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-slate-500">
                        Max Per IP
                      </label>
                      <input
                        type="number" min={1}
                        value={overridePolicy
                          .max_sessions_per_ip ?? ''}
                        onChange={e =>
                          setOverridePolicy(p => ({
                            ...p,
                            max_sessions_per_ip:
                              e.target.value
                                ? Number(e.target.value)
                                : null,
                          }))
                        }
                        placeholder="Inherit"
                        className="w-full px-2 py-1.5 bg-slate-900 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="text-xs text-slate-500">
                        Cooldown (min)
                      </label>
                      <input
                        type="number" min={1}
                        value={overridePolicy
                          .relogin_cooldown_minutes
                          ?? ''}
                        onChange={e =>
                          setOverridePolicy(p => ({
                            ...p,
                            relogin_cooldown_minutes:
                              e.target.value
                                ? Number(e.target.value)
                                : null,
                          }))
                        }
                        placeholder="Inherit"
                        className="w-full px-2 py-1.5 bg-slate-900 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                      />
                    </div>
                  </div>
                  <label className="flex items-center gap-2 mt-2 text-xs cursor-pointer">
                    <input
                      type="checkbox"
                      checked={
                        overridePolicy.auto_logout
                          ?? false
                      }
                      onChange={e =>
                        setOverridePolicy(p => ({
                          ...p,
                          auto_logout:
                            e.target.checked || null,
                        }))
                      }
                      className="rounded border-slate-600"
                    />
                    <span className="text-slate-300">
                      Auto-logout at expiry
                    </span>
                  </label>
                  <button
                    onClick={handleSaveOverride}
                    className="mt-2 px-3 py-1.5 bg-blue-600 hover:bg-blue-700 rounded text-xs transition-colors"
                  >
                    Save Override
                  </button>
                </div>

                {/* Active Sessions */}
                <div>
                  <p className="text-xs text-slate-400 mb-2 font-medium">
                    Active Sessions
                    ({activeSessions.length}):
                  </p>
                  {activeSessions.length === 0 ? (
                    <p className="text-xs text-slate-500">
                      No active sessions
                    </p>
                  ) : (
                    <div className="space-y-2">
                      {activeSessions.map((s: AdminSession) => (
                        <div
                          key={s.session_id || s.id}
                          className="flex items-center justify-between bg-slate-900 rounded p-2 text-xs"
                        >
                          <div>
                            <p className="text-slate-300">
                              {s.ip_address || 'Unknown IP'}
                            </p>
                            {s.created_at && (
                              <p className="text-slate-500">
                                Started:{' '}
                                {new Date(
                                  s.created_at
                                ).toLocaleString()}
                              </p>
                            )}
                          </div>
                          <button
                            onClick={() =>
                              handleForceEnd(
                                s.session_id || s.id || ''
                              )
                            }
                            className="p-1 text-red-400 hover:text-red-300 hover:bg-slate-700 rounded transition-colors"
                            title="Force end session"
                          >
                            <Trash2 className="w-3.5 h-3.5" />
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  )
}
