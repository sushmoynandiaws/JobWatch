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
  origin_kind?: string;
  trust?: string;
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
};
export type Plan = {
  id: string;
  email: boolean;
  telegram: boolean;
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
  origin?: "manual" | "auto";
  nudge_stage?: string | null;
};
export type SavedStatus =
  | "saved"
  | "preparing"
  | "applied"
  | "interview"
  | "dismissed";
export type SavedMeta = {
  status: SavedStatus;
  note: string;
  updated: number;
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
export type State = {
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
  ai: { gateway: string; indexed: number };
  config: {
    email: boolean;
    telegram: boolean;
    search?: boolean;
    search_provider?: string;
  };
  sources: SourceItem[];
};
export type Controls = {
  users: User[];
  audit: { actor: string; action: string; created: number }[];
  delivery: { channel: string; status: string; count: number }[];
  submissions?: SubmissionItem[];
  scout_stats?: ScoutStats;
};
export type Translate = (bn: string, en: string) => string;
export const SAVED_STATUSES: SavedStatus[] = [
  "saved",
  "preparing",
  "applied",
  "interview",
  "dismissed",
];
export function savedStatusLabel(status: SavedStatus, t: Translate) {
  switch (status) {
    case "preparing":
      return t("প্রস্তুতি চলছে", "Preparing");
    case "applied":
      return t("আবেদন করা হয়েছে", "Applied");
    case "interview":
      return t("সাক্ষাৎকার", "Interview");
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
  Operations: "অপারেশনস",
};
export function subjectLabel(subject: string, t: Translate) {
  return Object.hasOwn(bnSubjects, subject)
    ? t(bnSubjects[subject], subject)
    : subject;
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
    if (!response.ok) throw Error("Request failed");
  }
  if (!response.ok) {
    const detail = json.detail;
    throw Error(
      Array.isArray(detail) && detail[0]?.msg
        ? String(detail[0].msg)
        : typeof detail === "string" && detail
          ? detail
          : "Request failed",
    );
  }
  return json as T;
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
