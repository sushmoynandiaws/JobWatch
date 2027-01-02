export type Job = {
  id: string;
  title: string;
  org: string;
  info: string;
  url: string;
  location: string;
  source: string;
  grade: number | null;
  sector: string;
  deadline: string;
  closes: number | null;
  reasons: string[];
  review: string[];
  blocked: string[];
  scope?: "public" | "personal";
  expired?: boolean;
  origin_kind?: string;
  trust?: string;
  trust_tier?: "official" | "portal" | "social";
  also_seen_on?: { source: string; url: string }[];
  scam_flags?: string[];
  score?: number;
  missing_skills?: string[];
  age_status?: {
    eligible: boolean | null;
    age_years: number | null;
    age_months: number | null;
    min_age?: number | null;
    under_min?: boolean;
    max_age: number | null;
    cutoff: string | null;
  } | null;
  raw_excerpt?: string | null;
  pdf: {
    status?: "evidence" | "review" | "error" | "no_attachment";
    method?: "PDF" | "OCR" | "HTML";
    ai_fact?: string;
    attachments?: number;
    methods?: string[];
    partial?: boolean;
    unsupported?: boolean;
    multiple_roles?: boolean;
    url?: string;
    page?: number;
    quote?: string;
    confidence?: number;
    conflict?: boolean;
    truncated?: boolean;
    gateway?: string;
  };
  first_seen: number;
  work_mode?: "" | "remote" | "hybrid" | "onsite";
  seniority?: "" | "intern" | "fresher" | "mid" | "senior";
  salary_text?: string;
  liveness?: "fresh" | "active" | "stale" | "dead";
  categories?: string[];
};
export type Profile = {
  subjects: string[];
  grade: number;
  sector: string;
  location: string;
  keywords: string[];
  alerts: boolean;
  degree?: string;
  cgpa?: number | null;
  experience?: number | null;
  review_alerts?: boolean;
  goal_prompt?: string;
  auto_remind?: boolean;
  briefing_mode?: "off" | "daily" | "weekly";
  briefing_hour?: number;
  birth_date?: string;
  age_quota?: "general" | "freedom_fighter" | "disabled" | "departmental";
  skills?: string[];
};
export type Plan = {
  id: string;
  email: boolean;
  telegram: boolean;
  push?: boolean;
  reminder_limit: number;
  agent_runs_per_day: number;
  ai_watches_limit: number;
  social_captures_per_day: number;
  auto_reminders: boolean;
  briefings: boolean;
};
export type Reminder = {
  id: number;
  job_id: string;
  title: string;
  org: string;
  due: number;
  status: string;
  origin?: "manual" | "auto" | "exam";
  nudge_stage?: string | null;
};
export type SavedStatus =
  | "saved"
  | "preparing"
  | "applied"
  | "exam"
  | "interview"
  | "offer"
  | "dismissed";
