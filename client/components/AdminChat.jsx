'use client';
import React, { useEffect, useRef, useState } from "react";

const BTN_PRIMARY =
  "inline-flex items-center justify-center rounded-[2px] bg-accent px-5 py-2.5 font-sans text-[11px] font-medium uppercase tracking-[0.18em] text-paper transition-colors hover:bg-accent-2 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent disabled:pointer-events-none disabled:opacity-50";

const BTN_TEXT =
  "font-sans text-[11px] font-medium uppercase tracking-[0.16em] text-ink-3 underline-offset-4 hover:text-ink hover:underline disabled:pointer-events-none disabled:opacity-50";

const BTN_OPTION =
  "rounded-[2px] border border-rule-2 bg-surface px-3 py-2 text-left font-sans text-[13px] text-ink-2 transition-colors hover:border-accent hover:text-accent disabled:pointer-events-none disabled:opacity-50";

const DETAILS =
  "mt-2 rounded-[2px] border border-rule bg-paper/60 px-3 py-2";

const SUMMARY =
  "cursor-pointer font-sans text-[11px] font-medium uppercase tracking-[0.14em] text-ink-3 hover:text-ink";

// Keep at most this many previous messages in the request history.
const MAX_HISTORY = 10;

function Eyebrow({ children, className = "" }) {
  return (
    <span className={`font-sans text-[10.5px] font-medium uppercase tracking-[0.2em] text-ink-3 ${className}`}>
      {children}
    </span>
  );
}

const SUGGESTIONS = [
  "What is the average CGPA per college in the 2023 batch?",
  "Compare the average CGPA of BPIT and MAIT in the 2023 batch",
  "Which 5 subjects had the lowest pass rate in the 2023 batch?",
  "Top 3 students by SGPA in semester 3 of the 2023 batch",
];

const STATUS_LABELS = {
  ok: "Assistant",
  ask: "Needs your answer",
  not_found: "Not found",
  not_available: "Not in the data",
  no_data: "No data",
  refused: "Can't help with that",
  off_topic: "Can't help with that",
  failed: "Couldn't answer",
  failed_check: "Couldn't answer",
  rate_limited: "Couldn't answer",
  help: "Assistant",
};

function statusLabel(status) {
  return STATUS_LABELS[status] ?? "Assistant";
}

