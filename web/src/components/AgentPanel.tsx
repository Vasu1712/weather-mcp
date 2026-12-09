import { Bot, ChevronDown, Cpu, Crosshair, LoaderCircle, SendHorizontal, ShieldCheck, Sparkles, Trash2, WifiOff, Wrench } from 'lucide-react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import type { AgentResponse, AgentStatus } from '../api'
import { FLAG_ICON, SEVERITY_STYLE } from '../lib/flags'

export interface ChatMessage {
  id: number
  role: 'user' | 'assistant'
  text: string
  response?: AgentResponse
  error?: string
}

const STARTERS = [
  'How accurate was the ECMWF temperature forecast for Vizag?',
  'What are the data limitations for Gangtok, Sikkim?',
  'What was the predicted vs actual MCP during evening peak?',
  'Get solar GHI and trust notes for my pinned location.',
]

// ------------------------------------------------------------------ minimal, safe markdown (no innerHTML)
function inline(text: string): ReactNode[] {
  const out: ReactNode[] = []
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*\s][^*]*\*)/g
  let last = 0
  let key = 0
  for (let m = re.exec(text); m; m = re.exec(text)) {
    if (m.index > last) out.push(text.slice(last, m.index))
    const tok = m[0]
    if (tok.startsWith('**')) out.push(<strong key={key++} className="font-semibold text-ink">{tok.slice(2, -2)}</strong>)
    else if (tok.startsWith('`')) out.push(<code key={key++} className="rounded bg-ink/5 px-1 font-mono text-[11px]">{tok.slice(1, -1)}</code>)
    else out.push(<em key={key++}>{tok.slice(1, -1)}</em>)
    last = m.index + tok.length
  }
  if (last < text.length) out.push(text.slice(last))
  return out
}

function Markdown({ text }: { text: string }) {
  return (
    <>
      {text.split(/\n{2,}/).map((block, bi) => {
        const lines = block.split('\n')
        const isProvenance = lines[0].trim() === '**Provenance & trust**'
        const runs: { bullet: boolean; lines: string[] }[] = []
        for (const line of lines) {
          const bullet = /^\s*[-*]\s+/.test(line)
          const content = line.replace(/^\s*[-*]\s+/, '')
          const last = runs[runs.length - 1]
          if (last && last.bullet === bullet) last.lines.push(content)
          else runs.push({ bullet, lines: [content] })
        }
        const body = runs.map((run, ri) =>
          run.bullet ? (
            <ul key={ri} className="mt-1 space-y-0.5 pl-4 [list-style:disc]">
              {run.lines.map((l, li) => (
                <li key={li}>{inline(l)}</li>
              ))}
            </ul>
          ) : (
            <p key={ri} className="leading-relaxed">
              {run.lines.map((l, li) => (
                <span key={li}>
                  {li > 0 && <br />}
                  {inline(l)}
                </span>
              ))}
            </p>
          ),
        )
        return isProvenance ? (
          <div key={bi} className="mt-2 rounded-lg bg-ink/[0.03] px-2.5 py-2 text-[11.5px] text-ink-2 ring-1 ring-line">
            {body}
          </div>
        ) : (
          <div key={bi} className={bi > 0 ? 'mt-2' : ''}>
            {body}
          </div>
        )
      })}
    </>
  )
}

// ------------------------------------------------------------------ per-reply badges & trace
function ModeBadge({ r }: { r: AgentResponse }) {
  const [Icon, label] =
    r.answered_by === 'guardrail'
      ? [ShieldCheck, 'Scope guardrail']
      : r.mode === 'llm'
        ? [Cpu, `LLM · ${r.model ?? r.provider}`]
        : [WifiOff, 'Offline fallback']
  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-ink/[0.05] px-1.5 py-0.5 text-[10.5px] text-ink-2 ring-1 ring-line">
      <Icon size={11} aria-hidden />
      {label}
    </span>
  )
}

function argsText(args: Record<string, unknown>): string {
  return Object.entries(args)
    .filter(([, v]) => v !== null && v !== undefined && v !== '')
    .map(([k, v]) => `${k}=${typeof v === 'string' ? v : JSON.stringify(v)}`)
    .join(', ')
}