export type SavedMeta = {
  status: SavedStatus;
  note: string;
  updated: number;
  exam_date?: string | null;
  roll_no?: string;
};
export type SavedStatusPayload = {
  status: SavedStatus;
  note?: string;
  exam_date?: string | null;
  roll_no?: string;
};
export type SemanticSearchHit = {
  job_id: string;
  score: number;
};
export type SemanticSearchResponse = {
  enabled: boolean;
  backend: string;
  hits: SemanticSearchHit[];
};
export type EligibilityQaResponse = {
  verdict: "eligible" | "likely" | "check" | "ineligible";
  summary: string;
  matched: string[];
  gaps: string[];
  tip: string;
  score: number;
  source: "ai" | "deterministic";
  cached?: boolean;
};
export type AgentWatch = {
  id: number;
  name: string;
  prompt: string;
  queries: string[];
  include_social: boolean;
  cadence_hours: number;
  enabled: boolean;
  last_run: number | null;
  next_run: number | null;
  last_status: string | null;
  last_found: number;
  created: number;
};
export type Quotas = {
  agent_runs_used: number;
  agent_runs_limit: number;
  social_captures_used: number;
  social_captures_limit: number;
  ai_watches_used: number;
  ai_watches_limit: number;
  auto_reminders?: boolean;
  briefings?: boolean;
};
export type SourceItem = {
  name: string;
  url: string;
  error: string | null;
  count: number;
  checked: number;
  success: number | null;
  kind?: string;
  enabled?: boolean;
  sector?: string;
  interval_min?: number;
  custom?: boolean;
  config?: Record<string, unknown>;
  next_due?: number | null;
  bandit_rate?: number | null;
  running?: boolean;
  failures?: number;
  resume_at?: number | null;
  pagination?: { next_page: number; total_pages: number } | null;
};
export type SubmissionItem = {
  id: number;
  user_id: number;
  user_email: string;
  job_id: string;
  title: string;
  org: string;
  sector: string;
  deadline: string;
  url: string;
  info: string;
  raw_excerpt: string | null;
  status: string;
  created: number;
  kind?: "community" | "employer";
  submitter?: string;
  scam_flags?: string[];
};
export type RadarTopic = {
  id: number;
  name: string;
  query: string;
  sector: string;
  include_social: boolean;
  cadence_hours: number;
  enabled: boolean;
  last_run: number | null;
  next_run: number | null;
  last_status: string | null;
  last_found: number;
  total_found: number;
};
export type SourcePreset = {
  name: string;
  kind: string;
  url: string;
  sector: string;
  interval_min: number;
  config: Record<string, unknown>;
  description: string;
};
export type LiveSearchResult = {
  ok: boolean;
  found: number;
  jobs: {
    id: string;
    title: string;
    org: string;
    deadline: string;
    url: string;
    source: string;
    trust_tier: string;
  }[];
  providers_used: string[];
  warnings: string[];
};
export type ScoutRun = {
  id: number;
  watch_id?: number | null;
  user_id: number;
  trigger?: string;
  status: string;
  queries_used: number;
  pages_read: number;
  jobs_found: number;
  error: string | null;
  started: number;
  finished?: number | null;
};
export type ScoutStats = {
  provider: string;
  configured: boolean;
  queries_today: number;
  daily_budget: number;
  runs_today?: number;
  active_watches: number;
  recent_runs: ScoutRun[];
};
export type WatchRunResult = {
  ok: boolean;
  run: ScoutRun;
  watch: AgentWatch;
};
export type SourceTestSample = {
  title: string;
  org: string;
  deadline: string;
  url: string;
  location: string;
  info: string;
  grade: number | null;
};
export type SourceTestResult = {
  ok: boolean;
  items: SourceTestSample[];
  total: number;
  warnings: string[];
};
export type CaptureResult = {
  ok?: boolean;
  job?: Job;
  warnings?: string[];
  auto_reminders_armed?: number;
  submission_id?: number | null;
};
export type CvParseFields = {
  degree?: string;
  cgpa?: number | null;
  experience?: number | null;
  subjects?: string[];
  skills?: string[];
  location?: string;
};
export type CvParseResult = CvParseFields & {
  ok?: boolean;
  suggested?: CvParseFields;
  profile?: CvParseFields;
  warnings?: string[];
  pages_read?: number;
};
export type CoverLetterResult = {
  ok?: boolean;
  subject?: string;
  body?: string;
  draft?: string;
  text?: string;
  ai_used?: boolean;
};
export type BoardSubmitResponse = {
  ok: boolean;
  source: { name: string; kind: string; url: string; count: number };
  ingested: number;
  detected: string;
};
export type PublicStatsResponse = {
  data: {
    open_jobs: number;
    fresh_24h: number;
    active_sources: number;
    by_sector: Record<string, number>;
    by_work_mode: Record<string, number>;
    by_seniority: Record<string, number>;
    vector_jobs: number;
    vector_backend: string;
  };
  meta: { updated_at: number };
};
export type User = {
  id: number;
  name: string;
  email: string;
  admin: boolean;
  active: boolean;
  plan: string;
  pro_until: number | null;
  profile: Profile;
  mail_on: boolean;
  tg_on: boolean;
  push_on?: boolean;
  push_devices?: number;
};
export type Notice = {
  id: number;
  kind: string;
  title: string;
  body: string;
  seen: boolean;
  delivery: Record<string, string>;
  job_id: string | null;
  created: number;
};
export type AdPosition = "banner" | "inline" | "left" | "right";
export type AdSlot = {
  campaign?: string;
  position: AdPosition;
  status: "open" | "paused" | "live" | "closed";
  price: number | null;
  brand?: string;
  message?: string;
  url?: string;
  logo?: string;
  until?: string | null;
};
export type State = {
  sponsorship?: AdSlot[];
  user?: User;
  jobs: Job[];
  saved?: string[];
  saved_meta?: Record<string, SavedMeta>;
  watches?: AgentWatch[];
  quotas?: Quotas;
  reminders?: Reminder[];
  notices?: Notice[];
  subjects: string[];
  plans: Plan[];
  minutes: number;
  syncing: boolean;
  ai: {
    gateway: string;
    indexed: number;
    vector_jobs?: number;
    vector_backend?: string;
  };
  config: {
    email: boolean;
    telegram: boolean;
    push?: boolean;
    vapid_public_key?: string;
    google_auth?: boolean;
    search?: boolean;
    search_provider?: string;
    search_providers?: string[];
    radar_enabled?: boolean;
    vector_rag?: boolean;
    live_sse?: boolean;
    exa_webhook?: boolean;
    websub?: boolean;
  };
  clipper_configured?: boolean;
  sources: SourceItem[];
};
export type Controls = {
  users: User[];
  audit: { actor: string; action: string; created: number }[];
  delivery: { channel: string; status: string; count: number }[];
  submissions?: SubmissionItem[];
  scout_stats?: ScoutStats;
  radar_topics?: RadarTopic[];
};
export type Translate = (bn: string, en: string) => string;
export const SAVED_STATUSES: SavedStatus[] = [
  "saved",
  "preparing",
  "applied",
  "exam",
  "interview",
  "offer",
  "dismissed",
];
export function savedStatusLabel(status: SavedStatus, t: Translate) {
  switch (status) {
    case "preparing":
      return t("প্রস্তুতি", "Preparing");
    case "applied":
      return t("আবেদন করা", "Applied");
    case "exam":
      return t("পরীক্ষা", "Exam");
    case "interview":
      return t("ভাইভা", "Interview");
    case "offer":
      return t("অফার", "Offer");
    case "dismissed":
      return t("বাদ দেওয়া", "Skipped");
    default:
      return t("সেভ করা", "Saved");
  }
}
export function isHttpUrl(url?: string | null) {
  return Boolean(url && /^https?:\/\//i.test(url.trim()));
}
const bnDigits = ["০", "১", "২", "৩", "৪", "৫", "৬", "৭", "৮", "৯"];
export function toBnDigits(value: number | string) {
  return String(value).replace(/\d/g, (d) => bnDigits[Number(d)]);
}
export function watchStatusLabel(status: string, t: Translate) {
  switch (status) {
    case "ok":
      return t("সম্পন্ন", "OK");
    case "error":
      return t("ত্রুটি", "Error");
    case "budget_exceeded":
      return t("দৈনিক সীমা শেষ", "Budget exceeded");
    case "running":
      return t("চলছে", "Running");
    default:
      return status;
  }
}
export function captureWarningLabel(code: string, t: Translate) {
  switch (code) {
    case "no_deadline":
      return t(
        "পোস্টে আবেদনের শেষ তারিখ পাওয়া যায়নি। অস্থায়ীভাবে ১৪ দিন পরের তারিখ ধরা হয়েছে — মূল পোস্ট দেখে নিশ্চিত করুন।",
        "No application deadline was found in the post. A tentative +14 day date was set — please confirm from the original post.",
      );
    case "low_ocr_confidence":
      return t(
        "ছবির লেখা অস্পষ্ট ছিল, তাই OCR-এ ভুল থাকতে পারে। পদ, প্রতিষ্ঠান ও তারিখ মিলিয়ে নিন।",
        "OCR confidence was low on the image. Please verify the extracted title, employer, and deadline.",
      );
    case "login_wall":
      return t(
        "লিংকটি লগইন ছাড়া পড়া যায়নি। পুরো তথ্যের জন্য পোস্টের লেখা পেস্ট করুন বা স্ক্রিনশট দিন।",
        "The link required sign-in to read. Paste the post text or upload a screenshot for complete details.",
      );
    case "url_unreadable":
      return t(
        "দেওয়া লিংকটি পড়া যায়নি। পোস্টের লেখা বা স্ক্রিনশট ব্যবহার করুন।",
        "Could not read the provided URL. Try pasting the post text or uploading a screenshot.",
      );
    case "no_url":
      return t(
        "পোস্টে আবেদনের কোনো ওয়েব লিংক পাওয়া যায়নি।",
        "No application web link was found in the post.",
      );
    default:
      return code;
  }
}
const bnSubjects: Record<string, string> = {
  "Finance / Accounting": "অর্থ ও হিসাবরক্ষণ",
  "Business / Marketing": "ব্যবসা ও বিপণন",
  Education: "শিক্ষা",
  Health: "স্বাস্থ্য",
  Engineering: "প্রকৌশল",
  "Human resources": "মানবসম্পদ",
  Agriculture: "কৃষি",
  Law: "আইন",
  "Design / Media": "ডিজাইন ও গণমাধ্যম",
  "Social sciences": "সামাজিক বিজ্ঞান",
  Science: "বিজ্ঞান",
  "Arts / Humanities": "কলা ও মানবিক",
  Environment: "পরিবেশ",
  "Hospitality / Tourism": "আতিথেয়তা ও পর্যটন",
  "Skilled trades": "কারিগরি পেশা",
  "Transport / Security": "পরিবহন ও নিরাপত্তা",
  "Office support": "অফিস সহায়তা",
  "Textile / RMG": "টেক্সটাইল ও গার্মেন্টস",
  Operations: "অপারেশনস",
};
export function subjectLabel(subject: string, t: Translate) {
  return Object.hasOwn(bnSubjects, subject)
    ? t(bnSubjects[subject], subject)
    : subject;
}
export function scamFlagLabel(code: string, t: Translate) {
  switch (code) {
    case "payment_fee_demand":
    case "fee_demand":
    case "mobile_money_fee":
    case "bkash_fee":
      return t(
        "আবেদন বা রেজিস্ট্রেশন ফি চাওয়ার ইঙ্গিত পাওয়া গেছে",
        "Possible upfront fee or mobile-money request detected",
      );
    case "unrealistic_income_spam":
    case "unrealistic_income":
    case "daily_income_lure":
      return t(
        "অস্বাভাবিক দৈনিক আয়ের প্রলোভন পাওয়া গেছে",
        "Unrealistic daily income claim detected",
      );
    case "mlm_referral":
      return t(
        "এমএলএম বা রেফারেল স্কিমের ইঙ্গিত রয়েছে",
        "Possible MLM or referral-recruitment pattern",
      );
    case "missing_employer":
      return t(
        "প্রতিষ্ঠানের নাম বা অফিশিয়াল যোগাযোগ স্পষ্ট নয়",
        "Employer identity or official contact is unclear",
      );
    case "shady_shortlink":
    case "shady_link":
    case "shortener_link":
      return t(
        "সন্দেহজনক বা শর্ট লিংক ব্যবহার করা হয়েছে",
        "Suspicious or shortened external link detected",
      );
    case "personal_contact_only":
      return t(
        "শুধু ব্যক্তিগত নম্বর বা হোয়াটসঅ্যাপ/টেলিগ্রাম যোগাযোগ রয়েছে",
        "Uses personal phone/WhatsApp/Telegram contact only",
      );
    default:
      return code.replace(/_/g, " ");
  }
}
export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}
export async function api<T = unknown>(
  path: string,
  method = "GET",
  data?: unknown,
  timeoutMs = 25000,
): Promise<T> {
  const response = await fetch("/api/" + path, {
    method,
    headers: { "Content-Type": "application/json", "X-JobWatch": "1" },
    body: data === undefined ? undefined : JSON.stringify(data),
    signal: AbortSignal.timeout(timeoutMs),
  });
  let json: Record<string, unknown> = {};
  try {
    json = await response.json();
  } catch {
    if (!response.ok) throw new ApiError("Request failed", response.status);
  }
  if (!response.ok) {
    const detail = json.detail;
    const msg =
      Array.isArray(detail) && detail[0]?.msg
        ? String(detail[0].msg)
        : typeof detail === "string" && detail
          ? detail
          : "Request failed";
    throw new ApiError(msg, response.status);
  }
  return json as T;
}
let lastStateEtag = "";

