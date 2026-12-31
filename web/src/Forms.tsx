import {
  useState,
  useEffect,
  useRef,
  type ChangeEvent,
  type FormEvent,
  type ReactNode,
} from "react";
import {
  ArrowRight,
  Bell,
  BriefcaseBusiness,
  CalendarClock,
  Check,
  ChevronDown,
  Copy,
  ExternalLink,
  KeyRound,
  Mail,
  Monitor,
  Pause,
  Play,
  Plus,
  Send,
  Sparkles,
  Trash2,
  Upload,
  X,
} from "lucide-react";
import {
  api,
  browserOn,
  captureWarningLabel,
  subjectLabel,
  datetime,
  dateLabel,
  toBnDigits,
  watchStatusLabel,
  type AgentWatch,
  type CaptureResult,
  type Job,
  type State,
  type Translate,
  type Profile,
  type WatchRunResult,
} from "./api";
type Props = {
  s: State;
  t: Translate;
  done: () => void;
  reload: () => Promise<void>;
};
export function Modal({
  children,
  close,
}: {
  children: ReactNode;
  close: () => void;
}) {
  const el = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = el.current!;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={el}
      onCancel={close}
      aria-labelledby="modal-heading"
      onClick={(e) => {
        if (e.target === el.current) close();
      }}
    >
      <div className="modal">
        <button className="icon close" aria-label="Close" onClick={close}>
          <X />
        </button>
        {children}
      </div>
    </dialog>
  );
}
function useAction() {
  const [busy, setBusy] = useState(false),
    [error, setError] = useState("");
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await fn();
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  }
  return { busy, run, feedback: error ? <p role="alert">{error}</p> : null };
}

