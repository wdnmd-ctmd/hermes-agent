import { describe, expect, it } from 'vitest'

import { describeAskStatus } from './ask-status'

describe('describeAskStatus', () => {
  it('labels missing explicit journal config as not configured', () => {
    expect(
      describeAskStatus({
        configured: false,
        explicit_journal_path_required: true,
        no_gateway_wiring: true,
        no_global_runtime_switch: true,
        no_live_tool_dispatch: true,
        no_model_tools_wiring: true,
        no_run_agent_wiring: true,
        no_service_restart: true,
        raw_payload_omitted: true,
        status: 'not_configured'
      })
    ).toEqual({
      detail: 'Set ASK_LOCAL_RUNTIME_JOURNAL_PATH to inspect an explicit local journal.',
      label: 'ASK not configured',
      tone: 'muted'
    })
  })

  it('summarizes ready ASK state with counts without exposing raw payloads', () => {
    expect(
      describeAskStatus({
        configured: true,
        explicit_journal_path_required: true,
        heartbeat_pid: 654,
        heartbeat_status: 'running',
        journal_count: 2,
        journal_hash: 'journal-hash',
        journal_path: '/tmp/ask/journal.jsonl',
        no_gateway_wiring: true,
        no_global_runtime_switch: true,
        no_live_tool_dispatch: true,
        no_model_tools_wiring: true,
        no_run_agent_wiring: true,
        no_service_restart: true,
        raw_payload_omitted: true,
        state_hash: 'state-hash',
        status: 'ready'
      })
    ).toEqual({
      detail: '2 envelopes · heartbeat running (pid 654)',
      label: 'ASK ready',
      tone: 'good'
    })
  })

  it('fails closed for blocked ASK state', () => {
    expect(
      describeAskStatus({
        configured: true,
        error_type: 'PrimaryStateStoreError',
        explicit_journal_path_required: true,
        no_gateway_wiring: true,
        no_global_runtime_switch: true,
        no_live_tool_dispatch: true,
        no_model_tools_wiring: true,
        no_run_agent_wiring: true,
        no_service_restart: true,
        raw_payload_omitted: true,
        status: 'blocked'
      })
    ).toEqual({
      detail: 'Read-only ASK status is blocked: PrimaryStateStoreError',
      label: 'ASK blocked',
      tone: 'warn'
    })
  })
})