function ResultTable({ table }) {
  const columns = table?.columns ?? [];
  const rows = table?.rows ?? [];
  return (
    <div className="mt-1 max-h-80 overflow-auto rounded-[2px] border border-rule">
      <table className="w-full border-collapse bg-surface">
        <thead className="sticky top-0 bg-surface">
          <tr>
            {columns.map((c, j) => (
              <th
                key={j}
                scope="col"
                className="border-b border-rule px-2 py-1.5 text-left font-sans text-[10px] font-semibold uppercase tracking-[0.1em] text-ink-3"
              >
                {c}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={i} className="border-b border-rule/60 last:border-b-0">
              {columns.map((_, j) => (
                <td key={j} className="px-2 py-1 font-mono text-[11.5px] text-ink-2">
                  {r[j] == null || r[j] === "" ? "—" : String(r[j])}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function AssistantMessage({ m, optionsActive, onOption }) {
  const hasTable = m.table?.columns?.length > 0;
  return (
    <div className="max-w-full sm:max-w-[92%]">
      <div className="flex flex-wrap items-baseline gap-x-2">
        <Eyebrow>{m.error ? "Couldn't answer" : statusLabel(m.status)}</Eyebrow>
        {m.fromCache && (
          <span className="rounded-[2px] border border-rule-2 px-1.5 py-px font-sans text-[9.5px] font-medium uppercase tracking-[0.14em] text-ink-3">
            cached
          </span>
        )}
      </div>

      {m.interpreted && (
        <p className="mt-1 font-sans text-[12px] text-ink-3">
          Interpreted as: <span className="text-ink-2">{m.interpreted}</span>
        </p>
      )}

      <div
        className={`mt-1 rounded-[3px] border bg-surface px-4 py-3 font-sans text-[13.5px] leading-relaxed ${
          m.error ? "border-fail/40 text-fail" : "border-rule-2 text-ink"
        }`}
      >
        {hasTable ? (
          <>
            <ResultTable table={m.table} />
            <p className="mt-1.5 font-sans text-[11px] text-ink-3">
              {m.table.rows?.length ?? 0} row{m.table.rows?.length === 1 ? "" : "s"}
            </p>
          </>
        ) : (
          <div className="whitespace-pre-wrap">{m.content || "—"}</div>
        )}

        {m.warnings?.length > 0 && (
          <div className="mt-3 border-t border-rule pt-2">
            {m.warnings.map((w, j) => (
              <p key={j} className="font-sans text-[12px] leading-relaxed text-ink-2">
                <span className="mr-1.5 font-medium uppercase tracking-[0.14em] text-[10px] text-ink-3">Note</span>
                {w}
              </p>
            ))}
          </div>
        )}
      </div>

      {m.status === "ask" && m.options?.length > 0 && (
        <div className="mt-2 flex flex-col items-start gap-2 sm:flex-row sm:flex-wrap">
          {m.options.map((o) => (
            <button
              key={o}
              type="button"
              disabled={!optionsActive}
              onClick={() => onOption(o)}
              className={BTN_OPTION}
            >
              {o}
            </button>
          ))}
        </div>
      )}

      {m.sql && (
        <details className={DETAILS}>
          <summary className={SUMMARY}>SQL query</summary>
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap font-mono text-[11.5px] leading-relaxed text-ink-2">
            {m.sql}
          </pre>
        </details>
      )}

      {m.trace?.length > 0 && (
        <details className={DETAILS}>
          <summary className={SUMMARY}>How it was handled</summary>
          <ol className="mt-2 list-decimal space-y-1 pl-5 font-sans text-[12px] leading-relaxed text-ink-2">
            {m.trace.map((t, j) => (
              <li key={j}>{t}</li>
            ))}
          </ol>
        </details>
      )}
    </div>
  );
}

export default function AdminChat({ onBack }) {
  // Message shapes:
  //   user:      {role, content, failed?}
  //   assistant: {role, content, historyContent, status, table, options, warnings,
  //               interpreted, sql, fromCache, trace, error?}
  const [messages, setMessages] = useState([]);
  const [convState, setConvState] = useState(null); // opaque backend token
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const endRef = useRef(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages, busy]);

  function buildHistory() {
    // Assistant turns are sent as the backend's `history_entry`, not the
    // displayed answer. Failed exchanges (connection errors) are left out.
    return messages
      .filter((m) => (m.role === "user" ? !m.failed : !m.error && m.historyContent != null))
      .map((m) => ({ role: m.role, content: m.role === "user" ? m.content : m.historyContent }))
      .slice(-MAX_HISTORY);
  }

  function newConversation() {
    if (busy) return;
    setMessages([]);
    setConvState(null);
    setInput("");
  }

  async function ask(question) {
    const q = question.trim();
    if (!q || busy) return;
    setInput("");
    const history = buildHistory();
    setMessages((ms) => [...ms, { role: "user", content: q }]);
    setBusy(true);
    try {
      const res = await fetch("/api/admin/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ question: q, history, state: convState }),
      });
      if (res.status === 401) {
        window.location.assign("/admin/login");
        return;
      }
      let data;
      try {
        data = await res.json();
      } catch {
        // Non-JSON body — e.g. a proxy/connection failure (server restarted,
        // network blip) rather than an application error.
        throw new Error("Lost connection to the server while answering — please try again.");
      }
      if (!res.ok) throw new Error(data.error || "The assistant is unavailable.");
      setConvState(data.state ?? null);
      setMessages((ms) => [
        ...ms,
        {
          role: "assistant",
          content: data.answer ?? "",
          historyContent: data.history_entry ?? data.answer ?? "",
          status: data.status,
          table: data.table ?? null,
          options: data.options ?? [],
          warnings: data.warnings ?? [],
          interpreted: data.interpreted ?? null,
          sql: data.sql ?? null,
          fromCache: !!data.from_cache,
          trace: data.trace ?? [],
        },
      ]);
    } catch (e) {
      setMessages((ms) => {
        const next = [...ms];
        const last = next[next.length - 1];
        if (last?.role === "user") next[next.length - 1] = { ...last, failed: true };
        return [...next, { role: "assistant", content: `⚠ ${e.message}`, error: true }];
      });
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="flex h-dvh flex-col bg-paper text-ink">
      <div className="mx-auto flex h-full w-full max-w-[64rem] flex-col px-6 py-6 sm:px-10">
        {(onBack || messages.length > 0) && (
          <div className="mb-3 flex shrink-0 items-center justify-between gap-4">
            {onBack ? (
              <button type="button" onClick={onBack} className={BTN_TEXT}>
                ← Console
              </button>
            ) : (
              <span />
            )}
            {messages.length > 0 && (
              <button type="button" onClick={newConversation} disabled={busy} className={BTN_TEXT}>
                New conversation
              </button>
            )}
          </div>
        )}
        <header className="shrink-0">
          <Eyebrow>Examination Office · Administration</Eyebrow>
          <h1 className="mt-2 font-display text-[1.6rem] leading-[1.15] text-ink">
            Natural Language SQL Academic Assistant
          </h1>
          <p className="mt-1.5 font-sans text-sm text-ink-2">
            Ask questions about the published results in plain English. The assistant checks
            what it understood against the data, runs one read-only query, and shows the query
            and how it handled your question.
          </p>
          <div className="mt-3 h-px w-full bg-accent" />
          <div className="mt-[3px] h-px w-full bg-rule-2" />
        </header>

        {/* ── conversation ─────────────────────────────────────── */}
        <div className="mt-4 min-h-0 flex-1 overflow-y-auto pr-1 [scrollbar-width:thin]">
          {messages.length === 0 && (
            <div className="mt-8">
              <Eyebrow>Try asking</Eyebrow>
              <div className="mt-3 flex flex-col items-start gap-2">
                {SUGGESTIONS.map((s) => (
                  <button key={s} type="button" onClick={() => ask(s)} className={BTN_OPTION}>
                    {s}
                  </button>
                ))}
              </div>
            </div>
          )}
          {messages.map((m, i) => (
            <div key={i} className={`mt-4 ${m.role === "user" ? "flex justify-end" : ""}`}>
              {m.role === "user" ? (
                <div className="max-w-[92%] whitespace-pre-wrap rounded-[3px] bg-accent px-4 py-2.5 font-sans text-[13.5px] leading-relaxed text-paper sm:max-w-[85%]">
                  {m.content}
                </div>
              ) : (
                <AssistantMessage
                  m={m}
                  optionsActive={!busy && i === messages.length - 1}
                  onOption={ask}
                />
              )}
            </div>
          ))}
          {busy && (
            <p className="mt-4 font-sans text-[12.5px] text-ink-3" role="status">
              Working on it<span className="animate-pulse">…</span>
            </p>
          )}
          <div ref={endRef} />
        </div>

        {/* ── input ───────────────────────────────────────────── */}
        <form
          className="mt-4 flex shrink-0 items-stretch gap-3 border-t border-rule pt-4"
          onSubmit={(e) => { e.preventDefault(); ask(input); }}
        >
          <input
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder="e.g. Pass percentage per student of the 2023 batch in semester 2"
            aria-label="Your question"
            className="w-full rounded-[2px] border border-rule-2 bg-surface px-3 py-2.5 font-sans text-base text-ink outline-none transition-colors placeholder:text-ink-3/60 focus:border-accent sm:text-[13.5px]"
            disabled={busy}
          />
          <button type="submit" disabled={busy || !input.trim()} className={BTN_PRIMARY}>
            Ask
          </button>
        </form>
      </div>
    </main>
  );
}
