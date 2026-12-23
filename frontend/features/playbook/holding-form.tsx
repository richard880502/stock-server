"use client";

import { type FormEvent, useState } from "react";
import { deletePlaybookHolding, type HoldingInput, type HoldingVerdict, savePlaybookHolding } from "@/lib/api/playbook";
import { useSession } from "@/lib/api/session";
import { formatPrice, formatSigned, today } from "@/lib/format";
import { HoldingTag } from "./status-tag";

export const HOLDING_NEEDS_LOGIN = "登入後可追蹤自己的股票。";

/** The form's text as a request, or why it cannot be one. An unreadable cost is never dropped. */
export function parseHolding(entryDate: string, cost: string): { input: HoldingInput } | { error: string } {
  if (!entryDate) return { error: "請填買進日" };
  const text = cost.trim().replaceAll(",", "");
  if (!text) return { input: { entry_date: entryDate, cost_price: null } };
  const price = /^\d+(\.\d+)?$/.test(text) ? Number(text) : 0;
  if (!(price > 0)) return { error: "成本要是大於 0 的數字" };
  return { input: { entry_date: entryDate, cost_price: price } };
}

/**
 * "我有持有": the purchase date (and optionally the cost) turn the card into hold / watch / exit
 * advice. Holdings are stored per Google account.
 */
export function HoldingForm({
  symbol,
  holding,
  onChanged,
}: {
  symbol: string;
  holding: HoldingVerdict | null;
  /** Called after a save or a delete, to fetch the verdict again. */
  onChanged: () => void;
}) {
  const { user } = useSession();
  const [editing, setEditing] = useState(false);
  const [entryDate, setEntryDate] = useState(holding?.entry_date ?? "");
  const [cost, setCost] = useState(holding?.cost_price?.toString() ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (action: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await action();
      setEditing(false);
      onChanged();
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : "儲存失敗，請再試一次");
    } finally {
      setBusy(false);
    }
  };

  const submit = (event: FormEvent) => {
    event.preventDefault();
    const parsed = parseHolding(entryDate, cost);
    if ("error" in parsed) return setError(parsed.error);
    void run(() => savePlaybookHolding(symbol, parsed.input));
  };

  const remove = () =>
    void run(async () => {
      await deletePlaybookHolding(symbol);
      setEntryDate("");
      setCost("");
    });

  const form = (
    <form className="pb-form" onSubmit={submit} noValidate>
      <label>
        <span className="field-label">買進日（必填）</span>
        <input
          className="input"
          type="date"
          required
          max={today()}
          value={entryDate}
          onChange={(event) => setEntryDate(event.target.value)}
        />
      </label>
      <label>
        <span className="field-label">成本（選填）</span>
        <input
          className="input"
          type="text"
          inputMode="decimal"
          autoComplete="off"
          value={cost}
          onChange={(event) => setCost(event.target.value)}
        />
      </label>
      <button type="submit" className="button primary" disabled={busy}>
        {busy ? "儲存中…" : "儲存"}
      </button>
    </form>
  );

  return (
    <section className="pb-section" aria-label="我有持有">
      <h3>我有持有</h3>
      {holding && (
        <>
          <div className="pb-item-head">
            <HoldingTag status={holding.status} />
            <strong>{holding.headline}</strong>
          </div>
          <p className="note num">
            買進日 {holding.entry_date}
            {holding.cost_price !== null && `｜成本 ${formatPrice(holding.cost_price)} 元`}
            {holding.pnl_pct !== null && `｜帳面 ${formatSigned(holding.pnl_pct)}%`}
          </p>
          {holding.triggered.map((item) => (
            <p key={item.key} className="pb-triggered">
              {item.trigger_date} {item.label}：{item.text}
            </p>
          ))}
          {holding.note && <p className="note">{holding.note}</p>}
        </>
      )}
      {!user ? (
        <p className="note">{HOLDING_NEEDS_LOGIN}</p>
      ) : holding ? (
        <>
          <div className="pb-actions">
            <button type="button" className="button small" aria-expanded={editing} onClick={() => setEditing(!editing)}>
              修改
            </button>
            <button type="button" className="button small" disabled={busy} onClick={remove}>
              已賣出
            </button>
          </div>
          {editing && form}
        </>
      ) : (
        <>
          <p className="note">填了買進日，這裡改看續抱或出場條件。</p>
          {form}
        </>
      )}
      {error && (
        <p className="inline-error" role="alert">
          {error}
        </p>
      )}
    </section>
  );
}
