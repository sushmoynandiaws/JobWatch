import React, { useEffect, useState, useRef } from "react";
import { createRoot } from "react-dom/client";
import {
  AlertTriangle,
  ArrowRight,
  Bookmark,
  Bell,
  BriefcaseBusiness,
  CalendarPlus,
  Download,
  Search,
  UserRound,
  CalendarClock,
  Clock3,
  SlidersHorizontal,
  ExternalLink,
  MapPin,
  ChevronDown,
  ChevronRight,
  ChevronLeft,
  Settings2,
  LogOut,
  ShieldCheck,
  Inbox,
  Building2,
  Landmark,
  CheckCheck,
  Trash2,
  RefreshCw,
  Check,
  Copy,
  Globe,
  Plus,
  Sparkles,
  Upload,
  Send,
  Pause,
  Play,
} from "lucide-react";
import "@fontsource-variable/inter";
import "@fontsource-variable/noto-sans-bengali";
import "./style.css";
import {
  ApiError,
  api,
  browserOn,
  datetime,
  dateLabel,
  downloadIcs,
  fetchJobDetail,
  fetchState,
  googleCalendarUrl,
  isHttpUrl,
  SAVED_STATUSES,
  savedStatusLabel,
  scamFlagLabel,
  semanticSearch,
  showNotice,
  subjectLabel,
  submitCompanyBoard,
  toBnDigits,
  type JobDetailExtra,
  type LiveSearchResult,
  type SavedMeta,
  type SavedStatus,
  type SavedStatusPayload,
  type SemanticSearchHit,
  type State,
  type Job,
  type Translate,
} from "./api";
import {
  Auth,
  CaptureForm,
  Channels,
  ClipperSection,
  CoverLetterSection,
  EligibilityQaSection,
  EmployerPostForm,
  Modal,
  Preferences,
  ReminderForm,
  ResetPasswordForm,
  ScoutPanel,
  type SharedPayload,
} from "./Forms";
import { Admin } from "./Admin";
import { Ad, Booking, BookingButton } from "./Sponsors";
import { usePageView } from "./traffic";

type Panel =
  | "sponsor"
  | "login"
  | "signup"
  | "profile"
  | "settings"
  | "account"
  | "remind"
  | "detail"
  | "sources"
  | "capture"
  | "scout"
  | "employer"
  | "reset"
  | "";
const readRoute = () => location.hash.slice(1).split("?")[0] || "explore";
function readResetToken(): string {
  if (!location.hash.startsWith("#reset")) return "";
  const queryPart = location.hash.split("?")[1] || "";
  return (new URLSearchParams(queryPart).get("token") || "").trim();
}
function formatAgeBadge(
  age: NonNullable<Job["age_status"]>,
  t: Translate,
): string {
  const y = age.age_years ?? 0;
  const m = age.age_months ?? 0;
  const base = t(
    `বয়স ${toBnDigits(y)} বছর ${toBnDigits(m)} মাস`,
    `Age ${y}y ${m}m`,
  );
  if (age.eligible === false) {
    const underMin =
      Boolean(age.under_min) ||
      (typeof age.min_age === "number" && y < age.min_age);
    if (underMin) {
      const minA = age.min_age ?? 18;
      return base + t(` < ${toBnDigits(minA)} বছর`, ` < ${minA}y`);
    }
    if (age.max_age !== null) {
      return base + t(` > ${toBnDigits(age.max_age)} বছর`, ` > ${age.max_age}y`);
    }
    return base;
  }
  if (age.eligible === true && age.max_age !== null) {
    return base + t(` ≤ ${toBnDigits(age.max_age)} বছর`, ` ≤ ${age.max_age}y`);
  }
  if (age.eligible === null) {
    return base + " · " + t("কোটা অনুযায়ী যাচাই করুন", "Verify quota age rule");
  }
  return base;
}
function readShareParams(): SharedPayload | null {
  const params = new URLSearchParams(location.search);
  if (params.get("share") !== "1" && !params.has("share")) return null;
  const title = (params.get("title") || "").trim();
  let text = (params.get("text") || "").trim();
  let url = (params.get("url") || "").trim();
  if (!url && /^https?:\/\/\S+$/i.test(text)) {
    url = text;
    text = "";
  }
  history.replaceState(null, "", location.pathname + location.hash);
  if (!title && !text && !url) return null;
  return { title, text, url };
}
function ProvenanceTags({ job, t }: { job: Job; t: Translate }) {
  const isOfficial = job.trust_tier === "official";
  const isSocialTier = job.trust_tier === "social";
  const seenCount = job.also_seen_on?.length || 0;
  const hasScamFlags = Boolean(job.scam_flags?.length);
  const isScout =
    job.origin_kind === "agent_search" || job.source === "AI Web Scout";
  const isCaptured =
    job.origin_kind === "social_capture" || job.source === "Captured Post";
  const isCommunity =
    job.origin_kind === "community" || job.source === "Community Verified";
  const isPersonal = job.scope === "personal";
  const isUnverified = job.trust === "unverified";
  if (
    !isOfficial &&
    !isSocialTier &&
    !seenCount &&
    !hasScamFlags &&
    !isScout &&
    !isCaptured &&
    !isCommunity &&
    !isPersonal &&
    !isUnverified
  ) {
    return null;
  }
  return (
    <>
      {isOfficial && (
        <span className="tag official">
          <ShieldCheck />
          {t("অফিশিয়াল উৎস", "Official source")}
        </span>
      )}
      {isSocialTier && (
        <span className="tag caution">
          {t("সোশ্যাল পোস্ট · যাচাই করুন", "Social post · verify")}
        </span>
      )}
      {seenCount > 0 && (
        <span className="tag verified">
          {t(
            `${toBnDigits(seenCount + 1)}টি উৎসে পাওয়া গেছে`,
            `Seen on ${seenCount + 1} sources`,
          )}
        </span>
      )}
      {hasScamFlags && (
        <span className="tag rejected">
          <AlertTriangle />
          {t("সতর্কতা", "Caution")}
        </span>
      )}
      {isScout && (
        <span className="tag scout">{t("AI ওয়েব স্কাউট", "AI Web Scout")}</span>
      )}
      {isCaptured && (
        <span className="tag capture">
          {t("ক্যাপচার করা পোস্ট", "Captured Post")}
        </span>
      )}
      {isCommunity && (
        <span className="tag verified">
          {t("কমিউনিটি যাচাইকৃত", "Community Verified")}
        </span>
      )}
      {isPersonal && (
        <span className="tag personal">{t("ব্যক্তিগত", "Personal")}</span>
      )}
      {isUnverified && (
        <span className="tag caution">{t("অযাচাইকৃত", "Unverified")}</span>
      )}
    </>
  );
}
function FacetTags({ job, t }: { job: Job; t: Translate }) {
  const isFresh = job.liveness === "fresh";
  const isStale = job.liveness === "stale";
  const isRemote = job.work_mode === "remote";
  const isHybrid = job.work_mode === "hybrid";
  const isFresher = job.seniority === "fresher";
  const isIntern = job.seniority === "intern";
  const salary = job.salary_text?.trim() || "";
  if (
    !isFresh &&
    !isStale &&
    !isRemote &&
    !isHybrid &&
    !isFresher &&
    !isIntern &&
    !salary
  ) {
    return null;
  }
  return (
    <>
      {isFresh && <span className="tag fresh">{t("তাজা", "Fresh")}</span>}
      {isStale && (
        <span className="tag stale">
          {t("সম্ভাব্য পুরোনো", "Possibly stale")}
        </span>
      )}
      {isRemote && <span className="tag capture">{t("রিমোট", "Remote")}</span>}
      {isHybrid && (
        <span className="tag capture">{t("হাইব্রিড", "Hybrid")}</span>
      )}
      {isFresher && (
        <span className="tag personal">{t("ফ্রেশার", "Fresher")}</span>
      )}
      {isIntern && (
        <span className="tag personal">{t("ইন্টার্ন", "Intern")}</span>
      )}
      {salary && <span className="tag salary">{salary}</span>}
    </>
  );
}
function SubmitBoardSection({
  t,
  reload,
  flash,
}: {
  t: Translate;
  reload: () => Promise<void>;
  flash: (msg: string) => void;
}) {
  const [url, setUrl] = useState("");
  const [name, setName] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState("");
  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const cleanUrl = url.trim();
    if (!cleanUrl || submitting) return;
    setSubmitting(true);
    setErr("");
    try {
      const res = await submitCompanyBoard(cleanUrl, name.trim() || undefined);
      setUrl("");
      setName("");
      flash(
        t(
          `${res.source.name} যুক্ত হয়েছে · ${toBnDigits(res.ingested)}টি চাকরি`,
          `Added ${res.source.name} · ${res.ingested} jobs`,
        ),
      );
      await reload();
    } catch (error) {
      setErr((error as Error).message);
    } finally {
      setSubmitting(false);
    }
  }
  return (
    <form className="subpanel form" onSubmit={(e) => void onSubmit(e)}>
      <strong>{t("কোম্পানির বোর্ড যোগ করুন", "Submit Company Board")}</strong>
      <small>
        {t(
          "Greenhouse, Lever, Ashby, Workday বা *.teletalk.com.bd ক্যারিয়ার লিংক দিন।",
          "Paste a Greenhouse, Lever, Ashby, Workday, or *.teletalk.com.bd board URL.",
        )}
      </small>
      <label>
        {t("বোর্ডের লিংক (HTTPS)", "Board URL (HTTPS)")}
        <input
          type="url"
          required
          value={url}
          disabled={submitting}
          onChange={(e) => setUrl(e.target.value)}
          placeholder="https://boards.greenhouse.io/... | https://agency.teletalk.com.bd"
        />
      </label>
      <label>
        {t("প্রতিষ্ঠানের নাম (ঐচ্ছিক)", "Company name (optional)")}
        <input
          type="text"
          maxLength={80}
          value={name}
          disabled={submitting}
          onChange={(e) => setName(e.target.value)}
          placeholder={t(
            "ফাঁকা রাখলে স্বয়ংক্রিয়ভাবে শনাক্ত হবে",
            "Optional (auto-detected)",
          )}
        />
      </label>
      <button className="primary" type="submit" disabled={submitting}>
        <Plus />
        {submitting
          ? t("যাচাই ও যুক্ত করা হচ্ছে…", "Detecting & adding…")
          : t("কোম্পানির বোর্ড যোগ করুন", "Submit Company Board")}
      </button>
      {err && <p role="alert">{err}</p>}
    </form>
  );
}
function OpenApiMcpSection({
  t,
  flash,
}: {
  t: Translate;
  flash: (msg: string) => void;
}) {
  const [copied, setCopied] = useState(false);
  const origin = window.location.origin;
  const mcpConfig = JSON.stringify(
    { mcpServers: { "jobwatch-bd": { url: `${origin}/api/v1/mcp` } } },
    null,
    2,
  );
  const endpoints = [
    "/api/v1/jobs",
    "/api/v1/jobs/search",
    "/api/v1/stats",
    "/api/v1/mcp",
  ];
  async function copyText(text: string, msg: string, markConfig = false) {
    try {
      await navigator.clipboard.writeText(text);
      if (markConfig) {
        setCopied(true);
        window.setTimeout(() => setCopied(false), 2200);
      }
      flash(msg);
    } catch {
      flash(
        t(
          "ক্লিপবোর্ডে কপি করা যায়নি — লেখাটি ম্যানুয়ালি কপি করুন।",
          "Could not access clipboard — please copy manually.",
        ),
      );
    }
  }
  return (
    <details className="disclosure mcpbox">
      <summary>
        <span>{t("Open API ও MCP সার্ভার", "Open API & MCP")}</span>
        <ChevronDown />
      </summary>
      <div className="mcpbody">
        <small>
          {t(
            "কোনো কী ছাড়াই পাবলিক জব API এবং Claude, ChatGPT বা Cursor-এর জন্য রিড-অনলি MCP সার্ভার।",
            "Keyless public job endpoints and a read-only MCP server for Claude, ChatGPT, or Cursor.",
          )}
        </small>
        <div className="mcplinks">
          {endpoints.map((path) => {
            const full = origin + path;
            const isMcp = path === "/api/v1/mcp";
            return (
              <div className="mcplink" key={path}>
                {isMcp ? (
                  <span>POST {path}</span>
                ) : (
                  <a href={full} target="_blank" rel="noreferrer">
                    {path} <ExternalLink />
                  </a>
                )}
                <button
                  type="button"
                  className="icon"
                  aria-label={t(`${path} কপি করুন`, `Copy ${path}`)}
                  onClick={() =>
                    void copyText(
                      full,
                      t(`${path} কপি হয়েছে`, `Copied ${path}`),
                    )
                  }
                >
                  <Copy />
                </button>
              </div>
            );
          })}
        </div>
        <pre className="mcpcode">{mcpConfig}</pre>
        <button
          type="button"
          className="soft"
          onClick={() =>
            void copyText(
              mcpConfig,
              t("MCP কনফিগ কপি হয়েছে", "MCP config copied"),
              true,
            )
          }
        >
          {copied ? <Check /> : <Copy />}
          {copied
            ? t("কপি হয়েছে", "Copied")
            : t("কপি করুন", "Copy MCP config")}
        </button>
      </div>
    </details>
  );
}
type LiveFeedEntry = {
  id: string;
  title: string;
  org: string;
  source: string;
  sector: string;
  location: string;
  first_seen: number;
};