export function Auth({
  t,
  done,
  reload,
  register,
}: Props & { register: boolean }) {
  const [signup, set] = useState(register);
  const { busy, run, feedback } = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const fields = Object.fromEntries(new FormData(e.currentTarget));
    void run(async () => {
      await api("auth/" + (signup ? "signup" : "login"), "POST", fields);
      await reload();
      done();
    });
  }
  return (
    <form onSubmit={submit} className="form">
      <img width="40" height="40" src="/brand.svg" alt="" />
      <h2 id="modal-heading">
        {signup
          ? t("ফ্রি অ্যাকাউন্ট খুলুন", "Create your account")
          : t("লগইন করুন", "Sign in")}
      </h2>
      {signup && (
        <label>
          {t("নাম", "Name")}
          <input required name="name" maxLength={70} autoComplete="name" />
        </label>
      )}
      <label>
        {t("ইমেইল", "Email")}
        <input required type="email" name="email" autoComplete="email" />
      </label>
      <label>
        {t("পাসওয়ার্ড", "Password")}
        <input
          required
          type="password"
          name="password"
          autoComplete={signup ? "new-password" : "current-password"}
          minLength={10}
          maxLength={128}
          placeholder={t("অন্তত 10 অক্ষর", "At least 10 characters")}
        />
      </label>
      {feedback}
      <button disabled={busy} className="primary" type="submit">
        {signup
          ? t("অ্যাকাউন্ট তৈরি করুন", "Create account")
          : t("লগইন", "Sign in")}
        <ArrowRight />
      </button>
      <button type="button" className="link" onClick={() => set(!signup)}>
        {signup
          ? t("অ্যাকাউন্ট আছে? লগইন করুন", "Already registered? Sign in")
          : t("নতুন? ফ্রি অ্যাকাউন্ট খুলুন", "New here? Create an account")}
      </button>
    </form>
  );
}
function formatDhakaHour(hour: number, t: Translate) {
  if (hour === 12) return t("দুপুর ১২:০০ (ঢাকা)", "12:00 PM (Dhaka)");
  if (hour < 12)
    return t(
      `সকাল ${toBnDigits(hour)}:০০ (ঢাকা)`,
      `${hour}:00 AM (Dhaka)`,
    );
  const h12 = hour - 12;
  const period = hour < 16 ? "দুপুর" : hour < 19 ? "বিকাল" : "রাত";
  return t(`${period} ${toBnDigits(h12)}:০০ (ঢাকা)`, `${h12}:00 PM (Dhaka)`);
}
export function Preferences({ s, t, done, reload }: Props) {
  const p: Profile = s.user!.profile.subjects
    ? s.user!.profile
    : {
        sector: "all",
        grade: 0,
        subjects: [],
        location: "",
        keywords: [],
        alerts: true,
      };
  const plan = s.plans.find((pl) => pl.id === s.user!.plan);
  const canAutoRemind = Boolean(plan?.auto_reminders);
  const canBriefing = Boolean(plan?.briefings);
  const [subjects, set] = useState(
    p.subjects.filter((g) => s.subjects.includes(g)),
  );
  const [custom, setCustom] = useState(
    p.subjects.filter((g) => !s.subjects.includes(g)).join(", "),
  );
  const [goalPrompt, setGoalPrompt] = useState(p.goal_prompt || "");
  const [autoRemind, setAutoRemind] = useState(Boolean(p.auto_remind));
  const [briefingMode, setBriefingMode] = useState<"off" | "daily" | "weekly">(
    p.briefing_mode || "off",
  );
  const [briefingHour, setBriefingHour] = useState(
    p.briefing_hour !== undefined && p.briefing_hour >= 6 && p.briefing_hour <= 22
      ? p.briefing_hour
      : 9,
  );
  const extra = custom
    .split(/[,،，]/)
    .map((v) => v.trim())
    .filter(Boolean);
  const allSubjects = !subjects.length && !extra.length;
  const { busy, run, feedback } = useAction();
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = new FormData(e.currentTarget);
    const data = {
      subjects: [...new Set([...subjects, ...extra])],
      sector: form.get("sector"),
      grade: Number(form.get("grade")),
      location: form.get("location"),
      keywords: String(form.get("keywords"))
        .split(",")
        .map((w) => w.trim())
        .filter(Boolean),
      alerts: form.has("alerts"),
      degree: String(form.get("degree")).trim(),
      cgpa: form.get("cgpa") ? Number(form.get("cgpa")) : null,
      experience: form.get("experience")
        ? Number(form.get("experience"))
        : null,
      review_alerts: form.has("review_alerts"),
      goal_prompt: goalPrompt.trim(),
      auto_remind: canAutoRemind ? autoRemind : false,
      briefing_mode: canBriefing ? briefingMode : "off",
      briefing_hour: Number(briefingHour),
    };
    void run(async () => {
      await api("profile", "PUT", data);
      await reload();
      done();
    });
  }
  return (
    <form className="form" onSubmit={submit}>
      <h2 id="modal-heading">{t("আমার চাকরির পছন্দ", "My job preferences")}</h2>
      <p>
        {t(
          "সব বিষয় বাছলে তালিকার বাইরের চাকরিও দেখাবে। চাইলে একাধিক বিষয় বেছে নিন বা লিখুন।",
          "All subjects includes jobs outside these groups. You can also select or type specific subjects.",
        )}
      </p>
      <div className="chips">
        <button
          type="button"
          aria-pressed={allSubjects}
          onClick={() => {
            set([]);
            setCustom("");
          }}
        >
          {allSubjects && <Check />}
          {t("সব বিষয়", "All subjects")}
        </button>
        {s.subjects.map((g) => (
          <button
            type="button"
            aria-pressed={subjects.includes(g)}
            key={g}
            onClick={() =>
              set(
                subjects.includes(g)
                  ? subjects.filter((x) => x !== g)
                  : [...subjects, g],
              )
            }
          >
            {subjects.includes(g) && <Check />}
            {subjectLabel(g, t)}
          </button>
        ))}
      </div>
      <label>
        {t("অন্য বিষয় (কমা দিয়ে আলাদা করুন)", "Other subjects (comma separated)")}
        <input
          name="customSubjects"
          value={custom}
          onChange={(e) => setCustom(e.target.value)}
          placeholder={t(
            "প্রাণিবিজ্ঞান, বাংলা, রাষ্ট্রবিজ্ঞান",
            "Zoology, Literature, Political Science",
          )}
        />
      </label>
      <div className="cols">
        <label>
          {t("চাকরির ধরন", "Sector")}
          <select name="sector" defaultValue={p.sector}>
            <option value="all">{t("সব", "All")}</option>
            <option value="govt">{t("সরকারি", "Government")}</option>
            <option value="private">{t("বেসরকারি", "Non-government")}</option>
          </select>
        </label>
        <label>
          {t("সরকারি গ্রেড", "Govt. grade")}
          <select name="grade" defaultValue={p.grade}>
            <option value="0">{t("যেকোনো", "Any")}</option>
            {Array.from({ length: 20 }, (_, i) => (
              <option key={i} value={i + 1}>
                {i + 1}
              </option>
            ))}
          </select>
        </label>
      </div>
      <label>
        {t("অতিরিক্ত কীওয়ার্ড (ঐচ্ছিক)", "Additional keywords (optional)")}
        <input
          name="keywords"
          placeholder="Economics, Lecturer, গণিত"
          defaultValue={p.keywords.join(", ")}
        />
      </label>
      <small>
        {t(
          "যেকোনো একটি বিষয় মিললেই হবে। কীওয়ার্ড দিলে অন্তত একটি কীওয়ার্ডও মিলতে হবে।",
          "Any selected or typed subject can match. If you add keywords, at least one must also match.",
        )}
      </small>
      <label>
        {t("কর্মস্থল (ঐচ্ছিক)", "Location (optional)")}
        <input
          name="location"
          defaultValue={p.location}
          maxLength={80}
          placeholder="Dhaka"
        />
      </label>
      <label>
        {t("ডিগ্রি বা মূল বিষয় (ঐচ্ছিক)", "Degree or major (optional)")}
        <input
          name="degree"
          defaultValue={p.degree}
          maxLength={100}
          placeholder={t("যেমন অর্থনীতি", "e.g. Economics")}
        />
      </label>
      <div className="cols">
        <label>
          {t("সিজিপিএ (৪ এর মধ্যে)", "CGPA (out of 4)")}
          <input
            type="number"
            step="0.01"
            min="0"
            max="4"
            name="cgpa"
            placeholder="3.50"
            defaultValue={p.cgpa ?? ""}
          />
        </label>
        <label>
          {t("অভিজ্ঞতা (বছর)", "Experience (years)")}
          <input
            type="number"
            min="0"
            max="80"
            name="experience"
            placeholder="0"
            defaultValue={p.experience ?? ""}
          />
        </label>
      </div>
      <small>
        {t(
          "ফল ও অভিজ্ঞতা ঐচ্ছিক। বিজ্ঞপ্তিতে শর্ত স্পষ্ট না থাকলে মিলটি যাচাইয়ের জন্য দেখাব।",
          "Results and experience are optional. Jobs with unclear requirements are marked for review.",
        )}
      </small>
      <label className="check">
        <input name="alerts" type="checkbox" defaultChecked={p.alerts} />
        {t("নতুন মিল পেলে আমাকে জানাবেন", "Alert me about new matches")}
      </label>
      <label className="check">
        <input
          name="review_alerts"
          type="checkbox"
          defaultChecked={p.review_alerts}
        />
        {t(
          "যাচাই বাকি আছে এমন মিলের খবরও চাই",
          "Include matches that need review in alerts",
        )}
      </label>
      <section className="subsection">
        <div className="heading">
          <Sparkles className="green" />
          <h3>{t("AI সহায়ক", "AI Companion")}</h3>
        </div>
        <label>
          {t(
            "ক্যারিয়ার লক্ষ্য নিজের ভাষায় লিখুন (ঐচ্ছিক)",
            "Career goal in your own words (optional)",
          )}
          <textarea
            name="goal_prompt"
            maxLength={500}
            rows={2}
            value={goalPrompt}
            onChange={(e) => setGoalPrompt(e.target.value)}
            placeholder={t(
              "যেমন: ঢাকায় সরকারি ৯ম গ্রেড প্রোগ্রামার বা এনজিও ডেটা অ্যানালিস্ট পদ খুঁজছি",
              "e.g. Looking for 9th grade govt programmer or NGO data analyst roles in Dhaka",
            )}
          />
        </label>
        <div>
          <label className="check">
            <input
              name="auto_remind"
              type="checkbox"
              disabled={!canAutoRemind}
              checked={canAutoRemind && autoRemind}
              onChange={(e) => setAutoRemind(e.target.checked)}
            />
            {t(
              "সেভ করা ও সেরা মিলগুলোতে স্বয়ংক্রিয় রিমাইন্ডার",
              "Auto-remind on saved & strong matches",
            )}
          </label>
          {!canAutoRemind && (
            <small>
              {t(
                "Pro প্ল্যানের সুবিধা — আবেদন করা হয়েছে চিহ্নিত করলেই স্বয়ংক্রিয় রিমাইন্ডার বন্ধ হয়।",
                "Available on the Pro plan — automatically cancels once you mark Applied.",
              )}
            </small>
          )}
        </div>
        <div className={canBriefing && briefingMode !== "off" ? "cols" : ""}>
          <label>
            {t("স্মার্ট ব্রিফিং", "Smart briefing")}
            <select
              name="briefing_mode"
              disabled={!canBriefing}
              value={canBriefing ? briefingMode : "off"}
              onChange={(e) =>
                setBriefingMode(e.target.value as "off" | "daily" | "weekly")
              }
            >
              <option value="off">{t("বন্ধ", "Off")}</option>
              <option value="daily">{t("প্রতিদিন", "Daily")}</option>
              <option value="weekly">{t("সাপ্তাহিক", "Weekly")}</option>
            </select>
          </label>
          {canBriefing && briefingMode !== "off" && (
            <label>
              {t("ব্রিফিংয়ের সময় (ঢাকা)", "Briefing hour (Dhaka)")}
              <select
                name="briefing_hour"
                value={briefingHour}
                onChange={(e) => setBriefingHour(Number(e.target.value))}
              >
                {Array.from({ length: 17 }, (_, i) => i + 6).map((h) => (
                  <option key={h} value={h}>
                    {formatDhakaHour(h, t)}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
        {!canBriefing && (
          <small>
            {t(
              "Pro প্ল্যানে দৈনিক বা সাপ্তাহিক স্মার্ট ব্রিফিং চালু করা যায়।",
              "Daily and weekly smart briefings are available on the Pro plan.",
            )}
          </small>
        )}
      </section>
      {feedback}
      <button className="primary" disabled={busy}>
        {t("পছন্দ সেভ করুন", "Save preferences")}
        <Check />
      </button>
    </form>
  );
}
export function ReminderForm({
  job,
  t,
  done,
  reload,
  s,
}: Props & { job: Job }) {
  const { busy, run, feedback } = useAction();
  const [when, set] = useState("custom");
  const existing =
    s.reminders?.filter((r) => r.job_id === job.id && r.status === "pending") ||
    [];
  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const at = String(new FormData(e.currentTarget).get("at"));
    const data =
      when === "custom"
        ? { due: Date.parse(at + "+06:00") / 1000 }
        : { days: Number(when) };
    void run(async () => {
      await api("reminders", "POST", { job_id: job.id, ...data });
      await reload();
      done();
    });
  }
  return (
    <form className="form" onSubmit={submit}>
      <CalendarClock className="green" />
      <h2 id="modal-heading">{t("রিমাইন্ডার সেট করুন", "Set reminder")}</h2>
      <div>
        <h3>{job.title}</h3>
        <p>{job.org}</p>
        <small>
          {t("শেষ সময়", "Deadline")} ·{" "}
          {job.closes ? datetime(job.closes) : dateLabel(job.deadline)}
        </small>
      </div>
      {!job.closes && (
        <small>
          {t(
            "উৎসে শুধু তারিখ পাওয়া গেছে। আবেদনের সঠিক সময় মূল বিজ্ঞপ্তিতে দেখুন।",
            "Only the date was found. Check the notice for the closing time.",
          )}
        </small>
      )}
      <label>
        {t("কখন জানাবো (ঢাকা সময়)", "When to notify (Dhaka time)")}
        <select value={when} onChange={(e) => set(e.target.value)}>
          <option value="custom">
            {t("নিজে সময় বাছুন", "Custom date and time")}
          </option>
          {[7, 3, 1, 0].map((d) => (
            <option key={d} value={d}>
              {d === 0
                ? t("শেষ দিন", "Deadline day")
                : d + t(" দিন আগে", " days before")}{" "}
              · 9 AM
            </option>
          ))}
        </select>
      </label>
      {when === "custom" && (
        <input
          type="datetime-local"
          aria-label="Dhaka time"
          name="at"
          required
          step="1"
          max={job.deadline + "T23:59:59"}
        />
      )}
      {existing.map((r) => (
        <small key={r.id}>
          {t("আগেই সেট করা", "Scheduled")} · {datetime(r.due)}
        </small>
      ))}
      {feedback}
      <button className="primary" disabled={busy}>
        <Bell />
        {t("সেভ করুন", "Save reminder")}
      </button>
    </form>
  );
}

export function Channels({ s, t, done, reload }: Props) {
  const u = s.user!,
    plan = s.plans.find((p) => p.id === u.plan)!;
  const { busy, run, feedback } = useAction();
  const [browser, permission] = useState(browserOn(u.id)),
    [link, connect] = useState(""),
    [code, verify] = useState(false),
    [message, say] = useState("");
  function toggle(channel: "email" | "telegram", enabled: boolean) {
    void run(async () => {
      const r = await api<{ verify?: boolean; connect?: string }>(
        "channels/" + channel,
        "POST",
        { enabled },
      );
      if (channel === "email") verify(!!r.verify);
      else connect(r.connect || "");
      await reload();
    });
  }
  return (
    <div className="form">
      <h2 id="modal-heading">
        {t("নোটিফিকেশন সেটিংস", "Notification settings")}
      </h2>
      <p>
        {t(
          "ইনবক্স সবসময় চালু। ব্রাউজার নোটিফিকেশনের জন্য ট্যাব খোলা ও লগইন থাকা দরকার।",
          "Inbox is always on. Keep this tab open and signed in for browser alerts.",
        )}
      </p>
      <div className="line">
        <span>
          <Monitor /> Browser
        </span>
        <button
          disabled={busy}
          onClick={() =>
            run(async () => {
              if (
                !("Notification" in window) ||
                (!browser &&
                  (await Notification.requestPermission()) !== "granted")
              )
                throw Error(
                  t(
                    "ব্রাউজারে নোটিফিকেশনের অনুমতি দিন।",
                    "Allow notifications in this browser.",
                  ),
                );
              localStorage.setItem("notify:" + u.id, browser ? "0" : "1");
              permission(!browser);
            })
          }
        >
          {browser ? t("বন্ধ করুন", "Turn off") : t("চালু করুন", "Turn on")}
        </button>
      </div>
      {(["email", "telegram"] as const).map((k) => {
        const on = k === "email" ? u.mail_on : u.tg_on,
          allowed = plan[k] && s.config[k];
        return (
          <div className="line" key={k}>
            <div>
              <span>
                {k === "email" ? <Mail /> : <Send />}
                {k === "email" ? "Email" : "Telegram"}
              </span>
              {!allowed && (
                <small>
                  {!plan[k]
                    ? t("প্ল্যানে নেই", "Not in plan")
                    : t("সার্ভারে সেটআপ বাকি", "Server setup required")}
                </small>
              )}
            </div>
            <button
              disabled={busy || (!allowed && !on)}
              onClick={() => toggle(k, !on)}
            >
              {on ? t("বন্ধ করুন", "Turn off") : t("চালু করুন", "Turn on")}
            </button>
          </div>
        );
      })}
      {link && !u.tg_on && (
        <a className="external" href={link} target="_blank" rel="noreferrer">
          Telegram · Start <ExternalLink />
        </a>
      )}
      {code && !u.mail_on && (
        <form
          className="form"
          onSubmit={(e) => {
            e.preventDefault();
            const value = new FormData(e.currentTarget).get("code");
            void run(async () => {
              await api("verify", "POST", { code: value });
              verify(false);
              await reload();
            });
          }}
        >
          <label>
            {t("ইমেইলে পাওয়া কোড", "Email verification code")}
            <input name="code" required />
          </label>
          <button>Verify</button>
        </form>
      )}
      {feedback}
      {message && <small>{message}</small>}
      <button
        disabled={busy}
        onClick={() =>
          run(async () => {
            await api("test", "POST");
            await reload();
            say(
              t(
                "টেস্ট অ্যালার্ট ইনবক্সে যোগ হয়েছে।",
                "Test alert added to your inbox.",
              ),
            );
          })
        }
      >
        {t("চালু চ্যানেলগুলো পরীক্ষা করুন", "Test enabled channels")}
      </button>
      <button className="primary" onClick={done}>
        {t("ইনবক্স দেখুন", "View inbox")}
      </button>
    </div>
  );
}

const MAX_CAPTURE_BYTES = 6 * 1024 * 1024;
const ALLOWED_IMAGE_TYPES = new Set(["image/png", "image/jpeg", "image/webp"]);

export type SharedPayload = {
  title?: string;
  text?: string;
  url?: string;
};

export function CaptureForm({
  s,
  t,
  done,
  reload,
  onViewSaved,
  initialShare,
}: Props & {
  onViewSaved?: () => void;
  initialShare?: SharedPayload | null;
}) {
  const plan = s.plans.find((p) => p.id === s.user!.plan);
  const canAutoRemind = Boolean(plan?.auto_reminders);
  const quotas = s.quotas;
  const capturesLimit =
    quotas?.social_captures_limit ?? plan?.social_captures_per_day ?? 0;
  const capturesUsed = quotas?.social_captures_used ?? 0;
  const [text, setText] = useState(initialShare?.text || "");
  const [url, setUrl] = useState(initialShare?.url || "");
  const [imageBase64, setImageBase64] = useState("");
  const [fileName, setFileName] = useState("");
  const [fileError, setFileError] = useState("");
  const [title, setTitle] = useState(initialShare?.title || "");
  const [org, setOrg] = useState("");
  const [sector, setSector] = useState("");
  const [deadline, setDeadline] = useState("");
  const [locationVal, setLocationVal] = useState("");
  const [autoRemind, setAutoRemind] = useState(canAutoRemind);
  const [submitPublic, setSubmitPublic] = useState(false);
  const [result, setResult] = useState<CaptureResult | null>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const { busy, run, feedback } = useAction();

  function handleFile(e: ChangeEvent<HTMLInputElement>) {
    setFileError("");
    const file = e.target.files?.[0];
    if (!file) return;
    if (!ALLOWED_IMAGE_TYPES.has(file.type)) {
      setFileError(
        t(
          "শুধু PNG, JPEG বা WEBP ছবি আপলোড করা যাবে।",
          "Only PNG, JPEG, or WEBP images are supported.",
        ),
      );
      e.target.value = "";
      return;
    }
    if (file.size > MAX_CAPTURE_BYTES) {
      setFileError(
        t(
          "ছবির আকার ৬ এমবি-র বেশি হতে পারবে না।",
          "Image must be 6 MiB or smaller.",
        ),
      );
      e.target.value = "";
      return;
    }
    const reader = new FileReader();
    reader.onload = () => {
      const raw = typeof reader.result === "string" ? reader.result : "";
      const pure = raw.replace(/^data:[^;]+;base64,/, "");
      setImageBase64(pure);
      setFileName(file.name);
    };
    reader.onerror = () => {
      setFileError(
        t(
          "ছবিটি পড়া যায়নি। অনুগ্রহ করে আবার চেষ্টা করুন।",
          "Could not read the image file. Please try again.",
        ),
      );
    };
    reader.readAsDataURL(file);
  }

  function clearFile() {
    setImageBase64("");
    setFileName("");
    setFileError("");
    if (fileRef.current) fileRef.current.value = "";
  }

  function resetAll() {
    setText("");
    setUrl("");
    clearFile();
    setTitle("");
    setOrg("");
    setSector("");
    setDeadline("");
    setLocationVal("");
    setSubmitPublic(false);
    setResult(null);
  }

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setFileError("");
    if (!imageBase64 && !text.trim() && !url.trim()) {
      setFileError(
        t(
          "অন্তত একটি স্ক্রিনশট, পোস্টের লেখা অথবা পাবলিক লিংক দিন।",
          "Provide a screenshot, pasted post text, or a public URL.",
        ),
      );
      return;
    }
    const payload: Record<string, unknown> = {
      auto_remind: canAutoRemind ? autoRemind : false,
      submit_public: submitPublic,
    };
    if (text.trim()) payload.text = text.trim();
    if (url.trim()) payload.url = url.trim();
    if (imageBase64) payload.image_base64 = imageBase64;
    if (title.trim()) payload.title = title.trim();
    if (org.trim()) payload.org = org.trim();
    if (sector) payload.sector = sector;
    if (deadline) payload.deadline = deadline;
    if (locationVal.trim()) payload.location = locationVal.trim();

    void run(async () => {
      const res = await api<CaptureResult>("capture", "POST", payload, 60000);
      await reload();
      setResult(res);
    });
  }

  if (result) {
    const extracted = result.job;
    const warnings = result.warnings || [];
    const submitted = Boolean(result.submission_id);
    const armed = result.auto_reminders_armed ?? 0;
    return (
      <div className="form">
        <div className="heading">
          <div className="stamp">
            <Check />
          </div>
          <h2 id="modal-heading">
            {t("পোস্ট সংরক্ষণ করা হয়েছে", "Post captured")}
          </h2>
        </div>
        <div className="evidence">
          <strong>{extracted?.title || t("সংরক্ষিত চাকরি", "Captured job")}</strong>
          {extracted?.org && <span>{extracted.org}</span>}
          {extracted?.deadline && (
            <small>
              {t("শেষ সময়", "Deadline")} · {dateLabel(extracted.deadline)}
            </small>
          )}
          {extracted?.location && <small>{extracted.location}</small>}
          {armed > 0 && (
            <small className="green">
              {t(
                `${toBnDigits(armed)}টি স্বয়ংক্রিয় রিমাইন্ডার সেট হয়েছে।`,
                `${armed} auto-reminder(s) scheduled.`,
              )}
            </small>
          )}
          <small>
            {submitted
              ? t(
                  "আপনার ব্যক্তিগত তালিকায় সেভ হয়েছে এবং কমিউনিটি যাচাইয়ের জন্য পাঠানো হয়েছে।",
                  "Saved to your personal list and queued for community review.",
                )
              : t(
                  "এটি শুধু আপনার ব্যক্তিগত তালিকায় সেভ করা হয়েছে।",
                  "Saved privately to your personal list.",
                )}
          </small>
        </div>
        {warnings.length > 0 && (
          <div className="callout neutral">
            <strong className="caution">
              {t("যাচাইয়ের নোট", "Extraction notes")}
            </strong>
            {warnings.map((w, i) => (
              <small key={i} className="caution">
                {captureWarningLabel(w, t)}
              </small>
            ))}
          </div>
        )}
        <div className="cols">
          <button type="button" onClick={resetAll}>
            <Plus />
            {t("আরেকটি যুক্ত করুন", "Capture another")}
          </button>
          <button
            type="button"
            className="primary"
            onClick={() => (onViewSaved ? onViewSaved() : done())}
          >
            {t("সেভ করা তালিকায় যান", "View saved")}
            <ArrowRight />
          </button>
        </div>
      </div>
    );
  }

  return (
    <form className="form" onSubmit={submit}>
      <h2 id="modal-heading">
        {t("ফেসবুক বা সোশ্যাল পোস্ট যুক্ত করুন", "Capture FB / Social Post")}
      </h2>
      {initialShare && (initialShare.text || initialShare.url || initialShare.title) && (
        <div className="callout">
          <strong>
            {t(
              "শেয়ার করা পোস্টটি স্বয়ংক্রিয়ভাবে পূরণ হয়েছে — যাচাই করে সংরক্ষণ করুন।",
              "Shared post pre-filled — review and capture.",
            )}
          </strong>
        </div>
      )}
      <div className="callout neutral">
        {t(
          "প্রাইভেট ফেসবুক গ্রুপের পোস্টের জন্য স্ক্রিনশট আপলোড করুন বা পোস্টের লেখা কপি করে পেস্ট করুন। লিংক করা থাকলে সরাসরি টেলিগ্রাম বটেও ছবি বা পোস্ট ফরোয়ার্ড করতে পারবেন।",
          "Private Facebook group posts work best via a screenshot or copied post text. You can also forward a photo or post directly to the connected Telegram bot.",
        )}
      </div>
      {capturesLimit > 0 && (
        <small>
          {t("আজকের ক্যাপচার কোটা", "Today's capture quota")} · {capturesUsed} /{" "}
          {capturesLimit}
        </small>
      )}
      <div>
        <label className={"dropzone" + (imageBase64 ? " filled" : "")}>
          <input
            ref={fileRef}
            className="sr-only"
            type="file"
            accept="image/png,image/jpeg,image/webp"
            onChange={handleFile}
          />
          <Upload className="green" />
          <strong>
            {fileName
              ? fileName
              : t(
                  "স্ক্রিনশট বা বিজ্ঞপ্তির ছবি আপলোড করুন",
                  "Upload screenshot or circular image",
                )}
          </strong>
          <small>
            {t("PNG, JPEG বা WEBP · সর্বোচ্চ ৬ এমবি", "PNG, JPEG, or WEBP · max 6 MiB")}
          </small>
        </label>
        {imageBase64 && (
          <button type="button" className="link" onClick={clearFile}>
            {t("ছবি সরান", "Remove image")}
          </button>
        )}
      </div>
      <label>
        {t("পোস্টের কপি করা লেখা (ঐচ্ছিক)", "Pasted post text (optional)")}
        <textarea
          name="text"
          rows={4}
          maxLength={8000}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={t(
            "ফেসবুক, লিংকডইন বা মেসেঞ্জার থেকে চাকরির পোস্টের লেখা এখানে পেস্ট করুন…",
            "Paste the hiring post text from Facebook, LinkedIn, or Messenger…",
          )}
        />
      </label>
      <label>
        {t("পাবলিক পোস্টের লিংক (ঐচ্ছিক)", "Public post URL (optional)")}
        <input
          type="url"
          name="url"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://…"
        />
      </label>
      <details className="disclosure" open={Boolean(initialShare?.title)}>
        <summary>
          <span>
            {t(
              "ঐচ্ছিক তথ্য সম্পাদনা (পদ, প্রতিষ্ঠান, শেষ তারিখ)",
              "Optional overrides (title, org, deadline)",
            )}
          </span>
          <ChevronDown />
        </summary>
        <div className="form">
          <div className="cols">
            <label>
              {t("পদের নাম", "Job title")}
              <input
                name="title"
                maxLength={160}
                value={title}
                onChange={(e) => setTitle(e.target.value)}
              />
            </label>
            <label>
              {t("প্রতিষ্ঠান", "Organization")}
              <input
                name="org"
                maxLength={160}
                value={org}
                onChange={(e) => setOrg(e.target.value)}
              />
            </label>
          </div>
          <div className="cols">
            <label>
              {t("চাকরির ধরন", "Sector")}
              <select
                name="sector"
                value={sector}
                onChange={(e) => setSector(e.target.value)}
              >
                <option value="">{t("স্বয়ংক্রিয়", "Auto-detect")}</option>
                <option value="govt">{t("সরকারি", "Government")}</option>
                <option value="private">
                  {t("বেসরকারি", "Non-government")}
                </option>
              </select>
            </label>
            <label>
              {t("আবেদনের শেষ তারিখ", "Deadline")}
              <input
                type="date"
                name="deadline"
                value={deadline}
                onChange={(e) => setDeadline(e.target.value)}
              />
            </label>
          </div>
          <label>
            {t("কর্মস্থল", "Location")}
            <input
              name="location"
              maxLength={80}
              value={locationVal}
              onChange={(e) => setLocationVal(e.target.value)}
              placeholder="Dhaka"
            />
          </label>
        </div>
      </details>
      <div>
        <label className="check">
          <input
            type="checkbox"
            disabled={!canAutoRemind}
            checked={canAutoRemind && autoRemind}
            onChange={(e) => setAutoRemind(e.target.checked)}
          />
          {t(
            "শেষ সময়ের আগে স্বয়ংক্রিয় রিমাইন্ডার সেট করুন",
            "Auto-remind before deadline",
          )}
        </label>
        {!canAutoRemind && (
          <small>
            {t(
              "স্বয়ংক্রিয় রিমাইন্ডার Pro প্ল্যানের সুবিধা।",
              "Auto-reminders are included on the Pro plan.",
            )}
          </small>
        )}
      </div>
      <div>
        <label className="check">
          <input
            type="checkbox"
            checked={submitPublic}
            onChange={(e) => setSubmitPublic(e.target.checked)}
          />
          {t(
            "পাবলিক বিজ্ঞপ্তি হলে কমিউনিটি যাচাইয়ের জন্য জমা দিন",
            "Submit public circular for community review",
          )}
        </label>
        <small>
          {t(
            "ডিফল্টভাবে পোস্টটি শুধু আপনার ব্যক্তিগত তালিকায় থাকবে।",
            "By default, captured posts remain private in your personal list.",
          )}
        </small>
      </div>
      {fileError && <p role="alert">{fileError}</p>}
      {feedback}
      <button className="primary" type="submit" disabled={busy}>
        <Upload />
        {busy
          ? t("বিশ্লেষণ করা হচ্ছে…", "Extracting details…")
          : t("পোস্ট সংরক্ষণ করুন", "Capture post")}
      </button>
    </form>
  );
}

export function ScoutPanel({ s, t, reload }: Props) {
  const plan = s.plans.find((p) => p.id === s.user!.plan);
  const watches = s.watches || [];
  const quotas = s.quotas;
  const watchesLimit = quotas?.ai_watches_limit ?? plan?.ai_watches_limit ?? 0;
  const watchesCount = quotas?.ai_watches_used ?? watches.length;
  const runsUsed = quotas?.agent_runs_used ?? 0;
  const runsLimit = quotas?.agent_runs_limit ?? plan?.agent_runs_per_day ?? 0;
  const searchReady = s.config.search;
  const [name, setName] = useState("");
  const [prompt, setPrompt] = useState(s.user!.profile.goal_prompt || "");
  const [includeSocial, setIncludeSocial] = useState(true);
  const [cadenceHours, setCadenceHours] = useState(12);
  const [runningId, setRunningId] = useState<number | null>(null);
  const [notice, setNotice] = useState("");
  const { busy, run, feedback } = useAction();

  const cadenceLabel = (h: number) =>
    h === 72
      ? t("প্রতি ৩ দিন", "Every 72h")
      : t(`প্রতি ${toBnDigits(h)} ঘণ্টা`, `Every ${h}h`);

  function createWatch(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setNotice("");
    void run(async () => {
      await api("watches", "POST", {
        name: name.trim(),
        prompt: prompt.trim(),
        include_social: includeSocial,
        cadence_hours: Number(cadenceHours),
        enabled: true,
      });
      setName("");
      setPrompt("");
      await reload();
      setNotice(t("নতুন AI ওয়াচ তৈরি হয়েছে।", "AI watch created."));
    });
  }

  function runNow(w: AgentWatch) {
    setNotice("");
    setRunningId(w.id);
    void run(async () => {
      try {
        const res = await api<WatchRunResult>(
          `watches/${w.id}/run`,
          "POST",
          undefined,
          60000,
        );
        await reload();
        const runInfo = res.run;
        if (runInfo?.error || (runInfo && runInfo.status !== "ok")) {
          throw Error(
            runInfo.error ||
              t(
                `স্কাউট রান সম্পন্ন হয়নি (${watchStatusLabel(runInfo.status, t)})।`,
                `Scout run did not succeed (${watchStatusLabel(runInfo.status, t)}).`,
              ),
          );
        }
        const found = runInfo?.jobs_found ?? 0;
        setNotice(
          found > 0
            ? t(
                `স্কাউট রান সম্পন্ন হয়েছে — ${toBnDigits(found)}টি নতুন পদ পাওয়া গেছে।`,
                `Scout run finished — found ${found} job(s).`,
              )
            : t(
                "স্কাউট রান সম্পন্ন হয়েছে। কোনো নতুন পদ মেলেনি।",
                "Scout run finished. No new openings found.",
              ),
        );
      } finally {
        setRunningId(null);
      }
    });
  }

  function toggleWatch(w: AgentWatch) {
    setNotice("");
    void run(async () => {
      await api(`watches/${w.id}`, "PUT", { enabled: !w.enabled });
      await reload();
    });
  }

  function removeWatch(w: AgentWatch) {
    if (
      !confirm(
        t(
          `"${w.name}" ওয়াচটি মুছে ফেলবেন?`,
          `Delete AI watch "${w.name}"?`,
        ),
      )
    )
      return;
    setNotice("");
    void run(async () => {
      await api(`watches/${w.id}`, "DELETE");
      await reload();
      setNotice(t("ওয়াচটি মুছে ফেলা হয়েছে।", "AI watch deleted."));
    });
  }

  const quotaReached = runsLimit > 0 && runsUsed >= runsLimit;

  return (
    <div className="form">
      <div className="heading">
        <div className="stamp">
          <Sparkles />
        </div>
        <h2 id="modal-heading">{t("AI জব স্কাউট", "AI Job Scout")}</h2>
      </div>
      <p>
        {t(
          "নিজের ভাষায় চাকরির লক্ষ্য লিখুন — AI স্কাউট ওয়েব ও পাবলিক সোশ্যাল পোস্ট ঘুরে যাচাইকৃত বিজ্ঞপ্তি খুঁজে আনবে।",
          "Describe your target roles in Bengali or English — AI Scout searches the open web and public social posts for verified openings.",
        )}
      </p>
      <div className="statgrid">
        <div className="statcard">
          <small>{t("আজকের স্কাউট রান", "Runs today")}</small>
          <strong>
            {runsUsed} / {runsLimit}
          </strong>
        </div>
        <div className="statcard">
          <small>{t("সক্রিয় AI ওয়াচ", "AI watches")}</small>
          <strong>
            {watchesCount} / {watchesLimit}
          </strong>
        </div>
        <div className="statcard">
          <small>{t("সার্চ স্ট্যাটাস", "Search status")}</small>
          <strong className={searchReady ? "green" : ""}>
            {searchReady
              ? t("চালু", "Ready") +
                (s.config.search_provider ? ` · ${s.config.search_provider}` : "")
              : t("অপেক্ষমাণ", "Not configured")}
          </strong>
        </div>
      </div>
      {searchReady === false && (
        <div className="callout neutral">
          {t(
            "এই সার্ভারে এখনও ওপেন-ওয়েব সার্চ প্রোভাইডার যুক্ত করা হয়নি। চালু হলে আপনার ওয়াচগুলো স্বয়ংক্রিয়ভাবে চলবে।",
            "An open-web search provider is not configured on this server yet. Your watches will run automatically once enabled.",
          )}
        </div>
      )}
      {watchesLimit === 0 ? (
        <div className="callout">
          <strong>{t("Pro প্ল্যানের সুবিধা", "Included in Pro plan")}</strong>
          <p>
            {t(
              "ফ্রি প্ল্যানে AI জব স্কাউট ওয়াচ চালু নেই। বিলিং চালু না থাকায় প্রশাসক আপনার অ্যাকাউন্টে Pro অ্যাক্সেস সক্রিয় করতে পারেন।",
              "AI Job Scout watches are available on the Pro plan. Billing is off — an administrator can enable Pro access for your account.",
            )}
          </p>
        </div>
      ) : (
        <>
          {watches.length > 0 && (
            <div className="subsection">
              <h3>{t("আপনার AI ওয়াচসমূহ", "Your AI watches")}</h3>
              {watches.map((w) => (
                <div className="watchcard" key={w.id}>
                  <div className="line flush">
                    <strong>{w.name}</strong>
                    <span className={"tag " + (w.enabled ? "scout" : "paused")}>
                      {w.enabled ? t("চালু", "Active") : t("বিরতিতে", "Paused")}
                    </span>
                  </div>
                  <small>{w.prompt}</small>
                  {w.queries.length > 0 && (
                    <small>
                      {t("সার্চ কুয়েরি", "Queries")}: {w.queries.join(" · ")}
                    </small>
                  )}
                  <div className="meta">
                    <span>{cadenceLabel(w.cadence_hours)}</span>
                    {w.include_social && (
                      <span className="tag capture">
                        {t("পাবলিক সোশ্যালসহ", "Includes social")}
                      </span>
                    )}
                    <span>
                      {w.last_run
                        ? t("শেষ রান", "Last run") + " · " + datetime(w.last_run)
                        : t("এখনও চলেনি", "Not run yet")}
                    </span>
                    {w.last_status && (
                      <span>
                        {watchStatusLabel(w.last_status, t)} · {w.last_found}{" "}
                        {t("টি পদ", "found")}
                      </span>
                    )}
                  </div>
                  <div className="watchactions">
                    <button
                      type="button"
                      className="soft"
                      disabled={busy || quotaReached}
                      onClick={() => runNow(w)}
                    >
                      <Play />
                      {runningId === w.id
                        ? t("চলছে…", "Running…")
                        : t("এখনই চালান", "Run now")}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => toggleWatch(w)}
                    >
                      {w.enabled ? <Pause /> : <Play />}
                      {w.enabled ? t("বিরতি", "Pause") : t("চালু", "Resume")}
                    </button>
                    <button
                      type="button"
                      className="icon"
                      aria-label={t("ওয়াচ মুছুন", "Delete watch")}
                      disabled={busy}
                      onClick={() => removeWatch(w)}
                    >
                      <Trash2 />
                    </button>
                  </div>
                </div>
              ))}
            </div>
          )}
          <form className="subsection" onSubmit={createWatch}>
            <h3>{t("নতুন AI ওয়াচ তৈরি করুন", "Create new AI watch")}</h3>
            <label>
              {t("ওয়াচের নাম", "Watch name")}
              <input
                required
                name="watch_name"
                maxLength={80}
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder={t(
                  "যেমন: ঢাকা প্রোগ্রামার ও আইটি",
                  "e.g. Dhaka Programmer & IT",
                )}
              />
            </label>
            <label>
              {t(
                "কী ধরনের চাকরি খুঁজতে চান? (বাংলা বা ইংরেজি)",
                "What roles should Scout look for? (Bengali or English)",
              )}
              <textarea
                required
                name="watch_prompt"
                rows={3}
                maxLength={400}
                value={prompt}
                onChange={(e) => setPrompt(e.target.value)}
                placeholder={t(
                  "যেমন: ঢাকায় সরকারি ও বেসরকারি সফটওয়্যার ইঞ্জিনিয়ার, অ্যাসিস্ট্যান্ট প্রোগ্রামার বা ডেটা অ্যানালিস্ট চাকরি",
                  "e.g. Assistant Programmer, software engineer, or data analyst roles in Dhaka",
                )}
              />
            </label>
            <label>
              {t("কতক্ষণ পর পর খুঁজবে", "Search cadence")}
              <select
                name="cadence_hours"
                value={cadenceHours}
                onChange={(e) => setCadenceHours(Number(e.target.value))}
              >
                <option value={6}>{t("প্রতি ৬ ঘণ্টা", "Every 6 hours")}</option>
                <option value={12}>
                  {t("প্রতি ১২ ঘণ্টা", "Every 12 hours")}
                </option>
                <option value={24}>
                  {t("প্রতি ২৪ ঘণ্টা", "Every 24 hours")}
                </option>
                <option value={72}>
                  {t("প্রতি ৩ দিন (৭২ ঘণ্টা)", "Every 3 days (72h)")}
                </option>
              </select>
            </label>
            <label className="check">
              <input
                type="checkbox"
                checked={includeSocial}
                onChange={(e) => setIncludeSocial(e.target.checked)}
              />
              {t(
                "পাবলিক সোশ্যাল পোস্ট অন্তর্ভুক্ত করুন (Facebook / LinkedIn)",
                "Include public social posts (Facebook / LinkedIn)",
              )}
            </label>
            {watchesCount >= watchesLimit && (
              <small className="caution">
                {t(
                  "আপনার প্ল্যানের সর্বোচ্চ AI ওয়াচ সীমা পূর্ণ হয়েছে।",
                  "You have reached your plan's AI watch limit.",
                )}
              </small>
            )}
            <button
              className="primary"
              type="submit"
              disabled={busy || watchesCount >= watchesLimit}
            >
              <Plus />
              {t("AI ওয়াচ তৈরি করুন", "Create AI watch")}
            </button>
          </form>
        </>
      )}
      {notice && <small className="green">{notice}</small>}
      {feedback}
    </div>
  );
}

export function EmployerPostForm({
  t,
  done,
}: {
  t: Translate;
  done: () => void;
}) {
  const [title, setTitle] = useState("");
  const [org, setOrg] = useState("");
  const [sector, setSector] = useState<"private" | "govt">("private");
  const [deadline, setDeadline] = useState("");
  const [url, setUrl] = useState("");
  const [locationVal, setLocationVal] = useState("");
  const [details, setDetails] = useState("");
  const [contactEmail, setContactEmail] = useState("");
  const [submitted, setSubmitted] = useState(false);
  const { busy, run, feedback } = useAction();

  const minDate = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Dhaka",
  }).format(new Date());

  function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    void run(async () => {
      await api("employer/post", "POST", {
        title: title.trim(),
        org: org.trim(),
        sector,
        deadline,
        url: url.trim(),
        location: locationVal.trim(),
        info: details.trim(),
        contact_email: contactEmail.trim(),
      });
      setSubmitted(true);
    });
  }

  if (submitted) {
    return (
      <div className="form">
        <div className="heading">
          <div className="stamp">
            <Check />
          </div>
          <h2 id="modal-heading">
            {t("বিজ্ঞপ্তি যাচাইয়ের জন্য জমা হয়েছে", "Job submitted for review")}
          </h2>
        </div>
        <div className="callout">
          <strong>{title}</strong>
          <span>{org}</span>
          <small>
            {t(
              "আপনার বিজ্ঞপ্তিটি অ্যাডমিন যাচাইয়ের জন্য কিউতে যুক্ত হয়েছে। অনুমোদনের পরপরই এটি JobWatch BD-এর তালিকায় প্রকাশিত হবে এবং যোগ্য প্রার্থীদের কাছে পৌঁছে যাবে।",
              "Your job posting has been queued for Admin verification. Once approved, it will go live on JobWatch BD and alert matched candidates.",
            )}
          </small>
        </div>
        <button type="button" className="primary" onClick={done}>
          {t("বন্ধ করুন", "Done")}
        </button>
      </div>
    );
  }

  return (
    <form className="form" onSubmit={submit}>
      <div className="heading">
        <div className="stamp">
          <BriefcaseBusiness />
        </div>
        <h2 id="modal-heading">
          {t("বিনামূল্যে চাকরি পোস্ট করুন", "Post a job free")}
        </h2>
      </div>
      <p>
        {t(
          "নিয়োগদাতা, এইচআর বা স্টার্টআপের জন্য বিনামূল্যে বিজ্ঞপ্তি জমা দিন। অ্যাডমিন যাচাইয়ের পর এটি প্রকাশিত হবে।",
          "Free direct posting for employers, HR teams, and startups. Submissions are verified by an administrator before going live.",
        )}
      </p>
      <label>
        {t("পদের নাম", "Role title")}
        <input
          required
          name="title"
          maxLength={200}
          value={title}
          onChange={(e) => setTitle(e.target.value)}
          placeholder={t(
            "যেমন: সিনিয়র সফটওয়্যার ইঞ্জিনিয়ার",
            "e.g. Senior Software Engineer",
          )}
        />
      </label>
      <label>
        {t("প্রতিষ্ঠান বা কোম্পানি", "Organization / Company")}
        <input
          required
          name="org"
          maxLength={200}
          value={org}
          onChange={(e) => setOrg(e.target.value)}
          placeholder={t("প্রতিষ্ঠানের নাম", "Company or organization name")}
        />
      </label>
      <div className="cols">
        <label>
          {t("চাকরির ধরন", "Sector")}
          <select
            name="sector"
            value={sector}
            onChange={(e) => setSector(e.target.value as "private" | "govt")}
          >
            <option value="private">{t("বেসরকারি", "Non-government")}</option>
            <option value="govt">{t("সরকারি", "Government")}</option>
          </select>
        </label>
        <label>
          {t("আবেদনের শেষ তারিখ", "Deadline")}
          <input
            required
            type="date"
            name="deadline"
            min={minDate}
            value={deadline}
            onChange={(e) => setDeadline(e.target.value)}
          />
        </label>
      </div>
      <div className="cols">
        <label>
          {t("আবেদনের লিংক (ঐচ্ছিক, HTTPS)", "Application URL (optional HTTPS)")}
          <input
            type="url"
            name="url"
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder="https://…"
          />
        </label>
        <label>
          {t("কর্মস্থল (ঐচ্ছিক)", "Location (optional)")}
          <input
            name="location"
            maxLength={120}
            value={locationVal}
            onChange={(e) => setLocationVal(e.target.value)}
            placeholder={t("ঢাকা / রিমোট", "Dhaka / Remote")}
          />
        </label>
      </div>
      <label>
        {t(
          "চাকরির বিবরণ বা ফেসবুক পোস্টের লেখা",
          "Job details or pasted Facebook post text",
        )}
        <textarea
          required
          name="info"
          rows={4}
          maxLength={4000}
          value={details}
          onChange={(e) => setDetails(e.target.value)}
          placeholder={t(
            "যোগ্যতা, অভিজ্ঞতা, বেতন ও আবেদনের নিয়ম লিখুন বা ফেসবুক পোস্টের লেখা পেস্ট করুন…",
            "Include qualifications, experience, salary range, and how to apply — or paste your Facebook hiring post…",
          )}
        />
      </label>
      <label>
        {t("নিয়োগদাতার যোগাযোগ ইমেইল", "Recruiter contact email")}
        <input
          required
          type="email"
          name="contact_email"
          maxLength={160}
          value={contactEmail}
          onChange={(e) => setContactEmail(e.target.value)}
          placeholder="hr@company.com"
        />
      </label>
      {feedback}
      <button className="primary" type="submit" disabled={busy}>
        <Send />
        {busy
          ? t("জমা দেওয়া হচ্ছে…", "Submitting…")
          : t("যাচাইয়ের জন্য জমা দিন", "Submit for verification")}
      </button>
    </form>
  );
}