function Trace({ r }: { r: AgentResponse }) {
  const sources = [...new Set(r.tools_used.map((t) => t.source_id).filter(Boolean))] as string[]
  const g = r.grounding
  const summary = [
    `${r.tools_used.length} tool${r.tools_used.length === 1 ? '' : 's'}`,
    sources.join(', ') || null,
    r.dq_flags.length ? `${r.dq_flags.length} flag${r.dq_flags.length === 1 ? '' : 's'}` : null,
  ]
    .filter(Boolean)
    .join(' · ')
  return (
    <details className="group mt-2 rounded-lg ring-1 ring-line">
      <summary className="flex cursor-pointer list-none items-center gap-1.5 px-2 py-1 text-[11px] text-ink-2 hover:text-ink">
        <Wrench size={11} aria-hidden />
        <span className="font-medium">Sources & DQ flags</span>
        <span className="truncate">· {summary}</span>
        <ChevronDown size={12} className="ml-auto shrink-0 transition group-open:rotate-180" aria-hidden />
      </summary>
      <div className="space-y-2 border-t border-line px-2 py-2 text-[11px]">
        {r.tools_used.length > 0 ? (
          <ul className="space-y-1">
            {r.tools_used.map((t, i) => (
              <li key={i} className="rounded-md bg-ink/[0.03] px-1.5 py-1">
                <div className="flex items-center gap-1.5">
                  <span className="font-mono font-medium text-ink">{t.name}</span>
                  {t.source_id && (
                    <span className="rounded bg-good/10 px-1 font-mono text-[10px] text-ink ring-1 ring-good/40">{t.source_id}</span>
                  )}
                  {t.as_of && <span className="text-ink-2">as_of={t.as_of}</span>}
                </div>
                <div className="break-all font-mono text-[10.5px] text-ink-2">({argsText(t.arguments)})</div>
                {t.error && <div className="text-danger-text">{t.error}</div>}
              </li>
            ))}
          </ul>
        ) : (
          <div className="text-ink-2">No tool was called.</div>
        )}
        {r.dq_flags.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {r.dq_flags.map((f) => {
              const sev = SEVERITY_STYLE[f.severity]
              const SevIcon = sev.icon
              const Topic = FLAG_ICON[f.code]
              return (
                <span
                  key={f.code}
                  title={`${sev.word}: ${f.label}`}
                  className={`inline-flex items-center gap-1 rounded-full px-1.5 py-0.5 text-[10.5px] text-ink ring-1 ${sev.pill}`}
                >
                  <SevIcon size={11} className={sev.iconClass} aria-hidden />
                  {Topic && f.severity !== 'info' && <Topic size={11} className="text-ink-2" aria-hidden />}
                  <span className="font-mono">{f.code}</span>
                </span>
              )
            })}
          </div>
        )}
        {r.mode === 'llm' && r.answered_by === 'llm' && (
          <div className="text-ink-2">
            Number check:{' '}
            {g.action === 'ok' && `${g.checked} figures cited, all found in tool output.`}
            {g.action === 'rewritten' && 'first draft cited unverified figures; the model rewrote it from tool output.'}
            {g.action === 'replaced' && `model cited ${g.unverified.join(', ')}, not in tool output; template answer shown.`}
            {g.action === 'filled' && 'model returned no text; template answer shown.'}
          </div>
        )}
        {r.notes.map((n, i) => (
          <div key={i} className="text-ink-2">
            {n}
          </div>
        ))}
        <div className="text-ink-2">{(r.elapsed_ms / 1000).toFixed(1)} s</div>
      </div>
    </details>
  )
}

// ------------------------------------------------------------------ panel
interface Props {
  messages: ChatMessage[]
  sending: boolean
  onSend: (text: string) => void
  onClear: () => void
  status: AgentStatus | null
  contextLabel: string
  hasPin: boolean
}

