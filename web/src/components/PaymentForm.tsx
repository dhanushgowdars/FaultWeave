import { CreditCard, Landmark, RefreshCw, Smartphone } from "lucide-react";

import { EXAMPLES, MAX_RUPEES, SENDER_ACCOUNT, type PaymentDetails } from "../lib/paymentDetails";

const CHANNELS = [
  ["UPI", "UPI", Smartphone],
  ["DEBIT_CARD", "Debit card", CreditCard],
  ["NET_BANKING", "Net banking", Landmark],
] as const;

export function PaymentForm({ value, disabled, onChange }: { value: PaymentDetails; disabled: boolean; onChange: (value: PaymentDetails) => void }) {
  const set = (change: Partial<PaymentDetails>) => onChange({ ...value, ...change });
  const nextExample = () => {
    const index = EXAMPLES.findIndex((item) => item.recipient_name === value.recipient_name);
    onChange(EXAMPLES[(index + 1) % EXAMPLES.length]);
  };
  return (
    <section className="card payment-form">
      <div className="card-header">
        <div><h2>1. Payment details</h2><p>A real payment inside this simulated bank.</p></div>
        <button type="button" className="button secondary compact" onClick={nextExample} disabled={disabled}><RefreshCw size={14} />Change example</button>
      </div>
      <fieldset disabled={disabled}>
        <div className="form-pairs">
          <label>Sender name<input value={value.sender_name} onChange={(event) => set({ sender_name: event.target.value })} required minLength={2} maxLength={80} /></label>
          <label>Sender account<input value={SENDER_ACCOUNT} readOnly tabIndex={-1} className="fixed" /></label>
          <label>Recipient name<input value={value.recipient_name} onChange={(event) => set({ recipient_name: event.target.value })} required minLength={2} maxLength={80} /></label>
          <label>Recipient account<input value="New account for every run" readOnly tabIndex={-1} className="fixed" /></label>
          <label>Amount (₹)<input className="amount" type="number" min="1" max={MAX_RUPEES} step="0.01" value={value.amount} onChange={(event) => set({ amount: event.target.value })} required /></label>
          <label>Purpose<input value={value.purpose} onChange={(event) => set({ purpose: event.target.value })} required minLength={2} maxLength={120} /></label>
        </div>
        <div className="channels" role="group" aria-label="Payment channel">
          {CHANNELS.map(([channel, label, Icon]) => (
            <button type="button" key={channel} aria-pressed={value.channel === channel} className={value.channel === channel ? "chosen" : ""} onClick={() => set({ channel })}><Icon size={17} />{label}</button>
          ))}
        </div>
        <p className="small-note">The channel is only a label. No real UPI, card or bank network is used.</p>
      </fieldset>
    </section>
  );
}
