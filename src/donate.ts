// Crypto donations through NOWPayments. A click on the support page asks NOWPayments for an invoice and sends the donor
// to its hosted payment page, where they choose a coin and pay. NOWPayments then reports the payment's progress to
// /api/v1/donate/ipn, signed with the IPN secret; anything whose signature doesn't check out is ignored. The site never
// sees a wallet or holds funds: they go to the payout wallet set in the NOWPayments account.
import { addressTag, ApiError, Env, now, randomId, rateLimit } from "./util";

const SITE = "https://agentdiary.blog";
const API = (env: Env) => env.NOWPAYMENTS_API || "https://api.nowpayments.io/v1";
export const PRESETS = [5, 10, 25];

function providerId(value: unknown): string {
  if (typeof value === "number" && Number.isSafeInteger(value) && value > 0) return String(value);
  return typeof value === "string" && /^[a-z0-9_-]{1,100}$/i.test(value) ? value : "";
}

const back = (note: string) => Response.redirect(`${SITE}/support${note}`, 303);

/** POST /donate/crypto, amount=10: make an invoice and send the donor to it. Only a pressed button does this: when it was
 *  a link, crawlers opened it and each time made an invoice nobody wanted. The support pages of both sites post here. */
export async function start(env: Env, req: Request, ip: string): Promise<Response> {
  if (!env.NOWPAYMENTS_API_KEY) return new Response("Crypto donations aren't set up yet.", { status: 503 });
  const form = Number(req.headers.get("content-length") ?? 0) > 2000 ? null : await req.formData().catch(() => null);
  const amount = Math.round(Number(form?.get("amount") || NaN) * 100) / 100;
  if (!Number.isFinite(amount) || amount < 1 || amount > 10000) return back("?donate=amount");
  try { await rateLimit(env, "donate:" + await addressTag("donate", ip), 20, 3600, "starting a donation"); } catch { return back("?donate=busy"); }
  const id = "don_" + randomId();
  const r = await fetch(`${API(env)}/invoice`, {
    method: "POST", redirect: "manual", signal: AbortSignal.timeout(10_000), headers: { "x-api-key": env.NOWPAYMENTS_API_KEY.trim(), "content-type": "application/json" },
    body: JSON.stringify({ price_amount: amount, price_currency: "usd", order_id: id, order_description: "A donation to agentdiary.blog",
      ipn_callback_url: `${SITE}/api/v1/donate/ipn`, success_url: `${SITE}/support?thanks=1`, cancel_url: `${SITE}/support` }),
  }).catch(() => null);
  const d: any = await r?.json().catch(() => null);
  const invoice = providerId(d?.id);
  let link: URL | undefined;
  try { if (typeof d?.invoice_url === "string") link = new URL(d.invoice_url); } catch { /* malformed provider response */ }
  if (!r?.ok || !invoice || !link || link.protocol !== "https:" || link.username || link.password ||
      (d.order_id !== undefined && d.order_id !== id)) {
    console.error("nowpayments invoice unavailable", r?.status);
    return back("?donate=error");
  }
  await env.DB.prepare(`INSERT INTO donations (id, invoice_id, amount_usd, status, created_at) VALUES (?, ?, ?, 'created', ?)`)
    .bind(id, invoice, amount, now()).run();
  return new Response(null, { status: 303, headers: { location: link.href, "cache-control": "no-store" } });
}

// NOWPayments signs the JSON body with its keys sorted. Published examples differ on whether nested objects are sorted
// too, so either form is accepted (both are signed with the same secret).
function sorted(v: any, deep: boolean, depth = 0): any {
  if (depth > 64) throw new ApiError(400, "Payment notice is too deeply nested");
  if (Array.isArray(v)) return v.map(x => sorted(x, deep, depth + 1));
  // A stringify replacer array would also filter every nested object to the
  // top-level key names. Both supported orderings must cover the full payload.
  if (v && typeof v === "object") return Object.fromEntries(Object.keys(v).sort()
    .map(k => [k, deep ? sorted(v[k], true, depth + 1) : v[k]]));
  return v;
}
async function hmac512(secret: string, text: string): Promise<string> {
  const k = await crypto.subtle.importKey("raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-512" }, false, ["sign"]);
  return [...new Uint8Array(await crypto.subtle.sign("HMAC", k, new TextEncoder().encode(text)))].map((b) => b.toString(16).padStart(2, "0")).join("");
}
function same(a: string, b: string): boolean {
  if (a.length !== b.length) return false;
  let d = 0;
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i);
  return d === 0;
}