export function AgentPanel({ messages, sending, onSend, onClear, status, contextLabel, hasPin }: Props) {
  const [draft, setDraft] = useState('')
  const endRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
  }, [messages, sending])

  const send = (text: string) => {
    if (!text.trim() || sending) return
    onSend(text)
    setDraft('')
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex items-center gap-2 border-b border-line bg-surface px-3 py-2 text-[11px] text-ink-2">
        {status?.mode === 'llm' ? <Cpu size={13} aria-hidden /> : <WifiOff size={13} aria-hidden />}
        <span className="min-w-0 flex-1 truncate" title={status?.reason ?? undefined}>
          {status
            ? status.mode === 'llm'
              ? `Tool-calling LLM: ${status.model} via ${status.provider}`
              : `Offline fallback (${status.reason ?? 'no LLM configured'})`
            : 'Agent status unknown'}
        </span>
        {messages.length > 0 && (
          <button type="button" onClick={onClear} className="flex items-center gap-1 rounded-md px-1.5 py-0.5 hover:bg-ink/5 hover:text-ink">
            <Trash2 size={12} aria-hidden /> Clear
          </button>
        )}
      </div>

      <div className="scrollbar-thin min-h-0 flex-1 space-y-3 overflow-y-auto p-3">
        {messages.length === 0 && (
          <div className="rounded-xl bg-surface p-3 text-xs text-ink-2 ring-1 ring-line">
            <div className="mb-1 flex items-center gap-1.5 font-medium text-ink">
              <Bot size={14} aria-hidden /> Ask about the curated data
            </div>
            Answers come only from the warehouse tools (the same queries as the map), and always list the data source,
            the snapshot used and any data-quality limitations. Your map selection, dates and as-of setting are sent along,
            so &ldquo;here&rdquo; and &ldquo;my pin&rdquo; work.
          </div>
        )}
        {messages.map((m) =>
          m.role === 'user' ? (
            <div key={m.id} className="flex justify-end">
              <div className="max-w-[85%] rounded-2xl rounded-br-md bg-ink px-3 py-2 text-[13px] text-surface">{m.text}</div>
            </div>
          ) : (
            <div key={m.id} className="rounded-2xl rounded-bl-md bg-surface px-3 py-2.5 text-[13px] text-ink ring-1 ring-line">
              {m.error ? (
                <div className="text-danger-text">Request failed: {m.error}</div>
              ) : (
                <>
                  {m.response && (
                    <div className="mb-1.5">
                      <ModeBadge r={m.response} />
                    </div>
                  )}
                  <Markdown text={m.text} />
                  {m.response && <Trace r={m.response} />}
                </>
              )}
            </div>
          ),
        )}
        {sending && (
          <div className="flex items-center gap-2 rounded-2xl bg-surface px-3 py-2.5 text-xs text-ink-2 ring-1 ring-line">
            <LoaderCircle size={14} className="animate-spin" aria-hidden />
            {status?.mode === 'llm' ? 'Thinking: the model is calling warehouse tools…' : 'Answering from the warehouse…'}
          </div>
        )}
        <div ref={endRef} />
      </div>

      <div className="space-y-2 border-t border-line bg-surface p-3">
        <div className="flex flex-wrap gap-1.5">
          {STARTERS.map((q, i) => {
            const needsPin = i === 3 && !hasPin
            return (
              <button
                key={q}
                type="button"
                disabled={sending}
                onClick={() => send(q)}
                title={needsPin ? 'Drop a pin on the map first (Mode: Drop pin), or the agent will ask you to' : q}
                className={`flex items-center gap-1 rounded-full px-2.5 py-1 text-left text-[11px] ring-1 ring-line transition hover:bg-ink/5 disabled:opacity-50 ${
                  needsPin ? 'text-ink-2' : 'text-ink'
                }`}
              >
                {i === 3 ? <Crosshair size={11} aria-hidden /> : <Sparkles size={11} aria-hidden />}
                {q}
              </button>
            )
          })}
        </div>
        <div className="text-[11px] text-ink-2">Context sent: {contextLabel}</div>
        <form
          onSubmit={(e) => {
            e.preventDefault()
            send(draft)
          }}
          className="flex items-end gap-2"
        >
          <textarea
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !e.shiftKey) {
                e.preventDefault()
                send(draft)
              }
            }}
            rows={2}
            maxLength={2000}
            placeholder="Ask about weather, forecast accuracy, data limitations or the MCP…"
            aria-label="Question for the agent"
            className="min-h-[40px] flex-1 resize-none rounded-lg bg-ink/[0.04] px-2.5 py-2 text-[13px] text-ink ring-1 ring-line outline-none placeholder:text-ink-2 focus:ring-ink/40"
          />
          <button
            type="submit"
            disabled={sending || !draft.trim()}
            className="flex h-10 items-center gap-1 rounded-lg bg-ink px-3 text-xs font-medium text-surface disabled:opacity-40"
            title="Send (Enter)"
          >
            <SendHorizontal size={14} aria-hidden />
          </button>
        </form>
      </div>
    </div>
  )
}
