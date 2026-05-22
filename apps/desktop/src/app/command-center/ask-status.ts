import type { AskStatusResponse } from '@/types/hermes'

export interface AskStatusDescription {
  detail: string
  label: string
  tone: 'good' | 'muted' | 'warn'
}

export function describeAskStatus(status?: AskStatusResponse | null): AskStatusDescription {
  if (!status || !status.configured || status.status === 'not_configured') {
    return {
      detail: 'Set ASK_LOCAL_RUNTIME_JOURNAL_PATH to inspect an explicit local journal.',
      label: 'ASK not configured',
      tone: 'muted'
    }
  }

  if (status.status === 'ready') {
    const count = typeof status.journal_count === 'number' ? status.journal_count : 0
    const heartbeat = status.heartbeat_status
      ? ` · heartbeat ${status.heartbeat_status}${status.heartbeat_pid ? ` (pid ${status.heartbeat_pid})` : ''}`
      : ''

    return {
      detail: `${count} ${count === 1 ? 'envelope' : 'envelopes'}${heartbeat}`,
      label: 'ASK ready',
      tone: 'good'
    }
  }

  return {
    detail: `Read-only ASK status is blocked${status.error_type ? `: ${status.error_type}` : ''}`,
    label: 'ASK blocked',
    tone: 'warn'
  }
}