export function resetStateEtag() {
  lastStateEtag = "";
}

export async function fetchState(force = false): Promise<State | null> {
  const headers: Record<string, string> = { "X-JobWatch": "1" };
  if (!force && lastStateEtag) {
    headers["If-None-Match"] = lastStateEtag;
  }
  const response = await fetch("/api/state", {
    method: "GET",
    headers,
    signal: AbortSignal.timeout(25000),
  });
  if (response.status === 304) {
    return null;
  }
  let json: Record<string, unknown> = {};
  try {
    json = await response.json();
  } catch {
    if (!response.ok) throw new ApiError("Request failed", response.status);
  }
  if (!response.ok) {
    const detail = json.detail;
    throw new ApiError(
      typeof detail === "string" && detail ? detail : "Request failed",
      response.status,
    );
  }
  const etag = response.headers.get("etag") || "";
  if (etag) lastStateEtag = etag;
  return json as State;
}

export type JobDetailExtra = {
  id: string;
  raw_excerpt?: string | null;
  pdf: Job["pdf"];
};

export function fetchJobDetail(jobId: string): Promise<JobDetailExtra> {
  return api<JobDetailExtra>(`jobs/${encodeURIComponent(jobId)}/detail`);
}

export async function semanticSearch(
  q: string,
  sector: string,
  signal?: AbortSignal,
): Promise<SemanticSearchResponse> {
  const params = new URLSearchParams({ q, sector });
  const response = await fetch("/api/search/semantic?" + params.toString(), {
    method: "GET",
    headers: { "X-JobWatch": "1" },
    signal: signal ?? AbortSignal.timeout(15000),
  });
  let json: Record<string, unknown> = {};
  try {
    json = await response.json();
  } catch {
    if (!response.ok) throw new ApiError("Request failed", response.status);
  }
  if (!response.ok) {
    const detail = json.detail;
    throw new ApiError(
      typeof detail === "string" && detail ? detail : "Request failed",
      response.status,
    );
  }
  return json as SemanticSearchResponse;
}
export function checkEligibilityQa(
  jobId: string,
  question: string,
  lang: "bn" | "en",
): Promise<EligibilityQaResponse> {
  return api<EligibilityQaResponse>(
    `jobs/${encodeURIComponent(jobId)}/eligibility-qa`,
    "POST",
    { question, lang },
    45000,
  );
}
export function backfillVectors(): Promise<{
  ok?: boolean;
  started?: boolean;
  running?: boolean;
  embedded?: number;
  remaining?: number;
}> {
  return api("admin/vectors/backfill", "POST");
}
export function submitCompanyBoard(
  url: string,
  name?: string,
): Promise<BoardSubmitResponse> {
  const cleanName = name?.trim();
  return api<BoardSubmitResponse>(
    "boards/submit",
    "POST",
    cleanName ? { url: url.trim(), name: cleanName } : { url: url.trim() },
    45000,
  );
}
export const datetime = (v: number) =>
  new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Dhaka",
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    hour12: true,
  }).format(v * 1000);