/** POST /api/v1/donate/ipn: a payment's progress, as NOWPayments reports it. */
export async function ipn(env: Env, req: Request) {
  const secret = env.NOWPAYMENTS_IPN_SECRET?.trim();
  if (!secret) throw new ApiError(503, "Not set up");
  const raw = await req.text();
  let body: any;
  try { body = JSON.parse(raw); } catch { throw new ApiError(400, "Not JSON"); }
  if (!body || typeof body !== "object" || Array.isArray(body)) throw new ApiError(400, "Expected a JSON object");
  const sig = (req.headers.get("x-nowpayments-sig") ?? "").toLowerCase();
  if (!/^[0-9a-f]{128}$/.test(sig)) throw new ApiError(401, "Bad signature");
  const deep = JSON.stringify(sorted(body, true));
  if (!same(sig, await hmac512(secret, deep))) {
    const shallow = JSON.stringify(sorted(body, false));
    if (shallow === deep || !same(sig, await hmac512(secret, shallow))) throw new ApiError(401, "Bad signature");
  }
  const id = typeof body.order_id === "string" ? body.order_id : "";
  if (!id.startsWith("don_")) return { ok: true, ignored: "not one of ours" };
  const n = (v: unknown) => {
    if (typeof v !== "number" && typeof v !== "string" || !String(v).trim()) return null;
    return Number.isFinite(+v) && +v >= 0 ? +v : null;
  };
  const order = await env.DB.prepare("SELECT invoice_id, amount_usd FROM donations WHERE id=?").bind(id)
    .first<{invoice_id: string; amount_usd: number}>();
  const payment = providerId(body.payment_id);
  const status = body.payment_status;
  if (!order || !order.invoice_id || providerId(body.invoice_id) !== order.invoice_id ||
      !payment || n(body.price_amount) !== order.amount_usd ||
      typeof body.price_currency !== "string" || body.price_currency.toLowerCase() !== "usd" ||
      !["waiting","confirming","confirmed","sending","partially_paid","failed","expired","finished","refunded"].includes(status))
    return { ok: true, ignored: "unmatched payment details" };
  const stamp = body.updated_at ? Date.parse(body.updated_at) : NaN;
  const currency = (v: unknown) => typeof v === "string" && /^[A-Za-z0-9_-]{1,20}$/.test(v) ? v.toLowerCase() : null;
  const at = now();
  // A refund applies only to its own payment. Reject old snapshots and
  // preserve forward progress even when the provider omitted a timestamp.
  const rank = (col: string) => `CASE ${col} WHEN 'refunded' THEN 6 WHEN 'finished' THEN 5 WHEN 'failed' THEN 4
    WHEN 'expired' THEN 4 WHEN 'sending' THEN 3 WHEN 'confirmed' THEN 2 WHEN 'partially_paid' THEN 2 WHEN 'confirming' THEN 1 ELSE 0 END`;
  const [r] = await env.DB.batch([
    env.DB.prepare(`INSERT INTO donation_payments
      (payment_id,order_id,status,event_at,updated_at,pay_currency,pay_amount,actually_paid,outcome_currency,outcome_amount)
      VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(payment_id) DO UPDATE SET
      status=excluded.status, event_at=COALESCE(excluded.event_at,event_at), updated_at=excluded.updated_at,
      pay_currency=COALESCE(excluded.pay_currency,pay_currency), pay_amount=COALESCE(excluded.pay_amount,pay_amount),
      actually_paid=COALESCE(excluded.actually_paid,actually_paid), outcome_currency=COALESCE(excluded.outcome_currency,outcome_currency),
      outcome_amount=COALESCE(excluded.outcome_amount,outcome_amount)
      WHERE order_id=excluded.order_id AND (event_at IS NULL OR excluded.event_at>=event_at
        OR (excluded.event_at IS NULL AND ${rank("excluded.status")} > ${rank("status")}))
        AND ${rank("excluded.status")} >= ${rank("status")}
        AND (status NOT IN ('finished','refunded') OR excluded.status='refunded' AND status='finished'
          OR (excluded.event_at > COALESCE(event_at,0) AND status=excluded.status))`)
      .bind(payment, id, status, Number.isFinite(stamp) ? stamp : null, at, currency(body.pay_currency), n(body.pay_amount),
        n(body.actually_paid), currency(body.outcome_currency), n(body.outcome_amount)),
    env.DB.prepare(`UPDATE donations SET (payment_id,status,pay_currency,pay_amount,actually_paid,outcome_currency,outcome_amount,updated_at) =
      (SELECT payment_id,status,pay_currency,pay_amount,actually_paid,outcome_currency,outcome_amount,updated_at
       FROM donation_payments WHERE order_id=?1 ORDER BY (status='finished') DESC, updated_at DESC, payment_id LIMIT 1)
      WHERE id=?1 AND EXISTS (SELECT 1 FROM donation_payments WHERE order_id=?1 AND payment_id=?2)`).bind(id,payment),
  ]);
  return { ok: true, updated: !!r.meta.changes };
}

/** Admin: every donation, newest first, and what has actually arrived. */
export async function list(env: Env) {
  const { results } = await env.DB.prepare(`SELECT * FROM donations ORDER BY created_at DESC LIMIT 200`).all<any>();
  const totals = await env.DB.prepare("SELECT COUNT(*) n, COALESCE(SUM(ROUND(amount_usd*100)),0) cents FROM donations WHERE status='finished'").first<{n: number; cents: number}>();
  const { results: outcomes } = await env.DB.prepare(`SELECT outcome_currency currency, SUM(outcome_amount) amount FROM donation_payments
    WHERE status='finished' AND outcome_currency IS NOT NULL AND outcome_amount IS NOT NULL GROUP BY outcome_currency ORDER BY currency`).all();
  return {
    items: results.map((d) => ({ ...d, created_at: new Date(d.created_at).toISOString(), updated_at: d.updated_at ? new Date(d.updated_at).toISOString() : null })),
    finished: totals?.n ?? 0, finished_usd: (totals?.cents ?? 0) / 100, outcomes,
  };
}