type LiveFeedRow = {
  key: string;
  jobId: string;
  title: string;
  subtitle: string;
  sector: string;
  count: number;
  orgQuery: string;
  first_seen: number;
};

function relativeAgo(ts: number, nowSec: number, bn: boolean): string {
  const diff = Math.max(1, nowSec - ts);
  if (diff < 60) {
    return bn
      ? `${toBnDigits(diff)} সেকেন্ড আগে`
      : `${diff} second${diff === 1 ? "" : "s"} ago`;
  }
  const mins = Math.floor(diff / 60);
  if (mins < 60) {
    return bn
      ? `${toBnDigits(mins)} মিনিট আগে`
      : `${mins} minute${mins === 1 ? "" : "s"} ago`;
  }
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) {
    return bn
      ? `${toBnDigits(hrs)} ঘণ্টা আগে`
      : `${hrs} hour${hrs === 1 ? "" : "s"} ago`;
  }
  const days = Math.floor(hrs / 24);
  return bn
    ? `${toBnDigits(days)} দিন আগে`
    : `${days} day${days === 1 ? "" : "s"} ago`;
}

function groupLiveFeed(
  items: LiveFeedEntry[],
  bn: boolean,
  limit = 6,
): LiveFeedRow[] {
  const sorted = [...items].sort((a, b) => b.first_seen - a.first_seen);
  const rows: LiveFeedRow[] = [];
  for (const item of sorted) {
    const prev = rows[rows.length - 1];
    const labelOrg = item.org || item.source || "JobWatch BD";
    const sameBatch =
      prev &&
      prev.orgQuery.toLowerCase() === labelOrg.toLowerCase() &&
      Math.abs(prev.first_seen - item.first_seen) <= 180;
    if (sameBatch) {
      prev.count += 1;
      prev.title = prev.orgQuery;
      prev.subtitle = bn
        ? `+${toBnDigits(prev.count)}টি নতুন পদ`
        : `+${prev.count} new roles`;
      continue;
    }
    if (rows.length >= limit) break;
    rows.push({
      key: `${item.id}-${item.first_seen}`,
      jobId: item.id,
      title: item.title,
      subtitle: item.location ? `${labelOrg} (${item.location})` : labelOrg,
      sector: item.sector,
      count: 1,
      orgQuery: labelOrg,
      first_seen: item.first_seen,
    });
  }
  return rows;
}

function JustAddedFeed({
  entries,
  paused,
  connected,
  queuedCount,
  nowSec,
  bn,
  t,
  onTogglePause,
  onPickRow,
}: {
  entries: LiveFeedEntry[];
  paused: boolean;
  connected: boolean;
  queuedCount: number;
  nowSec: number;
  bn: boolean;
  t: Translate;
  onTogglePause: () => void;
  onPickRow: (row: LiveFeedRow) => void;
}) {
  const rows = groupLiveFeed(entries, bn, 6);
  if (!rows.length) return null;
  return (
    <section
      className="justadded"
      aria-label={t("সদ্য যুক্ত চাকরি", "Just added jobs")}
    >
      <div className="jahead">
        <div className="jatitle">
          <i className={"jadot" + (connected && !paused ? " on" : "")} />
          <strong>{t("সদ্য যুক্ত", "Just added")}</strong>
          {paused && queuedCount > 0 && (
            <span className="jacount">
              +{bn ? toBnDigits(queuedCount) : queuedCount}
            </span>
          )}
        </div>
        <button
          type="button"
          className="japause"
          aria-pressed={paused}
          onClick={onTogglePause}
        >
          {paused ? <Play /> : <Pause />}
          {paused ? t("চালু করুন", "Resume") : t("বিরতি", "Pause")}
        </button>
      </div>
      <div className="jalist">
        {rows.map((row) => (
          <button
            type="button"
            key={row.key}
            className="jarow"
            onClick={() => onPickRow(row)}
          >
            <span className={"jastamp " + (row.sector || "private")}>
              {row.sector === "govt" ? <Landmark /> : <Building2 />}
            </span>
            <span className="jamain">
              <strong>{row.title}</strong>
              <small>{row.subtitle}</small>
            </span>
            <time className="jatime">
              {relativeAgo(row.first_seen, nowSec, bn)}
            </time>
          </button>
        ))}
      </div>
    </section>
  );
}