export const dateLabel = (s: string) => {
  if (!s || Number.isNaN(Date.parse(s))) return s || "—";
  return new Intl.DateTimeFormat("en-GB", {
    dateStyle: "medium",
    timeZone: "Asia/Dhaka",
  }).format(new Date(s));
};
export const browserOn = (id: number) =>
  "Notification" in window &&
  Notification.permission === "granted" &&
  localStorage.getItem("notify:" + id) === "1";
export async function showNotice(id: number, n: Notice) {
  const tag = "jobwatch-" + id + "-" + n.id;
  const options = { body: n.body.slice(0, 190), icon: "/brand.svg", tag };
  if ("serviceWorker" in navigator) {
    await navigator.serviceWorker.register("/sw.js");
    const sw = await navigator.serviceWorker.ready;
    await sw.showNotification(n.title, options);
  } else {
    const notice = new Notification(n.title, options);
    notice.onclick = () => {
      window.focus();
      location.hash = "inbox";
    };
  }
}
function utcStamp(ms: number) {
  return new Date(ms)
    .toISOString()
    .replace(/[-:]/g, "")
    .replace(/\.\d{3}Z$/, "Z");
}
function calendarWindow(job: Job) {
  let startMs = job.closes
    ? job.closes * 1000
    : Date.parse(job.deadline + "T09:00:00+06:00");
  if (Number.isNaN(startMs)) startMs = Date.now() + 86400_000;
  return { start: utcStamp(startMs), end: utcStamp(startMs + 1800_000) };
}
export function googleCalendarUrl(job: Job): string {
  const { start, end } = calendarWindow(job);
  const details = [
    job.org,
    job.info,
    isHttpUrl(job.url) ? "Source: " + job.url : "",
  ]
    .filter(Boolean)
    .join("\n\n");
  const params = new URLSearchParams({
    action: "TEMPLATE",
    text: `Deadline: ${job.title} (${job.org})`,
    dates: `${start}/${end}`,
    details,
  });
  if (job.location) params.set("location", job.location);
  return "https://calendar.google.com/calendar/render?" + params.toString();
}
function icsEscape(v: string) {
  return v
    .replace(/\\/g, "\\\\")
    .replace(/\r?\n/g, "\\n")
    .replace(/([,;])/g, "\\$1");
}
export function downloadIcs(job: Job): void {
  const { start, end } = calendarWindow(job);
  const safeUrl = isHttpUrl(job.url) ? job.url.replace(/[\r\n]+/g, "") : "";
  const desc = [job.org, job.info, safeUrl].filter(Boolean).join("\n");
  const lines = [
    "BEGIN:VCALENDAR",
    "VERSION:2.0",
    "PRODID:-//JobWatch BD//Deadline Calendar//EN",
    "BEGIN:VEVENT",
    `UID:${job.id}@jobwatch.bd`,
    `DTSTAMP:${utcStamp(Date.now())}`,
    `DTSTART:${start}`,
    `DTEND:${end}`,
    `SUMMARY:${icsEscape(`Deadline: ${job.title} (${job.org})`)}`,
    `DESCRIPTION:${icsEscape(desc)}`,
    ...(job.location ? [`LOCATION:${icsEscape(job.location)}`] : []),
    ...(safeUrl ? [`URL:${safeUrl}`] : []),
    "BEGIN:VALARM",
    "TRIGGER:-P1D",
    "ACTION:DISPLAY",
    `DESCRIPTION:${icsEscape(`Tomorrow: ${job.title}`)}`,
    "END:VALARM",
    "END:VEVENT",
    "END:VCALENDAR",
  ];
  const slug =
    job.title
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "-")
      .replace(/^-|-$/g, "")
      .slice(0, 48) || "jobwatch-deadline";
  const blob = new Blob([lines.join("\r\n") + "\r\n"], {
    type: "text/calendar;charset=utf-8",
  });
  const href = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = href;
  a.download = `${slug}.ics`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  window.setTimeout(() => URL.revokeObjectURL(href), 1000);
}
export function urlBase64ToUint8Array(
  base64String: string,
): Uint8Array<ArrayBuffer> {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const raw = atob(base64);
  const buffer = new ArrayBuffer(raw.length);
  const output = new Uint8Array(buffer);
  for (let i = 0; i < raw.length; i++) output[i] = raw.charCodeAt(i);
  return output;
}
