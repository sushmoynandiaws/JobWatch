import { useEffect, useState, type FormEvent } from "react";
import {
  ArrowRight,
  ArrowUpRight,
  Check,
  CirclePlus,
  Megaphone,
  RefreshCw,
} from "lucide-react";
import {
  api,
  ApiError,
  datetime,
  type AdSlot,
  type AdPosition,
  type Translate,
} from "./api";
import "./sponsors.css";
import { adEvent, pendingView, useImpression } from "./traffic";

type ManagedSlot = AdSlot & { version: number; expired: boolean };
type Proposal = Required<
  Pick<AdSlot, "position" | "brand" | "url" | "message" | "price">
> & { id: number; contact: string; created: number };
type Traffic = { visitors: number; views: number; first: number | null };
type Campaign = {
  id: string;
  position: AdPosition;
  brand: string;
  message: string;
  created: number;
  impressions: number;
  clicks: number;
};
type Board = {
  slots: ManagedSlot[];
  requests: Proposal[];
  traffic: Traffic;
  campaigns: Campaign[];
};
const placement = (position: AdPosition, t: Translate) =>
  ({
    banner: t("সার্চের নিচে", "Below search"),
    inline: t("তৃতীয় চাকরির পরে", "After the third job"),
    left: t("বাঁ পাশের কার্ড", "Left sidebar"),
    right: t("ডান পাশের কার্ড", "Right sidebar"),
  })[position];
const pricing = (price: number | null, t: Translate) =>
  price == null
    ? t("আলোচনা সাপেক্ষ", "On request")
    : "৳" + price.toLocaleString(t("bn-BD", "en-BD")) + t(" / মাস", " / month");
function statusName(slot: ManagedSlot, t: Translate) {
  if (slot.expired) return t("মেয়াদ শেষ", "Expired");
  return {
    open: t("খালি", "Available"),
    closed: t("বন্ধ", "Closed"),
    paused: t("বিরতিতে", "Paused"),
    live: t("প্রকাশিত", "Live"),
  }[slot.status];
}

export function Ad({
  slot,
  t,
  preview = false,
}: {
  slot?: AdSlot;
  t: Translate;
  preview?: boolean;
}) {
  const campaign =
    !preview && slot?.status === "live" ? slot.campaign : undefined;
  const ref = useImpression(campaign);
  if (!slot || (!preview && slot.status !== "live")) return null;
  const content = (
    <>
      <span className="ad-mark">
        {slot.logo ? (
          <img alt="" src={slot.logo} />
        ) : (
          slot.brand?.trim().slice(0, 1).toUpperCase() || <Megaphone />
        )}
      </span>
      <span className="ad-copy">
        <span className="ad-by">{t("বিজ্ঞাপন", "Sponsored")}</span>
        <strong>{slot.brand || t("প্রতিষ্ঠানের নাম", "Company name")}</strong>
        <span className="ad-line">
          {slot.message || t("বিজ্ঞাপনের লেখা", "Your message")}
        </span>
      </span>
      <ArrowUpRight className="ad-out" />
    </>
  );
  const className = "ad-creative ad-" + slot.position;
  return preview ? (
    <div className={className}>{content}</div>
  ) : (
    <a
      ref={ref}
      className={className}
      href={slot.url}
      onClick={(e) => {
        if (e.isTrusted) void adEvent(campaign, "click");
      }}
      onAuxClick={(e) => {
        if (e.isTrusted && e.button === 1) void adEvent(campaign, "click");
      }}
      target="_blank"
      rel="sponsored noopener noreferrer"
    >
      {content}
    </a>
  );
}

export function BookingButton({
  slots,
  t,
  onClick,
}: {
  slots: AdSlot[];
  t: Translate;
  onClick: () => void;
}) {
  if (!slots.some((s) => s.status === "open")) return null;
  return (
    <button className="ad-book" onClick={onClick} type="button">
      <span className="ad-invite">
        <CirclePlus />
      </span>
      <span>
        <strong>{t("এখানে বিজ্ঞাপন দিন", "Advertise here")}</strong>
        <small>
          {t("দাম ও খালি জায়গা দেখুন", "See prices and available spots")}
        </small>
      </span>
      <ArrowRight />
    </button>
  );
}