export function ClipperSection({
  s,
  t,
  reload,
}: {
  s: State;
  t: Translate;
  reload: () => Promise<void>;
}) {
  const [token, setToken] = useState("");
  const [copied, setCopied] = useState(false);
  const { busy, run, feedback } = useAction();
  const active = Boolean(s.clipper_configured || token);

  function generate() {
    setCopied(false);
    void run(async () => {
      const res = await api<{ ok?: boolean; token: string }>(
        "clipper/token",
        "POST",
      );
      setToken(res.token || "");
      await reload();
    });
  }

  function revoke() {
    if (
      !confirm(
        t(
          "ব্রাউজার ক্লিপার টোকেনটি বাতিল করবেন? এক্সটেনশন আর কাজ করবে না।",
          "Revoke your browser clipper token? Connected extensions will stop working.",
        ),
      )
    )
      return;
    setCopied(false);
    void run(async () => {
      await api("clipper/token", "DELETE");
      setToken("");
      await reload();
    });
  }

  async function copyToken() {
    if (!token) return;
    try {
      await navigator.clipboard.writeText(token);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2600);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="subsection">
      <div className="line flush">
        <span className="heading">
          <KeyRound className="green" />
          <strong>
            {t("ব্রাউজার ক্লিপার (Chrome / Edge)", "Browser Clipper (Chrome / Edge)")}
          </strong>
        </span>
        <span className={"tag " + (active ? "scout" : "personal")}>
          {active ? t("সক্রিয়", "Active") : t("বন্ধ", "Not set")}
        </span>
      </div>
      <small>
        {t(
          "ফেসবুক গ্রুপ বা লিংকডইন থেকে ১ ক্লিকে চাকরি সেভ করতে ক্রোম/এজ এক্সটেনশনে এই ব্যক্তিগত টোকেন ব্যবহার করুন।",
          "Paste this personal token into the JobWatch BD Chrome/Edge extension to clip posts from Facebook groups or LinkedIn in 1 click.",
        )}
      </small>
      {token && (
        <div className="callout">
          <small>
            {t(
              "টোকেনটি শুধু একবার দেখানো হচ্ছে — এখনই কপি করে এক্সটেনশনের সেটিংসে পেস্ট করুন।",
              "Shown once only — copy now and paste into the JobWatch BD Chrome extension popup.",
            )}
          </small>
          <div className="tokenrow">
            <code className="tokenbox">{token}</code>
            <button type="button" className="compact" onClick={() => void copyToken()}>
              {copied ? <Check /> : <Copy />}
              {copied ? t("কপি হয়েছে", "Copied") : t("কপি", "Copy")}
            </button>
          </div>
        </div>
      )}
      {feedback}
      <div className="watchactions">
        <button
          type="button"
          className="soft"
          disabled={busy}
          onClick={generate}
        >
          <KeyRound />
          {active
            ? t("নতুন টোকেন তৈরি করুন", "Rotate token")
            : t("ক্লিপার টোকেন তৈরি করুন", "Generate token")}
        </button>
        {active && (
          <button
            type="button"
            className="danger"
            disabled={busy}
            onClick={revoke}
          >
            <Trash2 />
            {t("টোকেন বাতিল করুন", "Revoke")}
          </button>
        )}
      </div>
    </div>
  );
}