function SavedPipelineDetail({
  jobId,
  meta,
  t,
  busy,
  onSave,
}: {
  jobId: string;
  meta?: SavedMeta;
  t: Translate;
  busy: boolean;
  onSave: (payload: SavedStatusPayload) => Promise<void>;
}) {
  const [status, setStatus] = useState<SavedStatus>(meta?.status || "saved");
  const [note, setNote] = useState(meta?.note || "");
  const [examDate, setExamDate] = useState(meta?.exam_date || "");
  const [rollNo, setRollNo] = useState(meta?.roll_no || "");
  useEffect(() => {
    setStatus(meta?.status || "saved");
    setNote(meta?.note || "");
    setExamDate(meta?.exam_date || "");
    setRollNo(meta?.roll_no || "");
  }, [jobId, meta?.status, meta?.note, meta?.exam_date, meta?.roll_no]);
  const dirty =
    note !== (meta?.note || "") ||
    examDate !== (meta?.exam_date || "") ||
    rollNo !== (meta?.roll_no || "");
  const buildPayload = (nextStatus: SavedStatus): SavedStatusPayload => ({
    status: nextStatus,
    note,
    exam_date: examDate,
    roll_no: rollNo.trim(),
  });
  return (
    <div className="subsection">
      <div className="line flush">
        <strong>{t("আবেদনের ধাপ", "Application status")}</strong>
        <select
          className={"statusSelect st-" + status}
          aria-label={t("আবেদনের ধাপ", "Application status")}
          value={status}
          disabled={busy}
          onChange={(e) => {
            const nextStatus = e.target.value as SavedStatus;
            setStatus(nextStatus);
            void onSave(buildPayload(nextStatus));
          }}
        >
          {SAVED_STATUSES.map((st) => (
            <option key={st} value={st}>
              {savedStatusLabel(st, t)}
            </option>
          ))}
        </select>
      </div>
      <div className="cols">
        <label>
          {t("পরীক্ষার তারিখ", "Exam date")}
          <input
            type="date"
            aria-label={t("পরীক্ষার তারিখ", "Exam date")}
            value={examDate}
            disabled={busy}
            onChange={(e) => setExamDate(e.target.value)}
          />
        </label>
        <label>
          {t("রোল / অ্যাডমিট নোট", "Roll / Admit note")}
          <input
            type="text"
            maxLength={80}
            aria-label={t("রোল / অ্যাডমিট নোট", "Roll / Admit note")}
            value={rollNo}
            disabled={busy}
            onChange={(e) => setRollNo(e.target.value)}
            placeholder={t(
              "যেমন: রোল ১২৩৪৫, ঢাকা কলেজ",
              "e.g. Roll 12345, Dhaka College",
            )}
          />
        </label>
      </div>
      <small>
        {t(
          "পরীক্ষার ১ দিন আগে Telegram/Push রিমাইন্ডার যাবে",
          "Auto Telegram/Push reminder 1 day before exam",
        )}
      </small>
      <div className="noterow">
        <input
          aria-label={t("ব্যক্তিগত নোট", "Personal note")}
          maxLength={240}
          value={note}
          disabled={busy}
          onChange={(e) => setNote(e.target.value)}
          placeholder={t(
            "ব্যক্তিগত নোট (যেমন: কাগজপত্র তৈরি, সিলেবাস)",
            "Personal note (e.g. docs ready, syllabus)",
          )}
        />
        <button
          type="button"
          className="soft"
          disabled={busy || !dirty}
          onClick={() => void onSave(buildPayload(status))}
        >
          {t("সেভ করুন", "Save")}
        </button>
      </div>
    </div>
  );
}
function Requirements({ job, t }: { job: Job; t: Translate }) {
  const d = job.pdf;
  const labels: Record<string, string> = {
    grade: t("গ্রেড", "grade"),
    location: t("কর্মস্থল", "location"),
    degree: t("ডিগ্রি বা বিষয়", "degree or major"),
    cgpa: t("সিজিপিএ", "CGPA"),
    experience: t("অভিজ্ঞতা", "experience"),
    age: t("বয়সসীমা", "age limit"),
    ocr: t("স্ক্যান করা লেখা", "scanned text"),
    role: t("একাধিক পদের আলাদা শর্ত", "role-specific requirements"),
    semantic: t("AI-এর প্রস্তাবিত বিষয়", "AI topic suggestion"),
    document: t("মূল বিজ্ঞপ্তির শর্ত", "original notice requirements"),
    deadline: t("আবেদনের শেষ তারিখ", "application deadline"),
  };
  const format = (fields: string[]) =>
    fields.map((x) => labels[x] || x).join(", ");
  return (
    <>
      {!!job.blocked.length && (
        <b className="caution">
          {t("শর্ত মেলেনি", "Requirement not met")} · {format(job.blocked)}
        </b>
      )}
      {!!job.review.length && (
        <b className="caution">
          {t("যাচাই করুন", "Check manually")} · {format(job.review)}
        </b>
      )}
      {(d.url || d.status === "error") && (
        <section className="evidence">
          <strong>{t("মূল বিজ্ঞপ্তির তথ্য", "Circular evidence")}</strong>
          {d.status === "evidence" ? (
            <>
              <small>
                {d.method === "HTML"
                  ? t("নিয়োগের ওয়েবপেজ", "Job listing")
                  : d.method}
                {d.page ? " · " + t("পৃষ্ঠা ", "Page ") + d.page : null}
                {d.gateway === "verified" &&
                  t(" · AI উদ্ধৃতি যাচাই করা হয়েছে", " · AI quote verified")}
              </small>
              {d.ai_fact && <strong>{d.ai_fact}</strong>}
              <blockquote>{d.quote}</blockquote>
              {d.method === "OCR" && typeof d.confidence === "number" && (
                <small>
                  {t("OCR স্কোর ", "OCR score ")}
                  {d.confidence}/100 ·{" "}
                  {t(
                    "স্ক্যান করা লেখায় ভুল থাকতে পারে।",
                    "Scanned text may contain errors.",
                  )}
                </small>
              )}
            </>
          ) : (
            <p>
              {d.conflict
                ? t(
                    "গ্রেডে অমিল আছে। মূল বিজ্ঞপ্তি দেখুন।",
                    "Grade conflict. Check the original.",
                  )
                : t(
                    "এই পদের শর্ত নির্ভরযোগ্যভাবে পড়া যায়নি।",
                    "Could not verify the requirements for this position.",
                  )}
            </p>
          )}
          {d.status === "review" && d.methods?.length && (
            <small>
              {t("পড়া হয়েছে", "Read with")} · {d.methods.join(" / ")} ·{" "}
              {t("পদভিত্তিক শর্ত নিশ্চিত নয়", "Role requirements uncertain")}
            </small>
          )}
          {d.multiple_roles && (
            <small>
              {t(
                "একই বিজ্ঞপ্তিতে একাধিক পদ রয়েছে। নিজের পদের শর্ত মিলিয়ে নিন।",
                "This notice covers multiple roles. Check the requirements for your role.",
              )}
            </small>
          )}
          {(d.partial || d.unsupported) && (
            <small className="caution">
              {t(
                "সব সংযুক্তি পড়া যায়নি। উৎসে যাচাই করুন।",
                "Some attachments could not be read. Check the listing.",
              )}
            </small>
          )}
          {d.truncated && (
            <small>
              {t(
                "শুধু প্রথম ১২ পৃষ্ঠা পড়া হয়েছে।",
                "Only the first 12 pages were read.",
              )}
            </small>
          )}
          {isHttpUrl(d.url) && d.url !== job.url && (
            <a
              href={
                d.url! +
                (d.page && /\.pdf$/i.test(d.url!) ? "#page=" + d.page : "")
              }
              target="_blank"
              rel="noreferrer"
            >
              {t("মূল বিজ্ঞপ্তি খুলুন", "Open original circular")} <ExternalLink />
            </a>
          )}
        </section>
      )}
    </>
  );
}
function App() {
  const [bn, lang] = useState(localStorage.getItem("lang") !== "en");
  const t: Translate = (b, e) => (bn ? b : e);
  const [s, state] = useState<State>(),
    [offline, fail] = useState(false),
    [tab, route] = useState(readRoute);
  const [panel, open] = useState<Panel>(""),
    [chosen, select] = useState<Job>(),
    [pending, next] = useState<Panel>("");
  const [q, query] = useState(""),
    [sector, filter] = useState("all"),
    [region, setRegion] = useState<"bd" | "global" | "all">("bd"),
    [workMode, setWorkMode] = useState<"" | "remote" | "hybrid">(""),
    [seniority, setSeniority] = useState<"" | "fresher_intern">(""),
    [freshOnly, setFreshOnly] = useState(false),
    [category, setCategory] = useState("all"),
    [hideStale, setHideStale] = useState(false),
    [savedStage, setSavedStage] = useState<"all" | SavedStatus>("all"),
    [semHits, setSemHits] = useState<SemanticSearchHit[]>([]),
    [page, paginate] = useState(1),
    [sort, order] = useState("new");
  const [toast, tell] = useState(""),
    [busy, lock] = useState(false);
  const [sharedCapture, setSharedCapture] = useState<SharedPayload | null>(() =>
    readShareParams(),
  );
  const [resetToken, setResetToken] = useState(() => readResetToken());
  const [liveConnected, setLiveConnected] = useState(false),
    [liveNewJobs, setLiveNewJobs] = useState(0);
  const [liveEvents, setLiveEvents] = useState<LiveFeedEntry[]>([]),
    [livePaused, setLivePaused] = useState(false),
    [liveQueue, setLiveQueue] = useState<LiveFeedEntry[]>([]),
    [liveClock, setLiveClock] = useState(() => Math.floor(Date.now() / 1000));
  const livePausedRef = useRef(false);
  livePausedRef.current = livePaused;
  const [liveBusy, setLiveBusy] = useState(false),
    [liveResult, setLiveResult] = useState<LiveSearchResult | null>(null),
    [liveErr, setLiveErr] = useState("");
  const [detailExtras, setDetailExtras] = useState<
    Record<string, JobDetailExtra>
  >({});
  const pendingDetailId = useRef("");
  const shareHandled = useRef(false);
  const timer = useRef(0),
    serial = useRef(0),
    active = useRef<number | undefined>(undefined);
  function flash(msg: string) {
    tell(msg);
    clearTimeout(timer.current);
    timer.current = window.setTimeout(() => tell(""), 4200);
  }
  function go(path: string) {
    location.hash = path;
    open("");
    window.scrollTo({ top: 0 });
  }
  const loadingState = useRef(false);
  const reload = async (force = false) => {
    const n = ++serial.current;
    loadingState.current = true;
    try {
      const data = await fetchState(force);
      if (n !== serial.current) return;
      if (data === null) {
        fail(false);
        return;
      }
      state(data);
      setLiveNewJobs(0);
      fail(false);
      if (pendingDetailId.current) {
        const hit = data.jobs.find((v) => v.id === pendingDetailId.current);
        pendingDetailId.current = "";
        if (hit) {
          select(hit);
          open("detail");
        }
      }
      const id = data.user?.id;
      if (id) {
        const key = "latest:" + id;
        const seen = Number(localStorage.getItem(key) || 0),
          top = data.notices?.[0]?.id || 0;
        if (active.current === id && top > seen && browserOn(id)) {
          const fresh = data.notices!.filter((x) => x.id > seen && !x.seen);
          const selected = fresh.find((x) => x.kind === "reminder") || fresh[0];
          if (selected)
            void showNotice(id, selected).catch(() =>
              flash("Browser blocked notifications"),
            );
        }
        localStorage.setItem(key, String(top));
      }
      active.current = id;
    } catch {
      if (n === serial.current) fail(true);
    } finally {
      if (n === serial.current) loadingState.current = false;
    }
  };
  const reloadRef = useRef(reload);
  reloadRef.current = reload;
  const stateReady = Boolean(s);
  const streamUserId = s?.user?.id ?? 0;
  const streamDisabled = s?.config.live_sse === false;
  const detailJobId = panel === "detail" ? chosen?.id || "" : "";
  useEffect(() => {
    if (!detailJobId || detailExtras[detailJobId]) return;
    let alive = true;
    fetchJobDetail(detailJobId)
      .then((extra) => {
        if (alive) {
          setDetailExtras((prev) => ({ ...prev, [detailJobId]: extra }));
        }
      })
      .catch(() => {
        // Ignore detail prefetch failures; compact state data still renders
      });
    return () => {
      alive = false;
    };
  }, [detailJobId, detailExtras]);
  useEffect(() => {
    const syncReset = () => {
      const tok = readResetToken();
      if (tok) {
        setResetToken(tok);
        history.replaceState(null, "", location.pathname + "#explore");
        open("reset");
        return true;
      }
      return false;
    };
    const searchParams = new URLSearchParams(location.search);
    const [hashRoute, hashQuery = ""] = location.hash.split("?");
    const hashParams = new URLSearchParams(hashQuery);
    if (searchParams.get("auth_error") || hashParams.get("auth_error")) {
      searchParams.delete("auth_error");
      hashParams.delete("auth_error");
      const nextSearch = searchParams.toString();
      const nextHashQuery = hashParams.toString();
      const nextHash =
        hashRoute + (nextHashQuery ? "?" + nextHashQuery : "");
      history.replaceState(
        null,
        "",
        location.pathname + (nextSearch ? "?" + nextSearch : "") + nextHash,
      );
      flash(
        bn
          ? "গুগল লগইন সম্পন্ন হয়নি। অনুগ্রহ করে আবার চেষ্টা করুন।"
          : "Google sign-in could not be completed. Please try again.",
      );
    }
    syncReset();
    const changed = () => {
      if (syncReset()) return;
      route(readRoute());
      open("");
      query("");
      filter("all");
      setRegion("bd");
      setWorkMode("");
      setSeniority("");
      setFreshOnly(false);
      setCategory("all");
      setHideStale(false);
      setSavedStage("all");
      paginate(1);
    };
    const message = (e: MessageEvent) => {
      if (e.data === "inbox") go("inbox");
      else if (
        e.data &&
        typeof e.data === "object" &&
        e.data.type === "navigate" &&
        typeof e.data.url === "string"
      ) {
        const hashIdx = e.data.url.indexOf("#");
        go(hashIdx >= 0 ? e.data.url.slice(hashIdx + 1) : "inbox");
      }
    };
    addEventListener("hashchange", changed);
    navigator.serviceWorker?.addEventListener("message", message);
    void reloadRef.current();
    return () => {
      removeEventListener("hashchange", changed);
      navigator.serviceWorker?.removeEventListener("message", message);
    };
  }, []);
  useEffect(() => {
    const poll = () => {
      // Keep background alerts for signed-in users. Hidden guest tabs need no catalog.
      if (loadingState.current || (document.hidden && !active.current)) return;
      void reloadRef.current();
    };
    const resume = () => {
      if (!document.hidden && !active.current) poll();
    };
    const id = setInterval(poll, liveConnected ? 25000 : 7000);
    document.addEventListener("visibilitychange", resume);
    return () => {
      clearInterval(id);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [liveConnected]);
  useEffect(() => {
    if (!stateReady || streamDisabled || typeof EventSource === "undefined") {
      setLiveConnected(false);
      return;
    }
    const es = new EventSource("/api/stream");
    const onReady = () => setLiveConnected(true);
    const onJob = (ev: MessageEvent) => {
      setLiveNewJobs((n) => n + 1);
      try {
        const d = JSON.parse(String(ev.data || "{}"));
        if (d && d.id && d.title) {
          const entry: LiveFeedEntry = {
            id: String(d.id),
            title: String(d.title),
            org: String(d.org || ""),
            source: String(d.source || ""),
            sector: String(d.sector || "private"),
            location: String(d.location || ""),
            first_seen:
              typeof d.first_seen === "number" && d.first_seen > 0
                ? d.first_seen
                : Math.floor(Date.now() / 1000),
          };
          if (livePausedRef.current) {
            setLiveQueue((prev) => [
              entry,
              ...prev.filter((x) => x.id !== entry.id).slice(0, 29),
            ]);
          } else {
            setLiveEvents((prev) => [
              entry,
              ...prev.filter((x) => x.id !== entry.id).slice(0, 29),
            ]);
          }
        }
      } catch {
        // Ignore malformed SSE payload
      }
    };
    const onNotice = () => {
      void reloadRef.current();
    };
    es.addEventListener("ready", onReady);
    es.addEventListener("job", onJob);
    es.addEventListener("notice", onNotice);
    es.onerror = () => setLiveConnected(false);
    return () => {
      setLiveConnected(false);
      es.removeEventListener("ready", onReady);
      es.removeEventListener("job", onJob);
      es.removeEventListener("notice", onNotice);
      es.close();
    };
  }, [stateReady, streamUserId, streamDisabled]);
  useEffect(() => {
    const id = setInterval(
      () => setLiveClock(Math.floor(Date.now() / 1000)),
      5000,
    );
    return () => clearInterval(id);
  }, []);
  useEffect(() => {
    document.documentElement.lang = bn ? "bn" : "en";
    localStorage.setItem("lang", bn ? "bn" : "en");
  }, [bn]);
  const vectorRagOn = Boolean(s?.config.vector_rag);
  const currentTab = s
    ? ["saved", "inbox", "reminders", "matches"].includes(tab) && s.user
      ? tab
      : tab === "admin" && s.user?.admin
        ? "admin"
        : "explore"
    : "explore";
  usePageView(s && !s.user?.admin ? currentTab : null);
  useEffect(() => {
    setLiveResult(null);
    setLiveErr("");
    setLiveNewJobs(0);
  }, [q]);
  useEffect(() => {
    const clean = q.trim();
    if (currentTab !== "explore" || clean.length < 3 || !vectorRagOn) {
      setSemHits([]);
      return;
    }
    const ac = new AbortController();
    const tid = window.setTimeout(() => {
      semanticSearch(clean, sector, ac.signal)
        .then((res) => {
          if (!ac.signal.aborted) {
            setSemHits(res.enabled && Array.isArray(res.hits) ? res.hits : []);
          }
        })
        .catch(() => {
          if (!ac.signal.aborted) setSemHits([]);
        });
    }, 350);
    return () => {
      clearTimeout(tid);
      ac.abort();
    };
  }, [currentTab, q, sector, vectorRagOn]);
  useEffect(() => {
    if (!s || !sharedCapture || shareHandled.current) return;
    shareHandled.current = true;
    if (s.user) {
      open("capture");
    } else {
      next("capture");
      open("login");
    }
  }, [s, sharedCapture]);
  async function runLiveSearch() {
    const clean = q.trim();
    if (clean.length < 2 || liveBusy) return;
    setLiveBusy(true);
    setLiveErr("");
    setLiveResult(null);
    try {
      const res = await api<LiveSearchResult>(
        "search/live",
        "POST",
        { query: clean, include_social: true },
        60000,
      );
      setLiveResult(res);
      await reload();
    } catch (e) {
      if (e instanceof ApiError && e.status === 403) {
        setLiveErr(
          t(
            "লাইভ ওয়েব ও সোশ্যাল সার্চ Pro প্ল্যানের সুবিধা অথবা আপনার দৈনিক কোটা পূর্ণ হয়েছে।",
            "Live web & social search requires the Pro plan or your daily quota has been reached.",
          ),
        );
      } else if (e instanceof ApiError && e.status === 503) {
        setLiveErr(
          t(
            "এই সার্ভারে লাইভ ওয়েব সার্চ এখনও চালু করা হয়নি।",
            "Live web search is not enabled on this server yet.",
          ),
        );
      } else {
        setLiveErr((e as Error).message);
      }
    } finally {
      setLiveBusy(false);
    }
  }
  async function update(
    path: string,
    method: string,
    body?: unknown,
    msg?: string,
  ) {
    if (busy) return false;
    lock(true);
    try {
      await api(path, method, body);
      await reload(true);
      flash(msg || t("পরিবর্তন সেভ হয়েছে", "Changes saved"));
      return true;
    } catch (e) {
      flash((e as Error).message);
      return false;
    } finally {
      lock(false);
    }
  }
  if (!s)
    return (
      <div className="loading">
        <img src="/brand.svg" width="42" alt="JobWatch BD" />
        {offline ? "Connection failed. Retrying…" : "JobWatch BD"}
      </div>
    );
  const user = s.user,
    userPlan = user ? s.plans.find((p) => p.id === user.plan) : undefined,
    hasProfile = !!user?.profile.subjects,
    notes = s.notices || [],
    unread = notes.filter((n) => !n.seen).length;
  const current = currentTab;
  const slots = current === "explore" ? s.sponsorship || [] : [];
  const ad = (position: "banner" | "left" | "right" | "inline") =>
    <Ad slot={slots.find(v => v.position === position)} t={t} />;
  const invite = <BookingButton slots={slots} t={t} onClick={() => open("sponsor")} />;
  const baseSelected = s.jobs.find((j) => j.id === chosen?.id) || chosen;
  const selectedExtra = baseSelected ? detailExtras[baseSelected.id] : undefined;
  const selected =
    baseSelected && selectedExtra
      ? {
          ...baseSelected,
          raw_excerpt: selectedExtra.raw_excerpt ?? baseSelected.raw_excerpt,
          pdf:
            selectedExtra.pdf && Object.keys(selectedExtra.pdf).length
              ? selectedExtra.pdf
              : baseSelected.pdf,
        }
      : baseSelected;
  const openJobs = s.jobs.filter((j) => !j.expired && j.liveness !== "dead");
  const savedJobs = s.jobs.filter((j) => s.saved?.includes(j.id));
  const upcoming = s.reminders?.filter((r) => r.status === "pending") || [],
    matched = openJobs.filter((j) => j.reasons.length && !j.blocked.length);
  const stageCounts: Record<string, number> = { all: savedJobs.length };
  for (const j of savedJobs) {
    const st = s.saved_meta?.[j.id]?.status || "saved";
    stageCounts[st] = (stageCounts[st] || 0) + 1;
  }
  const all =
    current === "saved"
      ? savedStage === "all"
        ? savedJobs
        : savedJobs.filter(
            (j) => (s.saved_meta?.[j.id]?.status || "saved") === savedStage,
          )
      : current === "matches"
        ? matched
        : openJobs;
  const nowSec = liveClock;
  const isGlobalRemoteJob = (
    j: Pick<Job, "sector" | "location" | "source">,
  ) => {
    if (j.sector !== "private") return false;
    if (
      /bangladesh|dhaka|chattogram|chittagong|sylhet|khulna|rajshahi|barishal|rangpur|mymensingh|cox|gazipur|narayanganj|savar|uttara|mirpur|banani|gulshan|ঢাকা|চট্টগ্রাম|সিলেট|খুলনা|রাজশাহী|বরিশাল|রংপুর|বাংলাদেশ/i.test(
        j.location || "",
      )
    )
      return false;
    if (/foodpanda|delivery hero/i.test(j.source || "")) return false;
    return /\b(?:Careers|Remotive|Jobicy|We Work Remotely|Wikimedia Foundation|Greenhouse ATS)\b/i.test(
      j.source || "",
    );
  };
  const matchesRegionAndSector = (j: Job) => {
    if (sector !== "all" && j.sector !== sector) return false;
    const isGlobal = isGlobalRemoteJob(j);
    if (region === "bd" && isGlobal) return false;
    if (region === "global" && !isGlobal) return false;
    return true;
  };
  const hasFacetFilter =
    category !== "all" || !!workMode || !!seniority || freshOnly || hideStale;
  const scopedExploreJobs =
    current === "explore"
      ? openJobs.filter(
          (j) =>
            matchesRegionAndSector(j) &&
            (category === "all" || (j.categories || []).includes(category)),
        )
      : [];
  const facetCounts = {
    fresher: scopedExploreJobs.filter(
      (j) => j.seniority === "fresher" || j.seniority === "intern",
    ).length,
    remote: scopedExploreJobs.filter((j) => j.work_mode === "remote").length,
    hybrid: scopedExploreJobs.filter((j) => j.work_mode === "hybrid").length,
    fresh: scopedExploreJobs.filter(
      (j) => j.liveness === "fresh" || j.first_seen >= nowSec - 86400,
    ).length,
    stale: scopedExploreJobs.filter((j) => j.liveness === "stale").length,
  };
  const fmtCount = (n: number) => (bn ? toBnDigits(n) : String(n));
  const matchesFacets = (j: Job) => {
    if (current !== "explore") return true;
    const isGlobal = isGlobalRemoteJob(j);
    if (region === "bd" && isGlobal) return false;
    if (region === "global" && !isGlobal) return false;
    if (workMode && j.work_mode !== workMode) return false;
    if (
      seniority === "fresher_intern" &&
      j.seniority !== "fresher" &&
      j.seniority !== "intern"
    )
      return false;
    if (freshOnly && j.liveness !== "fresh" && j.first_seen < nowSec - 86400)
      return false;
    if (category !== "all" && !(j.categories || []).includes(category))
      return false;
    if (hideStale && j.liveness === "stale") return false;
    return true;
  };
  const literal = all.filter(
    (j) =>
      (sector === "all" || j.sector === sector) &&
      matchesFacets(j) &&
      [
        j.title,
        j.org,
        j.location,
        j.info,
        j.grade ? "grade " + j.grade : "",
        j.pdf.status === "evidence" ? j.pdf.quote : "",
      ]
        .join(" ")
        .toLowerCase()
        .normalize()
        .includes(q.trim().toLowerCase().normalize()),
  );
  literal.sort((a, b) =>
    sort === "soon"
      ? a.deadline.localeCompare(b.deadline)
      : sort === "score" && current === "matches"
        ? (b.score ?? 0) - (a.score ?? 0) ||
          Number(!!a.review.length) - Number(!!b.review.length) ||
          b.first_seen - a.first_seen
        : (current === "matches"
            ? Number(!!a.review.length) - Number(!!b.review.length)
            : 0) ||
          b.first_seen - a.first_seen ||
          Number(!!b.grade) - Number(!!a.grade) ||
          a.title.localeCompare(b.title),
  );
  const semScores = new Map<string, number>();
  const semanticOnly: Job[] = [];
  if (current === "explore" && q.trim().length >= 3 && semHits.length > 0) {
    const literalIds = new Set(literal.map((j) => j.id));
    const openById = new Map(openJobs.map((j) => [j.id, j]));
    for (const hit of semHits) {
      if (literalIds.has(hit.job_id) || semScores.has(hit.job_id)) continue;
      const found = openById.get(hit.job_id);
      if (!found || found.expired) continue;
      if (sector !== "all" && found.sector !== sector) continue;
      if (!matchesFacets(found)) continue;
      semScores.set(found.id, hit.score);
      semanticOnly.push(found);
    }
  }
  const showing =
    semanticOnly.length > 0 ? [...literal, ...semanticOnly] : literal;
  const pages = Math.max(1, Math.ceil(showing.length / 12)),
    index = Math.min(page, pages);
  const checked = Math.max(...s.sources.map((x) => x.success || 0), 0);
  function requireAuth(target: Panel) {
    if (user) open(target);
    else {
      next(target);
      open("signup");
    }
  }
  function nav(path: string) {
    if (path !== "explore" && !user) {
      history.replaceState(null, "", "#" + path);
      route(path);
      next("");
      open("login");
    } else go(path);
  }
  function detail(j: Job) {
    select(j);
    open("detail");
  }
  function remind(j: Job) {
    select(j);
    requireAuth("remind");
  }
  const save = (j: Job) =>
    user ? void update("save/" + j.id, "POST") : requireAuth("detail");
  const updateSavedStatus = async (
    jobId: string,
    payload: SavedStatusPayload,
  ) => {
    const message = payload.exam_date
      ? t(
          "আবেদনের ধাপ ও পরীক্ষার তারিখ সেভ হয়েছে",
          "Pipeline & exam reminder updated",
        )
      : payload.status === "applied" || payload.status === "dismissed"
        ? t(
            "আবেদনের ধাপ আপডেট হয়েছে — স্বয়ংক্রিয় রিমাইন্ডার বন্ধ হয়েছে",
            "Status updated — auto-reminders cleared",
          )
        : t("আবেদনের ধাপ আপডেট হয়েছে", "Application status updated");
    await update("saved/" + jobId, "PUT", payload, message);
  };
  const deletePersonalJob = async (j: Job) => {
    if (
      !confirm(
        t(
          "এই ব্যক্তিগত পোস্টটি মুছে ফেলবেন?",
          "Delete this personal captured post?",
        ),
      )
    )
      return;
    const ok = await update(
      "jobs/" + j.id,
      "DELETE",
      undefined,
      t("ব্যক্তিগত পোস্ট মুছে ফেলা হয়েছে", "Personal post deleted"),
    );
    if (ok && selected?.id === j.id) open("");
  };
  const sendBriefingNow = () =>
    void update(
      "briefing/now",
      "POST",
      undefined,
      t("স্মার্ট ব্রিফিং ইনবক্সে পাঠানো হয়েছে", "Smart briefing sent to inbox"),
    );
  const due = (j: Job) =>
    j.info?.startsWith("Rolling ATS opening")
      ? t("শেষ তারিখ উল্লেখ নেই", "No deadline listed")
      : j.closes ? datetime(j.closes) : dateLabel(j.deadline);
  const props = { s, t, reload, done: () => open("") };
  const ProfileButton = () => (
    <button className="primary" onClick={() => requireAuth("profile")}>
      <SlidersHorizontal />
      {hasProfile
        ? t("পছন্দ বদলান", "Edit preferences")
        : t("পছন্দ সেট করুন", "Set preferences")}
    </button>
  );
  const empty = (label: string) => (
    <div className="empty">
      <Inbox />
      <h3>{label}</h3>
      <button
        onClick={() => {
          query("");
          filter("all");
          setRegion("all");
          setWorkMode("");
          setSeniority("");
          setFreshOnly(false);
          setCategory("all");
          setHideStale(false);
          paginate(1);
          go("explore");
        }}
      >
        {t("সব চাকরি দেখুন", "Browse jobs")}
      </button>
    </div>
  );
  const reminderRow = (r: (typeof upcoming)[number]) => (
    <div key={r.id} className="line reminder">
      <div>
        <strong>{r.title}</strong>
        <small>{r.org}</small>
        <div className="meta">
          <small className="green">
            {datetime(r.due)} ·{" "}
            {r.status === "sent"
              ? t("ইনবক্সে পাঠানো", "Added to inbox")
              : r.status === "pending"
                ? t("নির্ধারিত", "Scheduled")
                : r.status === "cancelled"
                  ? t("বাতিল", "Cancelled")
                  : r.status === "expired"
                    ? t("মেয়াদোত্তীর্ণ", "Expired")
                    : r.status}
          </small>
          {r.origin === "auto" && (
            <span className="tag auto">
              {t("স্বয়ংক্রিয়", "Auto")}
              {r.nudge_stage ? " · " + r.nudge_stage : ""}
            </span>
          )}
          {r.origin === "exam" && (
            <span className="tag examchip">{t("পরীক্ষা", "Exam")}</span>
          )}
        </div>
      </div>
      {r.status === "pending" && (
        <button
          className="icon"
          aria-label="Cancel reminder"
          onClick={() => {
            if (confirm(t("রিমাইন্ডারটি বাতিল করবেন?", "Cancel this reminder?")))
              void update("reminders/" + r.id, "DELETE");
          }}
        >
          <Trash2 />
        </button>
      )}
    </div>
  );
  const tabs = [
    ["explore", t("চাকরি খুঁজুন", "Explore")],
    ["matches", t("আমার মিল", "Matches")],
    ["saved", t("সেভ করা", "Saved")],
    ["reminders", t("রিমাইন্ডার", "Reminders")],
  ];
  return (
    <>
      <header>
        <div className="wrap header">
          <a href="#explore" className="logo" onClick={() => open("")}>
            <img src="/brand.svg" width="36" height="36" alt="" />
            <span>
              Job<b>Watch</b>
            </span>
            <sup>BD</sup>
          </a>
          <nav>
            {tabs.map(([id, label]) => (
              <button
                key={id}
                aria-current={current === id ? "page" : undefined}
                onClick={() => nav(id)}
              >
                {label}
              </button>
            ))}
          </nav>
          <div className="actions">
            <button className="locale" onClick={() => lang(!bn)}>
              <Globe />
              {bn ? "EN" : "বাংলা"}
            </button>
            {user ? (
              <>
                <button
                  className="icon"
                  aria-label="Inbox"
                  onClick={() => go("inbox")}
                >
                  <Bell />
                  {!!unread && <i />}
                </button>
                <button
                  className="avatar"
                  aria-label="Account"
                  onClick={() => open("account")}
                >
                  {user.name[0].toUpperCase()}
                </button>
              </>
            ) : (
              <button
                className="primary sign"
                onClick={() => {
                  next("");
                  open("login");
                }}
              >
                {t("লগইন", "Sign in")}
                <ArrowRight />
              </button>
            )}
          </div>
        </div>
      </header>
      {offline && (
        <div className="warning">
          {t(
            "সার্ভারের সংযোগ বিচ্ছিন্ন। আবার চেষ্টা চলছে।",
            "Offline. Reconnecting…",
          )}
        </div>
      )}
      {current === "admin" ? (
        <Admin state={s} update={update} t={t} flash={flash} refresh={() => reload(true)} />
      ) : (
        <>
          {["explore", "matches", "saved"].includes(current) && (
            <section className="intro">
              <div className="wrap">
                <button className="signal" onClick={() => open("sources")}>
                  <i />
                  {s.syncing
                    ? t("উৎস যাচাই চলছে", "Checking sources")
                    : openJobs.length + t("টি খোলা পদ", " open positions")}{" "}
                  <span>·</span> {s.sources.length + t("টি ফিড", " feeds")}{" "}
                  <ChevronRight />
                </button>
                <h1>
                  {current === "matches"
                    ? t("আপনার পছন্দের চাকরি", "Your job matches")
                    : current === "saved"
                      ? t("সেভ করা চাকরি", "Saved positions")
                      : t(
                          "আপনার পছন্দের চাকরি খুঁজুন",
                          "Find your next job in Bangladesh",
                        )}
                </h1>
                <p>
                  {current === "matches"
                    ? t(
                        "পছন্দের সঙ্গে মিল দেখানো হয়েছে। যোগ্যতার শর্ত মূল বিজ্ঞপ্তিতে দেখুন।",
                        "These are interest matches. Verify eligibility in the original notice.",
                      )
                    : t(
                        "সব বিষয়ের সরকারি ও বেসরকারি চাকরি দেখুন। নতুন মিল আর আবেদনের শেষ সময়ের খবর পান।",
                        "Explore government and private jobs across all subjects. Get alerts for new matches and deadlines.",
                      )}
                </p>
                <div className="searchbar">
                  <Search />
                  <input
                    type="search"
                    placeholder={t(
                      "পদ, বিষয়, প্রতিষ্ঠান বা জেলা",
                      "Role, subject, employer or district",
                    )}
                    aria-label="Search jobs"
                    value={q}
                    onChange={(e) => {
                      query(e.target.value);
                      paginate(1);
                    }}
                  />
                  <select
                    aria-label="Sector"
                    value={sector}
                    onChange={(e) => {
                      filter(e.target.value);
                      paginate(1);
                    }}
                  >
                    <option value="all">{t("সব চাকরি", "All sectors")}</option>
                    <option value="govt">{t("সরকারি", "Government")}</option>
                    <option value="private">
                      {t("বেসরকারি", "Non-government")}
                    </option>
                  </select>
                  <ProfileButton />
                </div>
                {current === "explore" && (
                  <div
                    className="facetbar"
                    role="group"
                    aria-label={t("দ্রুত ফিল্টার", "Quick filters")}
                  >
                    <button
                      type="button"
                      className={"facetpill" + (region === "bd" ? " on" : "")}
                      aria-pressed={region === "bd"}
                      onClick={() => {
                        setRegion("bd");
                        paginate(1);
                      }}
                    >
                      {t("বাংলাদেশ", "Bangladesh")}
                    </button>
                    <button
                      type="button"
                      className={
                        "facetpill" + (region === "global" ? " on" : "")
                      }
                      aria-pressed={region === "global"}
                      onClick={() => {
                        setRegion(region === "global" ? "bd" : "global");
                        paginate(1);
                      }}
                    >
                      {t("গ্লোবাল রিমোট", "Global Remote")}
                    </button>
                    <button
                      type="button"
                      className={"facetpill" + (region === "all" ? " on" : "")}
                      aria-pressed={region === "all"}
                      onClick={() => {
                        setRegion("all");
                        paginate(1);
                      }}
                    >
                      {t("সব দেশ", "All regions")}
                    </button>
                    <select
                      className={
                        "facetselect" + (category !== "all" ? " on" : "")
                      }
                      aria-label={t("বিভাগ", "Category")}
                      value={category}
                      onChange={(e) => {
                        setCategory(e.target.value);
                        paginate(1);
                      }}
                    >
                      <option value="all">
                        {t("সব বিভাগ", "All categories")}
                      </option>
                      {s.subjects.map((g) => {
                        const cnt = openJobs.filter(
                          (j) =>
                            matchesRegionAndSector(j) &&
                            (j.categories || []).includes(g),
                        ).length;
                        if (!cnt && category !== g) return null;
                        return (
                          <option key={g} value={g}>
                            {subjectLabel(g, t)} ({fmtCount(cnt)})
                          </option>
                        );
                      })}
                    </select>
                    {["CSE / IT", "Textile / RMG"].map((group) => (
                      <button
                        key={group}
                        type="button"
                        className={"facetpill" + (category === group ? " on" : "")}
                        aria-pressed={category === group}
                        onClick={() => {
                          const next = category === group ? "all" : group;
                          setCategory(next);
                          if (next !== "all" && region === "global") setRegion("bd");
                          paginate(1);
                        }}
                      >
                        {group === "CSE / IT" ? group : t("টেক্সটাইল / RMG", group)}
                      </button>
                    ))}
                    <button
                      type="button"
                      className={
                        "facetpill" +
                        (seniority === "fresher_intern" ? " on" : "")
                      }
                      aria-pressed={seniority === "fresher_intern"}
                      onClick={() => {
                        setSeniority(
                          seniority === "fresher_intern"
                            ? ""
                            : "fresher_intern",
                        );
                        paginate(1);
                      }}
                    >
                      {t("ফ্রেশার / ইন্টার্ন", "Fresher / Intern")} (
                      {fmtCount(facetCounts.fresher)})
                    </button>
                    <button
                      type="button"
                      className={
                        "facetpill" + (workMode === "remote" ? " on" : "")
                      }
                      aria-pressed={workMode === "remote"}
                      onClick={() => {
                        const next = workMode === "remote" ? "" : "remote";
                        setWorkMode(next);
                        if (
                          next === "remote" &&
                          region === "bd" &&
                          facetCounts.remote === 0
                        )
                          setRegion("all");
                        paginate(1);
                      }}
                    >
                      {t("রিমোট", "Remote")} ({fmtCount(facetCounts.remote)})
                    </button>
                    <button
                      type="button"
                      className={
                        "facetpill" + (workMode === "hybrid" ? " on" : "")
                      }
                      aria-pressed={workMode === "hybrid"}
                      onClick={() => {
                        setWorkMode(workMode === "hybrid" ? "" : "hybrid");
                        paginate(1);
                      }}
                    >
                      {t("হাইব্রিড", "Hybrid")} ({fmtCount(facetCounts.hybrid)})
                    </button>
                    <button
                      type="button"
                      className={"facetpill" + (freshOnly ? " on" : "")}
                      aria-pressed={freshOnly}
                      onClick={() => {
                        setFreshOnly(!freshOnly);
                        paginate(1);
                      }}
                    >
                      {t("গত ২৪ ঘণ্টা", "Last 24h")} (
                      {fmtCount(facetCounts.fresh)})
                    </button>
                    {facetCounts.stale > 0 && (
                      <button
                        type="button"
                        className={"facetpill" + (hideStale ? " on" : "")}
                        aria-pressed={hideStale}
                        onClick={() => {
                          setHideStale(!hideStale);
                          paginate(1);
                        }}
                      >
                        {t("ঘোস্ট লুকান", "Hide stale")}
                      </button>
                    )}
                    {hasFacetFilter && (
                      <button
                        type="button"
                        className="facetpill clear"
                        onClick={() => {
                          setCategory("all");
                          setWorkMode("");
                          setSeniority("");
                          setFreshOnly(false);
                          setHideStale(false);
                          paginate(1);
                        }}
                      >
                        {t("ফিল্টার মুছুন", "Clear")}
                      </button>
                    )}
                  </div>
                )}
              </div>
            </section>
          )}
          {current === "explore" && (
            <div className="wrap ad-top">
              {ad("banner")}
              <div className="ad-mobile-invite">{invite}</div>
            </div>
          )}
          <main className="wrap grid ad-layout">
            {slots.some(v => v.position === "left" && v.status === "live") &&
              <div className="ad-margin">{ad("left")}</div>}
            <div className="main">
              {current === "inbox" ? (
                <>
                  <div className="sectionhead">
                    <h2>
                      {t("ইনবক্স", "Inbox")} <em>{unread}</em>
                    </h2>
                    <div className="headactions">
                      {userPlan?.briefings && (
                        <button
                          className="soft"
                          disabled={busy}
                          onClick={sendBriefingNow}
                        >
                          <Send />
                          {t("এখনই ব্রিফিং পাঠান", "Send briefing now")}
                        </button>
                      )}
                      <button
                        disabled={!unread}
                        onClick={() => update("read", "POST")}
                      >
                        <CheckCheck />
                        {t("সব পড়েছি", "Mark all read")}
                      </button>
                    </div>
                  </div>
                  <div className="panel list">
                    {!notes.length &&
                      empty(t("এখনও কোনো বার্তা নেই", "No notifications yet"))}
                    {notes.map((n) => {
                      const j = s.jobs.find((v) => v.id === n.job_id);
                      return (
                        <div
                          className={"notice " + (n.seen ? "" : "new")}
                          key={n.id}
                        >
                          <small>
                            {n.kind} · {datetime(n.created)}
                          </small>
                          <h3>{n.title}</h3>
                          <p>
                            {n.body
                              .split("\n")
                              .filter(
                                (x) => !x.startsWith("https:") && x !== n.title,
                              )
                              .join(" ")}
                          </p>
                          <small>
                            {Object.entries(n.delivery)
                              .map(([k, v]) => k + " · " + v)
                              .join(" / ")}
                          </small>
                          {j && (
                            <button className="link" onClick={() => detail(j)}>
                              {t("বিজ্ঞপ্তি দেখুন", "View position")}
                              <ChevronRight />
                            </button>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </>
              ) : current === "reminders" ? (
                <>
                  <div className="sectionhead">
                    <h2>
                      {t("রিমাইন্ডার", "Reminders")} <em>{upcoming.length}</em>
                    </h2>
                    <div className="headactions">
                      <small>Asia/Dhaka</small>
                      {userPlan?.briefings && (
                        <button
                          className="soft"
                          disabled={busy}
                          onClick={sendBriefingNow}
                        >
                          <Send />
                          {t("এখনই ব্রিফিং পাঠান", "Send briefing now")}
                        </button>
                      )}
                    </div>
                  </div>
                  <div className="panel">
                    {!s.reminders?.length &&
                      empty(t("এখনও রিমাইন্ডার সেট করেননি", "No reminders yet"))}
                    {upcoming.map(reminderRow)}
                    {s.reminders?.some((r) => r.status !== "pending") && (
                      <h3 className="history">
                        {t("আগের রিমাইন্ডার", "History")}
                      </h3>
                    )}
                    {s.reminders
                      ?.filter((r) => r.status !== "pending")
                      .reverse()
                      .map(reminderRow)}
                  </div>
                </>
              ) : (
                <>
                  {current === "explore" && !q.trim() && !hasFacetFilter && (
                    <JustAddedFeed
                      entries={(() => {
                        const seen = new Set<string>();
                        const merged: LiveFeedEntry[] = [];
                        for (const item of liveEvents) {
                          if (seen.has(item.id)) continue;
                          const isG = isGlobalRemoteJob(item);
                          if (region === "bd" && isG) continue;
                          if (region === "global" && !isG) continue;
                          if (sector !== "all" && item.sector !== sector)
                            continue;
                          seen.add(item.id);
                          merged.push(item);
                        }
                        for (const j of openJobs) {
                          if (merged.length >= 24) break;
                          if (seen.has(j.id)) continue;
                          const isG = isGlobalRemoteJob(j);
                          if (region === "bd" && isG) continue;
                          if (region === "global" && !isG) continue;
                          if (sector !== "all" && j.sector !== sector) continue;
                          seen.add(j.id);
                          merged.push({
                            id: j.id,
                            title: j.title,
                            org: j.org,
                            source: j.source,
                            sector: j.sector,
                            location: j.location,
                            first_seen: j.first_seen,
                          });
                        }
                        return merged;
                      })()}
                      paused={livePaused}
                      connected={liveConnected}
                      queuedCount={liveQueue.length}
                      nowSec={nowSec}
                      bn={bn}
                      t={t}
                      onTogglePause={() => {
                        if (livePaused) {
                          setLivePaused(false);
                          if (liveQueue.length) {
                            setLiveEvents((prev) => {
                              const ids = new Set(liveQueue.map((x) => x.id));
                              return [
                                ...liveQueue,
                                ...prev.filter((x) => !ids.has(x.id)),
                              ].slice(0, 30);
                            });
                            setLiveQueue([]);
                          }
                        } else {
                          setLivePaused(true);
                        }
                      }}
                      onPickRow={(row) => {
                        if (row.count === 1) {
                          const found = s.jobs.find((v) => v.id === row.jobId);
                          if (found) {
                            detail(found);
                            return;
                          }
                          pendingDetailId.current = row.jobId;
                          void reload(true);
                        } else {
                          query(row.orgQuery);
                          paginate(1);
                        }
                      }}
                    />
                  )}
                  <div className="sectionhead">
                    <h2>
                      {q
                        ? t("সার্চের ফল", "Search results")
                        : current === "matches"
                          ? t("মিলে যাওয়া পদ", "Matches")
                          : current === "saved"
                            ? t("আমার তালিকা", "Saved jobs")
                            : t("চাকরির বিজ্ঞপ্তি", "Job openings")}{" "}
                      <em>{showing.length}</em>
                    </h2>
                    <div className="headactions">
                      {current === "saved" && (
                        <button
                          className="soft compact"
                          onClick={() => requireAuth("capture")}
                        >
                          <Upload />
                          {t("পোস্ট যুক্ত করুন", "Capture post")}
                        </button>
                      )}
                      {current === "explore" && (
                        <button
                          className="soft compact"
                          onClick={() => requireAuth("scout")}
                        >
                          <Sparkles />
                          {t("AI জব স্কাউট", "AI Job Scout")}
                        </button>
                      )}
                      <label className="sort">
                        <select
                          aria-label="Sort"
                          value={sort}
                          onChange={(e) => {
                            order(e.target.value);
                            paginate(1);
                          }}
                        >
                          <option value="new">
                            {t("নতুন আগে", "Recently found")}
                          </option>
                          {current === "matches" && (
                            <option value="score">
                              {t("সেরা মিল আগে", "Best match")}
                            </option>
                          )}
                          <option value="soon">
                            {t("শেষ সময় আগে", "Closing soon")}
                          </option>
                        </select>
                        <ChevronDown />
                      </label>
                    </div>
                  </div>
                  {current === "saved" && savedJobs.length > 0 && (
                    <div
                      className="stagebar"
                      role="group"
                      aria-label={t("আবেদনের ধাপ ফিল্টার", "Filter by stage")}
                    >
                      {(
                        [
                          "all",
                          "saved",
                          "preparing",
                          "applied",
                          "exam",
                          "interview",
                          "offer",
                          ...(stageCounts.dismissed || savedStage === "dismissed"
                            ? ["dismissed"]
                            : []),
                        ] as ("all" | SavedStatus)[]
                      ).map((st) => {
                        const count = stageCounts[st] || 0;
                        const label =
                          st === "all"
                            ? t("সব", "All")
                            : savedStatusLabel(st, t);
                        return (
                          <button
                            key={st}
                            type="button"
                            aria-pressed={savedStage === st}
                            onClick={() => {
                              setSavedStage(st);
                              paginate(1);
                            }}
                          >
                            {label}
                            <span>
                              {t(toBnDigits(count), String(count))}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}
                  {current === "explore" &&
                    user &&
                    q.trim().length >= 2 &&
                    showing.length < 5 && (
                      <div className="livebar">
                        <div className="line flush">
                          <div>
                            <strong>
                              {t(
                                "স্থানীয় তালিকায় ফলাফল কম পাওয়া গেছে",
                                "Few local listings matched",
                              )}
                            </strong>
                            <small>
                              {t(
                                "ওয়েব ও পাবলিক সোশ্যাল পোস্ট থেকে এখনই যাচাইকৃত চাকরি খুঁজুন।",
                                "Search the live web and public social posts for verified openings now.",
                              )}
                            </small>
                          </div>
                          <button
                            type="button"
                            className="soft"
                            disabled={liveBusy}
                            onClick={() => void runLiveSearch()}
                          >
                            <Sparkles />
                            {liveBusy
                              ? t("লাইভ খোঁজা হচ্ছে…", "Searching live…")
                              : t(
                                  "ওয়েব ও সোশ্যালে লাইভ খুঁজুন (AI)",
                                  "Search live web & social (AI)",
                                )}
                          </button>
                        </div>
                        {liveErr && <p role="alert">{liveErr}</p>}
                        {liveResult && (
                          <div className="callout">
                            <strong>
                              {liveResult.found > 0
                                ? t(
                                    `লাইভ সার্চে ${toBnDigits(liveResult.found)}টি নতুন যাচাইকৃত পদ পাওয়া গেছে।`,
                                    `Found ${liveResult.found} new verified opening(s) from live search.`,
                                  )
                                : t(
                                    "লাইভ সার্চে নতুন কোনো যাচাইকৃত পদ পাওয়া যায়নি।",
                                    "No new verified openings found in live search.",
                                  )}
                            </strong>
                            {liveResult.providers_used?.length > 0 && (
                              <small>
                                {t("প্রোভাইডার", "Providers")} ·{" "}
                                {liveResult.providers_used.join(", ")}
                              </small>
                            )}
                            {(liveResult.warnings ?? []).map((w, i) => (
                              <small key={i} className="caution">
                                {w}
                              </small>
                            ))}
                          </div>
                        )}
                      </div>
                    )}
                  {(current === "explore" || current === "matches") &&
                    liveNewJobs > 0 && (
                      <button
                        type="button"
                        className="livebanner"
                        onClick={() => {
                          setLiveNewJobs(0);
                          void reload();
                        }}
                      >
                        <RefreshCw />
                        {t(
                          toBnDigits(liveNewJobs) +
                            "টি নতুন চাকরি এসেছে — এখনই দেখুন",
                          liveNewJobs +
                            (liveNewJobs === 1
                              ? " new job arrived — Refresh"
                              : " new jobs arrived — Refresh"),
                        )}
                      </button>
                    )}
                  <div className="panel list">
                    {!showing.length &&
                      (current === "matches" && !hasProfile ? (
                        <div className="empty">
                          <h3>
                            {t(
                              "আগে চাকরির পছন্দ সেট করুন",
                              "Set your preferences to find matches",
                            )}
                          </h3>
                          <ProfileButton />
                        </div>
                      ) : (
                        empty(
                          s.syncing
                            ? t("চাকরি সংগ্রহ চলছে", "Scanning job boards")
                            : t("কোনো পদ পাওয়া যায়নি", "No positions found"),
                        )
                      ))}
                    {showing.slice(12 * (index - 1), 12 * index).map((j, offset) => {
                      const kept = s.saved?.includes(j.id);
                      const savedMeta = s.saved_meta?.[j.id];
                      const savedStatus: SavedStatus =
                        savedMeta?.status || "saved";
                      const semScore = semScores.get(j.id);
                      return (
                        <React.Fragment key={j.id}>
                        <article className="job">
                          <div className={"stamp " + j.sector}>
                            {j.sector === "govt" ? <Landmark /> : <Building2 />}
                          </div>
                          <div className="summary">
                            <button
                              className="jobTitle"
                              onClick={() => detail(j)}
                            >
                              {j.title}
                            </button>
                            <p>{j.org}</p>
                            <div className="meta">
                              <span className="category">
                                {j.sector === "govt"
                                  ? t("সরকারি", "Government")
                                  : t("বেসরকারি", "Non-govt")}
                              </span>
                              {j.expired && (
                                <span className="tag paused">
                                  {t("আবেদন শেষ", "Closed")}
                                </span>
                              )}
                              {typeof semScore === "number" && (
                                <span className="tag scout">
                                  <Sparkles />
                                  {t(
                                    `AI মিল · ${toBnDigits(Math.round(semScore))}%`,
                                    `AI match · ${Math.round(semScore)}%`,
                                  )}
                                </span>
                              )}
                              {current === "matches" &&
                                typeof j.score === "number" &&
                                j.score > 0 && (
                                  <span className="tag official">
                                    {t(
                                      toBnDigits(Math.round(j.score)) + "%",
                                      Math.round(j.score) + "%",
                                    )}
                                  </span>
                                )}
                              {current === "matches" &&
                                j.age_status &&
                                j.age_status.age_years !== null && (
                                  <span
                                    className={
                                      "tag " +
                                      (j.age_status.eligible === true
                                        ? "official"
                                        : j.age_status.eligible === false
                                          ? "rejected"
                                          : "caution")
                                    }
                                  >
                                    {formatAgeBadge(j.age_status, t)}
                                  </span>
                                )}
                              <ProvenanceTags job={j} t={t} />
                              <FacetTags job={j} t={t} />
                              {!!j.grade && (
                                <b>
                                  {t("গ্রেড ", "Grade ")}
                                  {j.grade}
                                </b>
                              )}
                              {j.pdf.status === "evidence" && (
                                <span className="green">
                                  {j.pdf.method === "HTML"
                                    ? t("যোগ্যতা দেখুন", "Requirements")
                                    : j.pdf.page
                                      ? j.pdf.method +
                                        " · " +
                                        t("পৃষ্ঠা ", "p. ") +
                                        j.pdf.page
                                      : j.pdf.method}
                                </span>
                              )}
                              {!!j.review.length && !j.blocked.length && (
                                <span className="caution">
                                  {t("যাচাই বাকি", "Needs review")}
                                </span>
                              )}
                              {j.location && (
                                <span>
                                  <MapPin />
                                  {j.location}
                                </span>
                              )}
                              <span>
                                <Clock3 />
                                {due(j)}
                              </span>
                            </div>
                            {current === "saved" && user && (
                              <div className="statusRow">
                                <label className="statusLabel">
                                  <span>{t("ধাপ", "Stage")}</span>
                                  <select
                                    className={
                                      "statusSelect st-" + savedStatus
                                    }
                                    aria-label={t(
                                      "আবেদনের ধাপ",
                                      "Application status",
                                    )}
                                    value={savedStatus}
                                    disabled={busy}
                                    onChange={(e) =>
                                      void updateSavedStatus(j.id, {
                                        status: e.target.value as SavedStatus,
                                      })
                                    }
                                  >
                                    {SAVED_STATUSES.map((st) => (
                                      <option key={st} value={st}>
                                        {savedStatusLabel(st, t)}
                                      </option>
                                    ))}
                                  </select>
                                </label>
                                {savedMeta?.exam_date && (
                                  <span className="tag examchip">
                                    <CalendarClock />
                                    {t("পরীক্ষা: ", "Exam: ")}
                                    {dateLabel(savedMeta.exam_date)}
                                    {savedMeta.roll_no
                                      ? " · " + savedMeta.roll_no
                                      : ""}
                                  </span>
                                )}
                              </div>
                            )}
                          </div>
                          <div className="jobactions">
                            <button
                              className="icon"
                              aria-pressed={!!kept}
                              aria-label="Save job"
                              onClick={() => {
                                select(j);
                                save(j);
                              }}
                            >
                              <Bookmark fill={kept ? "currentColor" : "none"} />
                            </button>
                            <button
                              className="icon"
                              aria-label="Set reminder"
                              disabled={Boolean(j.expired)}
                              aria-pressed={upcoming.some(
                                (r) => r.job_id === j.id,
                              )}
                              onClick={() => !j.expired && remind(j)}
                            >
                              <CalendarClock />
                            </button>
                            {j.scope === "personal" && (
                              <button
                                className="icon"
                                aria-label={t(
                                  "ব্যক্তিগত পোস্ট মুছুন",
                                  "Delete personal post",
                                )}
                                disabled={busy}
                                onClick={() => void deletePersonalJob(j)}
                              >
                                <Trash2 />
                              </button>
                            )}
                          </div>
                        </article>
                        {offset === 2 && ad("inline")}
                        {offset === 5 && ad("right")}
                        {offset === 8 && ad("left")}
                        </React.Fragment>
                      );
                    })}
                  </div>
                  {pages > 1 && (
                    <div className="pagination">
                      <button
                        disabled={index === 1}
                        aria-label="Previous"
                        onClick={() => {
                          paginate(index - 1);
                          window.scrollTo(0, 200);
                        }}
                      >
                        <ChevronLeft />
                      </button>
                      {index} / {pages}
                      <button
                        aria-label="Next"
                        disabled={index === pages}
                        onClick={() => {
                          paginate(index + 1);
                          window.scrollTo(0, 200);
                        }}
                      >
                        <ChevronRight />
                      </button>
                    </div>
                  )}
                </>
              )}
            </div>
            <aside className="stack">
              {invite}
              {ad("right")}
              <section className="panel profile">
                <div className="heading">
                  <div className="stamp">
                    <UserRound />
                  </div>
                  <h3>{t("আমার প্রোফাইল", "My profile")}</h3>
                </div>
                {hasProfile ? (
                  <>
                    <p>
                      {user!.profile.subjects
                        .map((g) => subjectLabel(g, t))
                        .join(", ") || t("সব বিষয়", "All subjects")}{" "}
                      {user!.profile.grade && user!.profile.sector !== "private"
                        ? t(" · গ্রেড ", " · Grade ") + user!.profile.grade
                        : ""}
                    </p>
                    <button className="link" onClick={() => go("matches")}>
                      {matched.length}
                      {t("টি মিল", " matches")} <ArrowRight />
                    </button>
                  </>
                ) : (
                  <p>
                    {t(
                      "বিষয়, গ্রেড আর কর্মস্থল বেছে নিন। মিললে ইনবক্সে খবর পাবেন।",
                      "Select your field, grade and location to receive matches in your inbox.",
                    )}
                  </p>
                )}
                <button className="soft" onClick={() => requireAuth("profile")}>
                  {user
                    ? t("প্রোফাইল সম্পাদনা", "Edit profile")
                    : t("ফ্রি অ্যাকাউন্ট খুলুন", "Create free account")}
                  <ArrowRight />
                </button>
              </section>
              <section className="panel">
                <div className="heading">
                  <CalendarClock className="green" />
                  <h3>{t("আসন্ন রিমাইন্ডার", "Upcoming reminders")}</h3>
                </div>
                {upcoming.length ? (
                  upcoming.slice(0, 3).map(reminderRow)
                ) : (
                  <p>
                    {t(
                      "চাকরির পাশে ক্যালেন্ডারে চাপ দিয়ে রিমাইন্ডার যোগ করুন।",
                      "Use the calendar beside a role to schedule a reminder.",
                    )}
                  </p>
                )}
                <button
                  className="link"
                  onClick={() => requireAuth("settings")}
                >
                  <Settings2 />
                  {t("নোটিফিকেশন সেটিংস", "Notification settings")}
                </button>
              </section>
              <section className="panel tools">
                <div className="heading">
                  <div className="stamp">
                    <Sparkles />
                  </div>
                  <h3>{t("AI স্কাউট ও ক্যাপচার", "AI Scout & capture")}</h3>
                </div>
                <p>
                  {t(
                    "ওয়েব ও পাবলিক সোশ্যাল পোস্ট থেকে চাকরি খুঁজুন বা ফেসবুক পোস্ট যুক্ত করুন।",
                    "Discover openings across the web or save a Facebook or social post via screenshot or text.",
                  )}
                </p>
                <div className="toolbuttons">
                  <button className="soft" onClick={() => requireAuth("scout")}>
                    <Sparkles />
                    {t("AI জব স্কাউট", "AI Job Scout")}
                    {!!s.watches?.length && (
                      <span className="pillcount">{s.watches.length}</span>
                    )}
                  </button>
                  <button onClick={() => requireAuth("capture")}>
                    <Upload />
                    {t("ফেসবুক বা পোস্ট যুক্ত করুন", "Capture FB / Social Post")}
                  </button>
                </div>
              </section>
              <button
                type="button"
                className="employerbtn"
                onClick={() => open("employer")}
              >
                <BriefcaseBusiness />
                {t(
                  "নিয়োগদাতা? বিনামূল্যে চাকরি পোস্ট করুন",
                  "Hiring? Post a job free",
                )}
              </button>
              <button className="plain status" onClick={() => open("sources")}>
                <RefreshCw />
                <span>
                  {checked
                    ? t("সর্বশেষ আপডেট", "Last refreshed") +
                      " · " +
                      datetime(checked)
                    : t("উৎসগুলো দেখুন", "View sources")}
                </span>
              </button>
            </aside>
          </main>
        </>
      )}
      {panel && (
        <Modal
          close={() => {
            if (panel === "capture") setSharedCapture(null);
            open("");
          }}
        >
          {panel === "sponsor" && (
            <Booking
              slots={s.sponsorship || []}
              t={t}
              refresh={() => reload(true)}
              close={() => open("")}
            />
          )}
          {(panel === "login" || panel === "signup") && (
            <Auth
              {...props}
              register={panel === "signup"}
              done={() => {
                open(pending);
                next("");
              }}
            />
          )}
          {panel === "profile" && user && (
            <Preferences
              {...props}
              done={() => {
                filter("all");
                query("");
                go("matches");
              }}
            />
          )}
          {panel === "settings" && user && (
            <Channels {...props} done={() => go("inbox")} />
          )}
          {panel === "remind" && selected && user && (
            <ReminderForm
              {...props}
              job={selected}
              done={() => {
                open("");
                flash(t("রিমাইন্ডার সেভ হয়েছে", "Reminder scheduled"));
              }}
            />
          )}
          {panel === "capture" && user && (
            <CaptureForm
              {...props}
              initialShare={sharedCapture}
              done={() => {
                setSharedCapture(null);
                open("");
              }}
              onViewSaved={() => {
                setSharedCapture(null);
                go("saved");
              }}
            />
          )}
          {panel === "scout" && user && <ScoutPanel {...props} />}
          {panel === "employer" && (
            <EmployerPostForm t={t} done={() => open("")} />
          )}
          {panel === "reset" && resetToken && (
            <ResetPasswordForm
              token={resetToken}
              t={t}
              done={() => {
                setResetToken("");
                void reload();
                open("login");
                flash(
                  t(
                    "পাসওয়ার্ড আপডেট হয়েছে — নতুন পাসওয়ার্ড দিয়ে লগইন করুন।",
                    "Password updated — sign in with your new password.",
                  ),
                );
              }}
            />
          )}
          {panel === "detail" && selected && (
            <div className="form">
              <div className="meta">
                <span className="green">{selected.source}</span>
                {selected.expired && (
                  <span className="tag paused">
                    {t("আবেদন শেষ", "Closed")}
                  </span>
                )}
                {typeof selected.score === "number" && selected.score > 0 && (
                  <span className="tag official">
                    {t(
                      `${toBnDigits(Math.round(selected.score))}% মিল`,
                      `${Math.round(selected.score)}% match`,
                    )}
                  </span>
                )}
                <ProvenanceTags job={selected} t={t} />
                <FacetTags job={selected} t={t} />
              </div>
              <h2 id="modal-heading">{selected.title}</h2>
              <h3>{selected.org}</h3>
              {!!selected.scam_flags?.length && (
                <div className="scamalert" role="alert">
                  <strong>
                    <AlertTriangle />
                    {t("নিরাপত্তা সতর্কতা", "Safety warning")}
                  </strong>
                  <p>
                    {t(
                      "ব্যক্তিগত বিকাশ/নগদ/রকেট নম্বরে কখনোই আবেদন বা রেজিস্ট্রেশন ফি পাঠাবেন না। আবেদনের আগে নিয়োগদাতার অফিশিয়াল ওয়েবসাইট যাচাই করুন।",
                      "Never send application or registration fees to personal bKash/Nagad/Rocket numbers. Verify directly with the employer before applying.",
                    )}
                  </p>
                  {selected.scam_flags.map((flag, idx) => (
                    <small key={idx}>• {scamFlagLabel(flag, t)}</small>
                  ))}
                </div>
              )}
              {selected.reasons.length > 0 && !selected.blocked.length && (
                <div className="matchline">
                  <Check />{" "}
                  {selected.reasons.map((g) => subjectLabel(g, t)).join(" · ")}
                </div>
              )}
              {selected.age_status &&
                selected.age_status.age_years !== null && (
                  <div className="skillgap">
                    <div className="meta">
                      <span
                        className={
                          "tag " +
                          (selected.age_status.eligible === true
                            ? "official"
                            : selected.age_status.eligible === false
                              ? "rejected"
                              : "caution")
                        }
                      >
                        {formatAgeBadge(selected.age_status, t)}
                      </span>
                      {selected.age_status.cutoff && (
                        <small>
                          {t("হিসাবের তারিখ", "As of")}{" "}
                          {dateLabel(selected.age_status.cutoff)}
                        </small>
                      )}
                    </div>
                    <small>
                      {t(
                        "আবেদনের আগে মূল বিজ্ঞপ্তিতে বয়সসীমা ও হিসাবের তারিখ যাচাই করুন।",
                        "Verify the exact age limit and cutoff date in the official circular.",
                      )}
                    </small>
                  </div>
                )}
              {!!selected.missing_skills?.length && (
                <div className="skillgap">
                  <small>
                    {t("প্রস্তুতির দক্ষতা", "Skills to strengthen")}
                  </small>
                  <div className="meta">
                    {selected.missing_skills.map((sk) => (
                      <span className="tag personal" key={sk}>
                        {sk}
                      </span>
                    ))}
                  </div>
                </div>
              )}
              {selected.location && (
                <span>
                  <MapPin />
                  {selected.location}
                </span>
              )}
              {selected.grade && (
                <b>
                  {t("গ্রেড ", "Grade ")}
                  {selected.grade}
                </b>
              )}
              <p>{selected.info}</p>
              <Requirements job={selected} t={t} />
              {selected.raw_excerpt && (
                <section className="excerptbox">
                  <strong>{t("সংরক্ষিত মূল লেখা", "Captured excerpt")}</strong>
                  <blockquote>{selected.raw_excerpt}</blockquote>
                </section>
              )}
              {!!selected.also_seen_on?.length && (
                <section className="alsoseen">
                  <strong>
                    {t("অন্যান্য উৎসেও পাওয়া গেছে", "Also seen on")}
                  </strong>
                  <div className="meta">
                    {selected.also_seen_on.map((entry, idx) =>
                      isHttpUrl(entry.url) ? (
                        <a
                          key={idx}
                          href={entry.url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          {entry.source} <ExternalLink />
                        </a>
                      ) : (
                        <span key={idx}>{entry.source}</span>
                      ),
                    )}
                  </div>
                </section>
              )}
              <div>
                <strong>
                  {t("আবেদনের শেষ সময়", "Deadline")} · {due(selected)}
                </strong>
                <small>
                  {t(
                    "আবেদনের আগে নিয়োগদাতার মূল বিজ্ঞপ্তিতে সময় ও যোগ্যতা যাচাই করুন।",
                    "Confirm the deadline and eligibility with the employer before applying.",
                  )}
                </small>
              </div>
              {isHttpUrl(selected.url) ? (
                <a
                  className="primary external"
                  href={selected.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  {t("উৎসে বিজ্ঞপ্তি দেখুন", "View source listing")}
                  <ExternalLink />
                </a>
              ) : (
                <small>
                  {t(
                    "এই ব্যক্তিগত পোস্টে কোনো ওয়েব লিংক যুক্ত নেই।",
                    "No external web link attached to this personal capture.",
                  )}
                </small>
              )}
              <div className="cols">
                <button onClick={() => save(selected)}>
                  <Bookmark />
                  {s.saved?.includes(selected.id)
                    ? t("সেভ করা", "Saved")
                    : t("সেভ করুন", "Save job")}
                </button>
                <button
                  disabled={Boolean(selected.expired)}
                  onClick={() => !selected.expired && remind(selected)}
                >
                  <CalendarClock />
                  {t("রিমাইন্ডার", "Remind me")}
                </button>
              </div>
              <div className="calrow">
                <a
                  className="calbtn"
                  href={googleCalendarUrl(selected)}
                  target="_blank"
                  rel="noreferrer"
                >
                  <CalendarPlus />
                  {t("গুগল ক্যালেন্ডার", "Google Calendar")}
                </a>
                <button
                  type="button"
                  className="calbtn"
                  onClick={() => downloadIcs(selected)}
                >
                  <Download />
                  .ics
                </button>
              </div>
              {user && (
                <EligibilityQaSection
                  jobId={selected.id}
                  lang={bn ? "bn" : "en"}
                  t={t}
                />
              )}
              {user && <CoverLetterSection jobId={selected.id} t={t} />}
              {user && s.saved?.includes(selected.id) && (
                <SavedPipelineDetail
                  jobId={selected.id}
                  meta={s.saved_meta?.[selected.id]}
                  t={t}
                  busy={busy}
                  onSave={(payload) => updateSavedStatus(selected.id, payload)}
                />
              )}
              {selected.scope === "personal" && (
                <button
                  type="button"
                  className="danger"
                  disabled={busy}
                  onClick={() => void deletePersonalJob(selected)}
                >
                  <Trash2 />
                  {t("ব্যক্তিগত পোস্ট মুছুন", "Delete personal post")}
                </button>
              )}
            </div>
          )}
          {panel === "sources" && (
            <div className="form">
              <h2 id="modal-heading">{t("চাকরির উৎস", "Job sources")}</h2>
              <p>
                {t(
                  "প্রতি " +
                    s.minutes +
                    " মিনিটে এই ফিডগুলো দেখা হয়। সব নিয়োগদাতার সব পদ এখানে নাও থাকতে পারে।",
                  "These feeds are checked every " +
                    s.minutes +
                    " minutes. Coverage is limited to readable listings.",
                )}
              </p>
              <section className="evidence">
                <strong>{t("বিজ্ঞপ্তি বিশ্লেষণ", "Circular analysis")}</strong>
                <span>
                  {t("লোকাল AI", "Local AI")} · {s.ai.indexed}/{openJobs.length}
                </span>
                <span>
                  {t("সংযুক্তি খোঁজা হয়েছে", "Checked for attachments")} ·{" "}
                  {openJobs.filter((j) => j.pdf.status).length}/{openJobs.length}
                </span>
                <span>
                  {t("সংযুক্তি পড়া হয়েছে", "Listings with attachments read")} ·{" "}
                  {openJobs.filter((j) => j.pdf.methods?.length).length}
                </span>
                <span>
                  {t("মূল তথ্য পাওয়া গেছে", "Excerpts found")} ·{" "}
                  {["PDF", "OCR", "HTML"]
                    .map(
                      (k) =>
                        k +
                        " " +
                        openJobs.filter(
                          (j) =>
                            j.pdf.status === "evidence" && j.pdf.method === k,
                        ).length,
                    )
                    .join(" / ")}
                </span>
                <span>
                  {t("যাচাই বাকি বা পড়া যায়নি", "Review or unreadable")} ·{" "}
                  {
                    openJobs.filter(
                      (j) =>
                        j.pdf.status === "review" || j.pdf.status === "error",
                    ).length
                  }
                </span>
                <span>
                  AI Gateway ·{" "}
                  {s.ai.gateway === "off"
                    ? t("বন্ধ", "Off")
                    : s.ai.gateway === "local"
                      ? t("লোকাল Qwen", "Local Qwen")
                      : s.ai.gateway}
                </span>
                <span>
                  {t(
                    "মূল লেখার সঙ্গে মেলা AI উদ্ধৃতি",
                    "AI quotes matched to source",
                  )}{" "}
                  ·{" "}
                  {
                    openJobs.filter(
                      (j) =>
                        j.pdf.status === "evidence" &&
                        j.pdf.gateway === "verified",
                    ).length
                  }
                </span>
                <span>
                  {t("লাইভ SSE", "Live SSE")} ·{" "}
                  {liveConnected
                    ? t("সংযুক্ত", "Connected")
                    : t("পোলিং", "Polling")}
                </span>
                {s.config.vector_rag && (
                  <span>
                    {t("রিভার্স ভেক্টর RAG", "Reverse Vector RAG")} ·{" "}
                    {t(
                      `${toBnDigits(s.ai.vector_jobs ?? 0)}টি চাকরি`,
                      `${s.ai.vector_jobs ?? 0} jobs`,
                    )}
                    {s.ai.vector_backend ? ` (${s.ai.vector_backend})` : ""}
                  </span>
                )}
                {openJobs.some((j) => j.pdf.gateway === "content-blocked") && (
                  <small className="caution">
                    {t(
                      "গেটওয়ে অনুরোধ প্রত্যাখ্যান করেছে। স্থানীয় বিশ্লেষণ চলছে।",
                      "Gateway request blocked. Local extraction remains available.",
                    )}
                  </small>
                )}
              </section>
              {user && (
                <SubmitBoardSection t={t} reload={reload} flash={flash} />
              )}
              <OpenApiMcpSection t={t} flash={flash} />
              {s.sources.map((src) => (
                <div className="line" key={src.name}>
                  <div>
                    {isHttpUrl(src.url) ? (
                      <a target="_blank" href={src.url} rel="noreferrer">
                        {src.name} <ExternalLink />
                      </a>
                    ) : (
                      <strong>{src.name}</strong>
                    )}
                    <small>
                      {src.success ? datetime(src.success) : "—"}{" "}
                      {src.error && " · " + src.error}
                    </small>
                  </div>
                  <strong>{src.count}</strong>
                </div>
              ))}
            </div>
          )}
          {panel === "account" && user && (
            <div className="form">
              <h2 id="modal-heading">{user.name}</h2>
              <p>{user.email}</p>
              <div className="line">
                <strong className="cap green">
                  {user.plan} {t("প্ল্যান", "plan")}
                </strong>
                <small>
                  {user.pro_until && user.plan === "pro"
                    ? datetime(user.pro_until)
                    : t("বিলিং চালু হয়নি", "Billing off")}
                </small>
              </div>
              <button onClick={() => open("profile")}>
                <UserRound />
                {t("প্রোফাইল", "Preferences")}
              </button>
              <button onClick={() => open("settings")}>
                <Bell />
                {t("নোটিফিকেশন", "Notifications")}
              </button>
              {user.admin && (
                <button onClick={() => go("admin")}>
                  <ShieldCheck />
                  {t("অ্যাডমিন কনসোল", "Admin console")}
                </button>
              )}
              <ClipperSection s={s} t={t} reload={reload} />
              <button
                onClick={async () => {
                  if (await update("logout", "POST")) {
                    localStorage.removeItem("notify:" + user.id);
                    go("explore");
                  }
                }}
              >
                <LogOut />
                {t("লগআউট", "Sign out")}
              </button>
            </div>
          )}
        </Modal>
      )}
      {toast && (
        <div className="toast" role="status">
          {toast}
        </div>
      )}
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