function CopyFields({
  data,
  change,
  t,
}: {
  data: AdSlot;
  change: (next: Partial<AdSlot>) => void;
  t: Translate;
}) {
  return (
    <>
      <label>
        {t("প্রতিষ্ঠানের নাম", "Company name")}
        <input
          required
          minLength={2}
          maxLength={55}
          value={data.brand || ""}
          onChange={(e) => change({ brand: e.target.value })}
        />
      </label>
      <label>
        {t("ওয়েবসাইট", "Website")}
        <input
          type="url"
          required
          pattern="https://.+"
          placeholder="https://example.com"
          maxLength={500}
          value={data.url || ""}
          onChange={(e) => change({ url: e.target.value })}
        />
      </label>
      <label>
        {t("বিজ্ঞাপনের লেখা", "Ad copy")}
        <textarea
          rows={2}
          required
          minLength={3}
          maxLength={120}
          value={data.message || ""}
          onChange={(e) => change({ message: e.target.value })}
        />
      </label>
    </>
  );
}

function Audience({ traffic, t }: { traffic?: Traffic | null; t: Translate }) {
  const locale = t("bn-BD", "en-BD");
  return (
    <div className="ad-audience" aria-live="polite">
      <div className="ad-period">{t("গত ৩০ দিন", "Last 30 days")}</div>
      <div className="ad-facts">
        <div>
          <strong>{traffic?.visitors.toLocaleString(locale) ?? "—"}</strong>
          <span>{t("ইউনিক ভিজিটর", "Unique visitors")}</span>
        </div>
        <div>
          <strong>{traffic?.views.toLocaleString(locale) ?? "—"}</strong>
          <span>{t("পেজ ভিউ", "Page views")}</span>
        </div>
      </div>
      <small>
        {traffic === undefined
          ? t("হিসাব আসছে…", "Loading traffic…")
          : traffic === null
            ? t("এখন হিসাব পাওয়া যাচ্ছে না", "Traffic unavailable")
            : traffic.first === null
              ? t("এখনও কোনো ভিজিট রেকর্ড হয়নি", "No visits recorded yet")
              : t(
                  "ব্রাউজার অনুযায়ী গণনা · প্রথম রেকর্ড ",
                  "Counted by browser · First visit in range ",
                ) +
                new Date(traffic.first * 1000).toLocaleDateString(locale, {
                  day: "numeric",
                  month: "short",
                  year: "numeric",
                  timeZone: "Asia/Dhaka",
                })}
      </small>
    </div>
  );
}

function Performance({
  board,
  t,
  refresh,
}: {
  board: Board;
  t: Translate;
  refresh: () => void;
}) {
  const locale = t("bn-BD", "en-BD");
  return (
    <section className="panel ad-manage ad-report">
      <div className="ad-heading">
        <h2>
          {t("বিজ্ঞাপনের ফলাফল · গত ৩০ দিন", "Ad performance · Last 30 days")}
        </h2>
        <button
          type="button"
          aria-label={t("হিসাব রিফ্রেশ", "Refresh analytics")}
          onClick={refresh}
        >
          <RefreshCw />
        </button>
      </div>
      <Audience traffic={board.traffic} t={t} />
      {!board.campaigns.length ? (
        <p>
          {t(
            "বিজ্ঞাপন যোগ করলে এখানে ইমপ্রেশন ও ক্লিক দেখা যাবে।",
            "Impressions and clicks will appear here when you add an ad.",
          )}
        </p>
      ) : (
        <>
          {board.campaigns.map((c) => {
            const slot = board.slots.find((s) => s.campaign === c.id);
            return (
              <div key={c.id} className="ad-result">
                <div className="ad-identity">
                  <strong>{c.brand}</strong>
                  <small>
                    {placement(c.position, t)} ·{" "}
                    {slot ? statusName(slot, t) : t("পুরোনো", "Archived")} ·{" "}
                    {datetime(c.created)}
                  </small>
                  <span>{c.message}</span>
                </div>
                <dl>
                  <div>
                    <dt>{t("ইমপ্রেশন", "Impressions")}</dt>
                    <dd>{c.impressions.toLocaleString(locale)}</dd>
                  </div>
                  <div>
                    <dt>{t("ক্লিক", "Clicks")}</dt>
                    <dd>{c.clicks.toLocaleString(locale)}</dd>
                  </div>
                  <div>
                    <dt title={t("ক্লিকের হার", "Click-through rate")}>CTR</dt>
                    <dd>
                      {c.impressions
                        ? (c.clicks / c.impressions).toLocaleString(locale, {
                            style: "percent",
                            maximumFractionDigits: 2,
                          })
                        : "—"}
                    </dd>
                  </div>
                </dl>
              </div>
            );
          })}
          <small>
            {t(
              "বিজ্ঞাপনের অন্তত ৫০% টানা ১ সেকেন্ড দেখা গেলে ইমপ্রেশন ধরা হয়। প্রতি পেজ ভিউতে প্রতিটি বিজ্ঞাপনের ইমপ্রেশন ও ক্লিক একবার করে গণনা হয়।",
              "An impression requires 50% visibility for one continuous second. Each ad counts at most one impression and one click per page view.",
            )}
          </small>
        </>
      )}
    </section>
  );
}

export function Booking({
  slots,
  t,
  refresh,
  close,
}: {
  slots: AdSlot[];
  t: Translate;
  refresh: () => Promise<unknown>;
  close: () => void;
}) {
  const available = slots.filter((s) => s.status === "open");
  const [traffic, setTraffic] = useState<Traffic | null>();
  useEffect(() => {
    void Promise.resolve(pendingView())
      .then(() => api<Traffic>("sponsorship/traffic"))
      .then(setTraffic)
      .catch(() => setTraffic(null));
  }, []);
  // Keep the quoted price stable across background job refreshes.
  const [selection, choose] = useState<AdSlot | undefined>(available[0]);
  const slot = available.find(
    (s) => s.position === selection?.position && s.price === selection.price,
  );
  const [draft, setDraft] = useState<Partial<AdSlot>>({});
  const [contact, setContact] = useState("");
  const [step, setStep] = useState<"choose" | "request" | "sent">("choose");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  async function submit(e: FormEvent) {
    e.preventDefault();
    if (!slot || busy) return;
    setBusy(true);
    setError("");
    try {
      await api("sponsorship/requests", "POST", {
        position: slot.position,
        price: slot.price,
        contact,
        ...draft,
      });
      setStep("sent");
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        choose(undefined);
        await refresh();
        return;
      }
      setError(
        err instanceof Error
          ? err.message
          : t("আবার চেষ্টা করুন", "Please try again"),
      );
    } finally {
      setBusy(false);
    }
  }
  if (step === "sent")
    return (
      <div className="stack">
        <span className="ad-invite">
          <Check />
        </span>
        <h2 id="modal-heading">{t("অনুরোধ জমা হয়েছে", "Request received")}</h2>
        <p>
          {t(
            "অ্যাডমিন বিজ্ঞাপনটি পর্যালোচনা করবেন। এখনো জায়গা বুক হয়নি বা কোনো টাকা কাটা হয়নি।",
            "An administrator will review your ad. No spot has been reserved and no payment was taken.",
          )}
        </p>
        <button className="primary" onClick={close}>
          {t("বন্ধ করুন", "Close")}
        </button>
      </div>
    );
  return (
    <div className="stack ad-booking">
      <h2 id="modal-heading">
        {t("JobWatch-এ বিজ্ঞাপন দিন", "Advertise on JobWatch")}
      </h2>
      {step === "choose" || !slot ? (
        <>
          <Audience traffic={traffic} t={t} />
          {!slot && (
            <p role="alert">
              {available.length
                ? t(
                    "দাম বা খালি জায়গা বদলেছে। আবার বাছুন। আপনার লেখা এই ফর্মেই আছে।",
                    "Prices or availability changed. Please choose again. Your draft is still here.",
                  )
                : t(
                    "এখন কোনো জায়গা খালি নেই।",
                    "No spots are currently available.",
                  )}
            </p>
          )}
          <fieldset className="ad-options">
            <legend>
              {t("বিজ্ঞাপনের জায়গা বাছুন", "Choose a placement")}
              <span>
                {available.length.toLocaleString(t("bn-BD", "en-BD"))}/
                {slots.length.toLocaleString(t("bn-BD", "en-BD"))}{" "}
                {t("খালি", "available")}
              </span>
            </legend>
            {slots.map((s) => (
              <label key={s.position}>
                <input
                  type="radio"
                  name="placement"
                  checked={s.position === slot?.position}
                  disabled={s.status !== "open"}
                  onChange={() => {
                    choose(s);
                    setStep("choose");
                    setError("");
                  }}
                />
                <span>{placement(s.position, t)}</span>
                <strong>
                  {s.status === "open"
                    ? pricing(s.price, t)
                    : t("খালি নেই", "Unavailable")}
                </strong>
              </label>
            ))}
          </fieldset>
          <small>
            {t(
              "পাশে জায়গা না থাকলে ডান কার্ডটি ৬ষ্ঠ আর বাঁ কার্ডটি ৯ম চাকরির পরে দেখানো হয়।",
              "When space is limited, the right card follows job 6 and the left card follows job 9.",
            )}
          </small>
          <button
            className="primary"
            disabled={!slot || busy}
            onClick={() => setStep("request")}
          >
            {t("বিজ্ঞাপনের তথ্য দিন", "Enter ad details")} <ArrowRight />
          </button>
        </>
      ) : (
        <form className="form" onSubmit={submit}>
          <button
            type="button"
            className="soft"
            onClick={() => setStep("choose")}
          >
            {placement(slot.position, t)} · {pricing(slot.price, t)} ·{" "}
            {t("বদলান", "Change")}
          </button>
          <CopyFields
            t={t}
            data={{ ...slot, ...draft }}
            change={(d) => setDraft({ ...draft, ...d })}
          />
          <label>
            {t("যোগাযোগের ইমেইল", "Contact email")}
            <input
              type="email"
              required
              maxLength={254}
              value={contact}
              onChange={(e) => setContact(e.target.value)}
            />
          </label>
          <small>
            {t(
              "ইমেইল শুধু অ্যাডমিন দেখবেন। অনুমোদনের পর বিজ্ঞাপন প্রকাশ হবে। এখন কোনো অর্থ দিতে হবে না।",
              "Only admins see your email. Publication requires review. No payment is due now.",
            )}
          </small>
          {error && <p role="alert">{error}</p>}
          <button className="primary" disabled={busy}>
            {busy
              ? t("পাঠানো হচ্ছে…", "Sending…")
              : t("অনুরোধ পাঠান", "Send request")}
          </button>
        </form>
      )}
    </div>
  );
}

type Draft = ManagedSlot & { request_id?: number };
export function SponsorAdmin({
  t,
  refresh,
}: {
  t: Translate;
  refresh: () => Promise<unknown>;
}) {
  const [board, setBoard] = useState<Board>();
  const [draft, setDraft] = useState<Draft>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [msg, say] = useState("");
  async function load() {
    try {
      setBoard(await api<Board>("admin/sponsorship"));
      setError("");
    } catch (err) {
      setError((err as Error).message);
    }
  }
  useEffect(() => {
    void load();
  }, []);
  function edit(s: ManagedSlot, r?: Proposal) {
    setError("");
    say("");
    setDraft(
      r
        ? {
            ...s,
            request_id: r.id,
            brand: r.brand,
            url: r.url,
            message: r.message,
            logo: "",
            status: "live",
            until: null,
          }
        : { ...s, until: s.expired ? null : s.until },
    );
    window.requestAnimationFrame(() =>
      document.getElementById("edit-ad")?.focus(),
    );
  }
  async function save(data: Draft) {
    if (busy) return;
    const {
      position,
      status,
      price,
      version,
      brand,
      message,
      url,
      until,
      logo,
      request_id,
    } = data;
    setBusy(true);
    setError("");
    say("");
    try {
      await api("admin/sponsorship/" + position, "PUT", {
        status,
        price,
        version,
        brand,
        message,
        url,
        until,
        logo,
        request_id,
      });
      setDraft(undefined);
      say(t("পরিবর্তন সংরক্ষিত হয়েছে।", "Placement saved."));
      await Promise.all([load(), refresh()]);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  async function decline(id: number) {
    if (!confirm(t("এই অনুরোধ প্রত্যাখ্যান করবেন?", "Decline this request?")))
      return;
    setBusy(true);
    try {
      await api("admin/sponsorship/requests/" + id + "/decline", "POST");
      await load();
      say(t("অনুরোধ প্রত্যাখ্যাত হয়েছে।", "Request declined."));
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }
  const change = (d: Partial<Draft>) =>
    setDraft((prev) => (prev ? { ...prev, ...d } : prev));
  const occupied = draft && ["live", "paused"].includes(draft.status);
  const original = board?.slots.find((s) => s.position === draft?.position);
  return (
    <>
      {msg && (
        <p role="status" className="green">
          {msg}
        </p>
      )}
      {!board && !error && <p>{t("লোড হচ্ছে…", "Loading…")}</p>}
      {!draft && error && <p role="alert">{error}</p>}
      {draft ? (
        <form
          className="form panel ad-edit"
          onSubmit={(e) => {
            e.preventDefault();
            if (
              !occupied &&
              original &&
              ["paused", "live"].includes(original.status) &&
              !confirm(
                t(
                  "এই বিজ্ঞাপনটি সরিয়ে জায়গাটি বদলাবেন?",
                  "Remove this ad and change availability?",
                ),
              )
            )
              return;
            void save(draft);
          }}
        >
          <h2 id="edit-ad" tabIndex={-1}>
            {placement(draft.position, t)}
          </h2>
          <div className="ad-form-grid">
            <label>
              {t("মাসিক মূল্য (৳)", "Monthly price (BDT)")}
              <input
                type="number"
                min="0"
                max="10000000"
                step="1"
                value={draft.price ?? ""}
                placeholder={t("আলোচনা সাপেক্ষ", "On request")}
                onChange={(e) =>
                  change({
                    price:
                      e.target.value === "" ? null : Number(e.target.value),
                  })
                }
              />
            </label>
            <label>
              {t("অবস্থা", "Status")}
              <select
                disabled={!!draft.request_id}
                value={draft.status}
                onChange={(e) =>
                  change({ status: e.target.value as AdSlot["status"] })
                }
              >
                <option value="open">
                  {t("খালি · অনুরোধ নিন", "Available for requests")}
                </option>
                <option value="live">{t("প্রকাশ করুন", "Publish ad")}</option>
                <option value="paused">{t("বিরতিতে রাখুন", "Pause ad")}</option>
                <option value="closed">
                  {t("জায়গা বন্ধ রাখুন", "Close placement")}
                </option>
              </select>
            </label>
          </div>
          {occupied && (
            <>
              <CopyFields data={draft} change={change} t={t} />
              <label>
                {t(
                  "শেষ দিন · ঢাকা সময় (ঐচ্ছিক)",
                  "Last day in Dhaka (optional)",
                )}
                <input
                  type="date"
                  value={draft.until || ""}
                  onChange={(e) => change({ until: e.target.value || null })}
                />
              </label>
              <label>
                {t("লোগো (ঐচ্ছিক)", "Logo (optional)")} · PNG, JPG, WebP ≤ 200
                KB
                <input
                  type="file"
                  accept="image/png,image/jpeg,image/webp"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (!f) return;
                    if (f.size > 200000) {
                      setError(
                        t(
                          "২০০ কেবির ছোট ছবি বাছুন।",
                          "Choose an image under 200 KB.",
                        ),
                      );
                      e.target.value = "";
                      return;
                    }
                    const reader = new FileReader();
                    reader.onload = () => {
                      change({ logo: String(reader.result) });
                      setError("");
                    };
                    reader.readAsDataURL(f);
                  }}
                />
              </label>
              {draft.logo && (
                <button type="button" onClick={() => change({ logo: "" })}>
                  {t("লোগো সরান", "Remove logo")}
                </button>
              )}
              <h3>{t("প্রিভিউ", "Preview")}</h3>
              <Ad slot={draft} preview t={t} />
            </>
          )}
          {error && <p role="alert">{error}</p>}
          <div className="ad-actions">
            <button disabled={busy} type="submit" className="primary">
              {draft.status === "live"
                ? t("বিজ্ঞাপন প্রকাশ করুন", "Publish ad")
                : t("সংরক্ষণ করুন", "Save changes")}
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => {
                setDraft(undefined);
                setError("");
                void load();
              }}
            >
              {t("বাতিল", "Cancel")}
            </button>
          </div>
        </form>
      ) : (
        board && (
          <>
            <Performance board={board} t={t} refresh={() => void load()} />
            <div className="panel ad-manage">
              <h2>{t("বিজ্ঞাপনের জায়গা", "Ad placements")}</h2>
              <p>
                {t(
                  "দাম ঠিক করুন অথবা সম্পাদনা থেকে সরাসরি বিজ্ঞাপন প্রকাশ করুন। সব জায়গা বন্ধ করলে বুকিং বাটন লুকিয়ে যাবে।",
                  "Set a price or edit a placement to publish directly. Closing every spot hides the booking button.",
                )}
              </p>
              {board.slots.map((s) => (
                <div key={s.position} className="ad-admin-row">
                  <div>
                    <strong>{placement(s.position, t)}</strong>
                    <small>
                      {pricing(s.price, t)} · {statusName(s, t)}
                    </small>
                    {s.brand && (
                      <span>
                        {s.brand}
                        {s.until ? " · " + s.until : ""}
                      </span>
                    )}
                  </div>
                  <div className="ad-actions">
                    {["live", "paused"].includes(s.status) && (
                      <button
                        disabled={busy}
                        onClick={() =>
                          void save({
                            ...s,
                            status: s.status === "live" ? "paused" : "live",
                          })
                        }
                      >
                        {s.status === "live"
                          ? t("বিরতি", "Pause")
                          : t("চালু", "Resume")}
                      </button>
                    )}
                    <button disabled={busy} onClick={() => edit(s)}>
                      {t("সম্পাদনা", "Edit")}
                    </button>
                  </div>
                </div>
              ))}
            </div>
            <div className="panel ad-manage">
              <div className="ad-heading">
                <h2>
                  {t("বুকিং অনুরোধ", "Booking requests")} (
                  {board.requests.length})
                </h2>
                <button
                  type="button"
                  aria-label={t("রিফ্রেশ", "Refresh")}
                  onClick={() => void load()}
                >
                  <RefreshCw />
                </button>
              </div>
              {!board.requests.length && (
                <p>{t("এখনো কোনো অনুরোধ নেই।", "No pending requests.")}</p>
              )}
              {board.requests.map((r) => {
                const s = board.slots.find((v) => v.position === r.position)!;
                return (
                  <div className="ad-admin-row" key={r.id}>
                    <div>
                      <strong>{r.brand}</strong>
                      <small>
                        {placement(r.position, t)} · {pricing(r.price, t)} ·{" "}
                        {datetime(r.created)}
                      </small>
                      <p>{r.message}</p>
                      <a
                        href={r.url}
                        rel="noopener noreferrer nofollow"
                        target="_blank"
                      >
                        {r.url} <ArrowUpRight />
                      </a>
                      <span>{r.contact}</span>
                    </div>
                    <div className="ad-actions">
                      <button
                        className="soft"
                        disabled={busy || s.status !== "open"}
                        onClick={() => edit(s, r)}
                      >
                        {s.status === "open"
                          ? t("পর্যালোচনা", "Review")
                          : t("খালি নেই", "Unavailable")}
                      </button>
                      <button
                        disabled={busy}
                        onClick={() => void decline(r.id)}
                      >
                        {t("প্রত্যাখ্যান", "Decline")}
                      </button>
                    </div>
                  </div>
                );
              })}
            </div>
          </>
        )
      )}
    </>
  );
}
