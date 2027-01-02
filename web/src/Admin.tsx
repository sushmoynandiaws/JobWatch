import { useEffect, useState, type FormEvent } from "react";
import { SponsorAdmin } from "./Sponsors";
import { ITDirectory } from "./ITDirectory";
import {
  AlertTriangle,
  Check,
  ExternalLink,
  Eye,
  FileCheck2,
  History,
  Layers3,
  Megaphone,
  Pause,
  Play,
  Plus,
  Radar,
  Radio,
  RefreshCw,
  Sparkles,
  Trash2,
  Users,
  X,
} from "lucide-react";
import {
  api,
  backfillVectors,
  dateLabel,
  datetime,
  isHttpUrl,
  scamFlagLabel,
  toBnDigits,
  watchStatusLabel,
  type Controls,
  type Plan,
  type RadarTopic,
  type SourceItem,
  type SourcePreset,
  type SourceTestResult,
  type State,
  type Translate,
  type User,
} from "./api";

type Save = (
  path: string,
  method: string,
  body?: unknown,
  msg?: string,
) => Promise<boolean>;

type AdminTab =
  | "users"
  | "sponsors"
  | "plans"
  | "sources"
  | "radar"
  | "submissions"
  | "activity";
type DynamicKind =
  | "rss"
  | "sitemap"
  | "ai_page"
  | "search_query"
  | "telegram_channel"
  | "ats";
type AtsProvider =
  | "greenhouse"
  | "lever"
  | "ashby"
  | "workable"
  | "workday"
  | "smartrecruiters"
  | "bamboohr"
  | "recruitee"
  | "breezy"
  | "easyjobs"
  | "trakstar"
  | "json_feed";
const ATS_PROVIDERS: AtsProvider[] = [
  "greenhouse",
  "lever",
  "ashby",
  "workable",
  "workday",
  "smartrecruiters",
  "bamboohr",
  "recruitee",
  "breezy",
  "easyjobs",
  "trakstar",
  "json_feed",
];

function normalizePlan(plan: Plan): Plan {
  return {
    id: plan.id,
    email: Boolean(plan.email),
    telegram: Boolean(plan.telegram),
    push: plan.push ?? true,
    reminder_limit: plan.reminder_limit ?? 0,
    agent_runs_per_day: plan.agent_runs_per_day ?? 0,
    ai_watches_limit: plan.ai_watches_limit ?? 0,
    social_captures_per_day: plan.social_captures_per_day ?? 0,
    auto_reminders: Boolean(plan.auto_reminders),
    briefings: Boolean(plan.briefings),
  };
}

function Person({
  user,
  save,
  t,
}: {
  user: User;
  save: Save;
  t: Translate;
}) {
  const [plan, setPlan] = useState(user.plan),
    [days, setDays] = useState(user.plan === "pro" && user.pro_until ? -1 : 0),
    [active, setActive] = useState(user.active);
  return (
    <div className="adminrow">
      <div>
        <strong>{user.name}</strong>
        <small>{user.email}</small>
        <small>
          {user.admin
            ? t("অ্যাডমিনিস্ট্রেটর", "Administrator")
            : user.pro_until && user.plan === "pro"
              ? t("মেয়াদ ", "Until ") + datetime(user.pro_until)
              : t("সদস্য", "Member")}
        </small>
      </div>
      {!user.admin && (
        <>
          <select
            aria-label={t("প্ল্যান", "Plan")}
            value={plan}
            onChange={(e) => setPlan(e.target.value)}
          >
            <option value="free">Free</option>
            <option value="pro">Pro</option>
          </select>
          <select
            aria-label={t("Pro মেয়াদ", "Pro duration")}
            disabled={plan === "free"}
            value={days}
            onChange={(e) => setDays(+e.target.value)}
          >
            {user.plan === "pro" && user.pro_until && (
              <option value={-1}>{t("বর্তমান মেয়াদ রাখুন", "Keep expiry")}</option>
            )}
            <option value={0}>{t("মেয়াদহীন", "No expiry")}</option>
            <option value={30}>{t("৩০ দিন", "30 days")}</option>
            <option value={365}>{t("৩৬৫ দিন", "365 days")}</option>
          </select>
          <label className="check">
            <input
              type="checkbox"
              checked={active}
              onChange={(e) => setActive(e.target.checked)}
            />
            {t("সক্রিয়", "Active")}
          </label>
          <button
            className="primary"
            onClick={() =>
              void save("admin/users/" + user.id, "PUT", {
                plan,
                active,
                days: days === -1 ? null : days,
              })
            }
          >
            {t("আপডেট", "Update")}
          </button>
        </>
      )}
    </div>
  );
}

function PlanForm({
  plan,
  save,
  t,
}: {
  plan: Plan;
  save: Save;
  t: Translate;
}) {
  const [p, set] = useState<Plan>(() => normalizePlan(plan));
  useEffect(() => {
    set(normalizePlan(plan));
  }, [plan]);
  return (
    <div className="panel form">
      <h2 className="cap">{p.id}</h2>
      <label>
        {t(
          "সক্রিয় রিমাইন্ডার সীমা (০ = সীমাহীন)",
          "Active reminder limit (0 for unlimited)",
        )}
        <input
          type="number"
          min={0}
          value={p.reminder_limit}
          onChange={(e) => set({ ...p, reminder_limit: +e.target.value })}
        />
      </label>
      <label>
        {t("দৈনিক AI স্কাউট রান সীমা", "Agent scout runs / day")}
        <input
          type="number"
          min={0}
          value={p.agent_runs_per_day}
          onChange={(e) => set({ ...p, agent_runs_per_day: +e.target.value })}
        />
      </label>
      <label>
        {t("সর্বোচ্চ AI ওয়াচ সংখ্যা", "Max AI watches")}
        <input
          type="number"
          min={0}
          value={p.ai_watches_limit}
          onChange={(e) => set({ ...p, ai_watches_limit: +e.target.value })}
        />
      </label>
      <label>
        {t("দৈনিক সোশ্যাল ক্যাপচার সীমা", "Social captures / day")}
        <input
          type="number"
          min={0}
          value={p.social_captures_per_day}
          onChange={(e) =>
            set({ ...p, social_captures_per_day: +e.target.value })
          }
        />
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={p.email}
          onChange={(e) => set({ ...p, email: e.target.checked })}
        />
        {t("ইমেইল অ্যালার্ট", "Email alerts")}
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={p.telegram}
          onChange={(e) => set({ ...p, telegram: e.target.checked })}
        />
        {t("টেলিগ্রাম অ্যালার্ট", "Telegram alerts")}
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={Boolean(p.push)}
          onChange={(e) => set({ ...p, push: e.target.checked })}
        />
        {t("ওয়েব পুশ অ্যালার্ট", "Web Push alerts")}
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={p.auto_reminders}
          onChange={(e) => set({ ...p, auto_reminders: e.target.checked })}
        />
        {t("স্বয়ংক্রিয় রিমাইন্ডার", "Auto-reminders")}
      </label>
      <label className="check">
        <input
          type="checkbox"
          checked={p.briefings}
          onChange={(e) => set({ ...p, briefings: e.target.checked })}
        />
        {t("স্মার্ট ব্রিফিং", "Smart briefings")}
      </label>
      <button
        className="primary"
        onClick={() =>
          void save("admin/plans/" + p.id, "PUT", {
            reminder_limit: p.reminder_limit,
            email: p.email,
            telegram: p.telegram,
            push: Boolean(p.push),
            agent_runs_per_day: p.agent_runs_per_day,
            ai_watches_limit: p.ai_watches_limit,
            social_captures_per_day: p.social_captures_per_day,
            auto_reminders: p.auto_reminders,
            briefings: p.briefings,
          })
        }
      >
        {t("প্ল্যান সেভ করুন", "Save plan")}
      </button>
    </div>
  );
}

function AddSourceForm({
  save,
  t,
  onAdded,
  initialPreset,
}: {
  save: Save;
  t: Translate;
  onAdded: () => void;
  initialPreset?: SourcePreset | null;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<DynamicKind>("rss");
  const [url, setUrl] = useState("");
  const [sector, setSector] = useState<"govt" | "private">("private");
  const [intervalMin, setIntervalMin] = useState(60);
  const [urlRegex, setUrlRegex] = useState("");
  const [tgChannel, setTgChannel] = useState("");
  const [atsProvider, setAtsProvider] = useState<AtsProvider>("greenhouse");
  const [atsSlug, setAtsSlug] = useState("");
  const [atsLocations, setAtsLocations] = useState(
    "bangladesh,dhaka,remote,anywhere",
  );
  const [enabled, setEnabled] = useState(true);
  const [testing, setTesting] = useState(false);
  const [testErr, setTestErr] = useState("");
  const [preview, setPreview] = useState<SourceTestResult | null>(null);

  useEffect(() => {
    if (!initialPreset) return;
    const validKinds: DynamicKind[] = [
      "rss",
      "sitemap",
      "ai_page",
      "search_query",
      "telegram_channel",
      "ats",
    ];
    const k = validKinds.includes(initialPreset.kind as DynamicKind)
      ? (initialPreset.kind as DynamicKind)
      : "rss";
    const cfg = initialPreset.config || {};
    setName(initialPreset.name || "");
    setKind(k);
    setSector(initialPreset.sector === "govt" ? "govt" : "private");
    setIntervalMin(initialPreset.interval_min || 60);
    setUrl(
      k === "search_query"
        ? String(cfg.query || initialPreset.url || "")
        : initialPreset.url || "",
    );
    setUrlRegex(String(cfg.pattern || cfg.url_pattern || ""));
    setTgChannel(String(cfg.channel || ""));
    const prov = String(cfg.provider || "greenhouse");
    if (ATS_PROVIDERS.includes(prov as AtsProvider)) {
      setAtsProvider(prov as AtsProvider);
    }
    setAtsSlug(String(cfg.board_token || cfg.token || cfg.slug || ""));
    if (Array.isArray(cfg.locations) && cfg.locations.length) {
      setAtsLocations(cfg.locations.join(","));
    } else if (typeof cfg.location_filter === "string" && cfg.location_filter) {
      setAtsLocations(cfg.location_filter);
    } else {
      setAtsLocations("bangladesh,dhaka,remote,anywhere");
    }
    setPreview(null);
    setTestErr("");
  }, [initialPreset]);

  const noUrlKind =
    kind === "search_query" || kind === "telegram_channel" || kind === "ats";

  const cleanChannel = (raw: string) =>
    raw
      .trim()
      .replace(/^https?:\/\/(?:www\.)?t\.me\/(?:s\/)?/i, "")
      .replace(/\/+$/, "");

  const buildConfig = () => {
    const cfg: Record<string, unknown> = {};
    if (kind === "sitemap" && urlRegex.trim()) {
      cfg.pattern = urlRegex.trim();
      cfg.url_pattern = urlRegex.trim();
    }
    if (kind === "search_query" && url.trim()) {
      cfg.query = url.trim();
    }
    if (kind === "telegram_channel" && tgChannel.trim()) {
      cfg.channel = cleanChannel(tgChannel);
    }
    if (kind === "ats") {
      const slug = atsSlug.trim();
      const locList = atsLocations
        .split(",")
        .map((x) => x.trim())
        .filter(Boolean);
      cfg.provider = atsProvider;
      cfg.token = slug;
      cfg.board_token = slug;
      cfg.slug = slug;
      cfg.location_filter = locList.join(",");
      cfg.locations = locList;
    }
    return cfg;
  };

  function validateSourceInput(): string | null {
    if (kind === "search_query") {
      if (!url.trim())
        return t("সার্চ কুয়েরি লিখুন।", "Enter a search query first.");
    } else if (kind === "telegram_channel") {
      if (!cleanChannel(tgChannel))
        return t(
          "পাবলিক টেলিগ্রাম চ্যানেলের ইউজারনেম লিখুন (যেমন @bdjobcircular)।",
          "Enter a public Telegram channel username (e.g. @bdjobcircular).",
        );
    } else if (kind === "ats") {
      if (!atsSlug.trim())
        return t(
          "ATS বোর্ড টোকেন বা স্লাগ লিখুন।",
          "Enter the ATS board token / slug.",
        );
    } else if (!url.trim()) {
      return t("উৎসের HTTPS লিংক লিখুন।", "Enter a source URL first.");
    }
    return null;
  }

  async function runPreview() {
    const errMsg = validateSourceInput();
    if (errMsg) {
      setTestErr(errMsg);
      return;
    }
    setTesting(true);
    setTestErr("");
    setPreview(null);
    try {
      const res = await api<SourceTestResult>(
        "admin/sources/test",
        "POST",
        {
          url: noUrlKind ? "" : url.trim(),
          kind,
          sector,
          config: buildConfig(),
        },
        60000,
      );
      setPreview(res);
    } catch (e) {
      setTestErr((e as Error).message);
    } finally {
      setTesting(false);
    }
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const cleanName = name.trim();
    if (cleanName.includes("/")) {
      setTestErr(
        t(
          "উৎসের নামে '/' চিহ্ন ব্যবহার করা যাবে না।",
          "Source name cannot contain '/'.",
        ),
      );
      return;
    }
    const errMsg = validateSourceInput();
    if (errMsg) {
      setTestErr(errMsg);
      return;
    }
    setTestErr("");
    const ok = await save(
      "admin/sources",
      "POST",
      {
        name: cleanName,
        url: noUrlKind ? "" : url.trim(),
        kind,
        sector,
        interval_min: Number(intervalMin),
        enabled,
        config: buildConfig(),
      },
      t("নতুন ডাইনামিক উৎস যুক্ত হয়েছে", "Dynamic source added"),
    );
    if (ok) {
      setName("");
      setUrl("");
      setUrlRegex("");
      setTgChannel("");
      setAtsSlug("");
      setAtsLocations("bangladesh,dhaka,remote,anywhere");
      setPreview(null);
      setTestErr("");
      onAdded();
    }
  }

  const presetInstructions =
    typeof initialPreset?.config?.instructions === "string"
      ? initialPreset.config.instructions.trim()
      : "";

  return (
    <form className="subpanel form" onSubmit={(e) => void submit(e)}>
      <h3>{t("নতুন ডাইনামিক উৎস যুক্ত করুন", "Add dynamic source")}</h3>
      {presetInstructions && (
        <div className="callout">
          <strong>{t("সেটআপ নির্দেশিকা", "Setup instructions")}</strong>
          <span>{presetInstructions}</span>
        </div>
      )}
      <div className="cols">
        <label>
          {t("উৎসের নাম", "Source name")}
          <input
            required
            maxLength={80}
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={t("যেমন: বুয়েট ক্যারিয়ার", "e.g. BUET Careers")}
          />
        </label>
        <label>
          {t("ধরন", "Type")}
          <select
            value={kind}
            onChange={(e) => {
              setKind(e.target.value as DynamicKind);
              setPreview(null);
              setTestErr("");
            }}
          >
            <option value="rss">{t("RSS ফিড", "RSS")}</option>
            <option value="sitemap">{t("সাইটম্যাপ", "Sitemap")}</option>
            <option value="ai_page">
              {t("AI ক্যারিয়ার পেজ", "AI Career Page")}
            </option>
            <option value="search_query">
              {t("ওয়েব সার্চ কুয়েরি", "Web Search Query")}
            </option>
            <option value="telegram_channel">
              {t("পাবলিক টেলিগ্রাম চ্যানেল", "Public Telegram Channel")}
            </option>
            <option value="ats">
              {t(
                "ATS বোর্ড ও রিমোট ফিড (Greenhouse / Workday / ইত্যাদি)",
                "ATS Board & Remote Feed (Greenhouse / Workday / …)",
              )}
            </option>
          </select>
        </label>
      </div>
      {kind === "telegram_channel" ? (
        <label>
          {t("পাবলিক টেলিগ্রাম চ্যানেল ইউজারনেম", "Public Telegram channel username")}
          <input
            required
            value={tgChannel}
            onChange={(e) => setTgChannel(e.target.value)}
            placeholder="@bdjobcircular"
          />
          <small>
            {t(
              "শুধু পাবলিক টেলিগ্রাম চ্যানেল (t.me/s/username) সমর্থিত।",
              "Only public Telegram channels (t.me/s/username) are supported.",
            )}
          </small>
        </label>
      ) : kind === "ats" ? (
        <>
          <div className="cols">
            <label>
              {t("ATS প্রোভাইডার", "ATS provider")}
              <select
                value={atsProvider}
                onChange={(e) => setAtsProvider(e.target.value as AtsProvider)}
              >
                <option value="greenhouse">Greenhouse</option>
                <option value="lever">Lever</option>
                <option value="ashby">Ashby</option>
                <option value="workable">Workable</option>
                <option value="workday">Workday (tenant|wdN|site)</option>
                <option value="smartrecruiters">SmartRecruiters</option>
                <option value="bamboohr">BambooHR</option>
                <option value="recruitee">Recruitee</option>
                <option value="breezy">BreezyHR</option>
                <option value="easyjobs">Easy.jobs</option>
                <option value="trakstar">Trakstar Hire</option>
                <option value="json_feed">
                  Remote JSON Feed (remotive / jobicy)
                </option>
              </select>
            </label>
            <label>
              {t("বোর্ড টোকেন / স্লাগ", "Board token / slug")}
              <input
                required
                value={atsSlug}
                onChange={(e) => setAtsSlug(e.target.value)}
                placeholder={
                  atsProvider === "workday"
                    ? "tenant|wd5|External"
                    : atsProvider === "json_feed"
                      ? "remotive"
                      : "company-slug"
                }
              />
            </label>
          </div>
          <label>
            {t(
              "লোকেশন ফিল্টার (কমা দিয়ে আলাদা)",
              "Location filter (comma separated)",
            )}
            <input
              value={atsLocations}
              onChange={(e) => setAtsLocations(e.target.value)}
              placeholder="bangladesh,dhaka,remote,anywhere"
            />
          </label>
        </>
      ) : (
        <label>
          {kind === "search_query"
            ? t("সার্চ কুয়েরি", "Search query")
            : t("উৎসের লিংক (HTTPS)", "Source URL (HTTPS)")}
          <input
            required
            type={kind === "search_query" ? "text" : "url"}
            value={url}
            onChange={(e) => setUrl(e.target.value)}
            placeholder={
              kind === "search_query"
                ? 'site:example.org "hiring" Bangladesh'
                : "https://example.org/careers"
            }
          />
        </label>
      )}
      <div className="cols">
        <label>
          {t("চাকরির ধরন", "Sector")}
          <select
            value={sector}
            onChange={(e) => setSector(e.target.value as "govt" | "private")}
          >
            <option value="govt">{t("সরকারি", "Government")}</option>
            <option value="private">{t("বেসরকারি", "Non-government")}</option>
          </select>
        </label>
        <label>
          {t("চেক ব্যবধান (মিনিট)", "Interval (minutes)")}
          <input
            type="number"
            min={15}
            max={1440}
            value={intervalMin}
            onChange={(e) => setIntervalMin(Number(e.target.value))}
          />
        </label>
      </div>
      {kind === "sitemap" && (
        <label>
          {t("সাইটম্যাপ URL রেজেক্স (ঐচ্ছিক)", "Sitemap URL regex (optional)")}
          <input
            value={urlRegex}
            onChange={(e) => setUrlRegex(e.target.value)}
            placeholder="/careers/.*"
          />
        </label>
      )}
      <label className="check">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => setEnabled(e.target.checked)}
        />
        {t("যুক্ত করার পরপরই সক্রিয় রাখুন", "Enable immediately")}
      </label>
      <div className="watchactions">
        <button
          type="button"
          className="soft"
          disabled={testing}
          onClick={() => void runPreview()}
        >
          <Eye />
          {testing
            ? t("পরীক্ষা চলছে…", "Testing…")
            : t("টেস্ট প্রিভিউ", "Test Preview")}
        </button>
        <button className="primary" type="submit" disabled={testing}>
          <Plus />
          {t("উৎস সেভ করুন", "Save source")}
        </button>
      </div>
      {testErr && <p role="alert">{testErr}</p>}
      {preview &&
        (() => {
          const previewItems = preview.items ?? [];
          const previewTotal = preview.total ?? previewItems.length;
          return (
            <div className="evidence">
              <strong>
                {preview.ok
                  ? t("প্রিভিউ সফল", "Preview succeeded")
                  : t("প্রিভিউতে সতর্কতা রয়েছে", "Preview returned warnings")}{" "}
                · {previewTotal} {t("টি পদ", "openings")}
              </strong>
              {(preview.warnings ?? []).map((w, i) => (
                <small key={i} className="caution">
                  {w}
                </small>
              ))}
              {previewItems.length === 0 ? (
                <small>
                  {t(
                    "কোনো নমুনা পদ পাওয়া যায়নি।",
                    "No sample openings extracted.",
                  )}
                </small>
              ) : (
                previewItems.map((item, idx) => (
                  <div className="previewrow" key={idx}>
                    <strong>{item.title}</strong>
                    <small>
                      {item.org}
                      {item.location ? " · " + item.location : ""}
                      {item.grade
                        ? " · " + t("গ্রেড ", "Grade ") + item.grade
                        : ""}
                      {item.deadline
                        ? " · " +
                          t("শেষ সময় ", "Deadline ") +
                          dateLabel(item.deadline)
                        : ""}
                    </small>
                    {item.info && <small>{item.info}</small>}
                    {isHttpUrl(item.url) && (
                      <a href={item.url} target="_blank" rel="noreferrer">
                        {t("উৎস লিংক", "Source link")} <ExternalLink />
                      </a>
                    )}
                  </div>
                ))
              )}
            </div>
          );
        })()}
    </form>
  );
}

function sourceKindLabel(kind: string | undefined, t: Translate) {
  switch (kind) {
    case "rss":
      return "RSS";
    case "sitemap":
      return t("সাইটম্যাপ", "Sitemap");
    case "ai_page":
      return t("AI পেজ", "AI Page");
    case "search_query":
      return t("সার্চ কুয়েরি", "Search Query");
    case "telegram_channel":
      return t("টেলিগ্রাম চ্যানেল", "Telegram Channel");
    case "ats":
      return "ATS";
    case "html_jsonld":
      return "JSON-LD / HTML";
    case "json_feed":
      return t("JSON ফিড", "JSON Feed");
    default:
      return t("বিল্ট-ইন", "Built-in");
  }
}

export function Admin({
  state,
  refresh,
  update,
  t,
  flash,
}: {
  state: State;
  refresh: () => Promise<unknown>;
  update: Save;
  t: Translate;
  flash?: (msg: string) => void;
}) {
  const [tab, set] = useState<AdminTab>("users"),
    [info, load] = useState<Controls>(),
    [q, search] = useState(""),
    [err, error] = useState(""),
    [backfilling, setBackfilling] = useState(false),
    [showAddSource, setShowAddSource] = useState(false),
    [selectedPreset, setSelectedPreset] = useState<SourcePreset | null>(null),
    [presets, setPresets] = useState<SourcePreset[]>([]),
    [radarTopics, setRadarTopics] = useState<RadarTopic[] | null>(null),
    [radarRunningId, setRadarRunningId] = useState<number | null>(null),
    [radarMsg, setRadarMsg] = useState(""),
    [radarErr, setRadarErr] = useState(""),
    [showAddRadar, setShowAddRadar] = useState(false),
    [rName, setRName] = useState(""),
    [rQuery, setRQuery] = useState(""),
    [rSector, setRSector] = useState<"all" | "govt" | "private">("all"),
    [rCadence, setRCadence] = useState(12),
    [rSocial, setRSocial] = useState(true),
    [rEnabled, setREnabled] = useState(true);

  const reload = () =>
    api<Controls>("admin")
      .then((data) => {
        load(data);
        if (data.radar_topics) setRadarTopics(data.radar_topics);
        error("");
      })
      .catch((e) => error((e as Error).message));

  const loadPresets = () =>
    api<SourcePreset[] | { presets?: SourcePreset[] }>("admin/presets")
      .then((res) => {
        const list = Array.isArray(res) ? res : res.presets || [];
        setPresets(list);
      })
      .catch(() => setPresets([]));

  const loadRadar = () =>
    api<RadarTopic[] | { topics?: RadarTopic[] }>("admin/radar")
      .then((res) => {
        const list = Array.isArray(res) ? res : res.topics || [];
        setRadarTopics(list);
      })
      .catch(() => {
        // Fallback cleanly to info?.radar_topics if dedicated endpoint is absent
      });

  useEffect(() => {
    void reload();
    void loadPresets();
  }, []);

  useEffect(() => {
    if (tab === "sources") void loadPresets();
    if (tab === "radar") void loadRadar();
  }, [tab]);

  const save: Save = async (...args) => {
    const ok = await update(...args);
    if (ok) await reload();
    return ok;
  };

  async function runBackfill() {
    if (backfilling) return;
    setBackfilling(true);
    try {
      const res = await backfillVectors();
      flash?.(
        res.started === false
          ? t(
              "ভেক্টর ব্যাকফিল আগে থেকেই চলছে",
              "Vector backfill is already running",
            )
          : t("ভেক্টর ব্যাকফিল শুরু হয়েছে", "Vector backfill started"),
      );
      await reload();
    } catch (e) {
      const msg = (e as Error).message;
      flash?.(msg);
      error(msg);
    } finally {
      setBackfilling(false);
    }
  }

  const submissions = info?.submissions || [];
  const pendingCount = submissions.filter((x) => x.status === "pending").length;
  const customSources = state.sources.filter((s) => s.custom);
  const builtinSources = state.sources.filter((s) => !s.custom);
  const existingSourceNames = new Set(state.sources.map((s) => s.name));
  const topics = radarTopics ?? info?.radar_topics ?? [];

  const navItems: {
    id: AdminTab;
    label: string;
    Icon: typeof Users;
    badge?: number;
  }[] = [
    { id: "users", label: t("ব্যবহারকারী", "Users"), Icon: Users },
    { id: "plans", label: t("প্ল্যান", "Plans"), Icon: Layers3 },
    { id: "sponsors", label: t("বিজ্ঞাপন", "Sponsorships"), Icon: Megaphone },
    { id: "sources", label: t("উৎস", "Sources"), Icon: Radio },
    { id: "radar", label: t("রাডার", "Radar"), Icon: Radar },
    {
      id: "submissions",
      label: t("সাবমিশন", "Submissions"),
      Icon: FileCheck2,
      badge: pendingCount,
    },
    { id: "activity", label: t("কার্যক্রম", "Activity"), Icon: History },
  ];

  async function runRadarTopic(topic: RadarTopic) {
    setRadarMsg("");
    setRadarErr("");
    setRadarRunningId(topic.id);
    try {
      type RadarRunPayload = {
        found?: number;
        merged?: number;
        blocked_scams?: number;
        error?: string | null;
        status?: string;
      };
      const res = await api<
        RadarRunPayload & {
          ok?: boolean;
          result?: RadarRunPayload;
          topic?: RadarTopic;
        }
      >(`admin/radar/${topic.id}/run`, "POST", undefined, 60000);
      await reload();
      await loadRadar();
      const runRes = res.result ?? res;
      if (runRes.error || runRes.status === "error") {
        setRadarErr(
          runRes.error ||
            t(
              `"${topic.name}" রান ব্যর্থ হয়েছে।`,
              `"${topic.name}" run failed.`,
            ),
        );
      } else {
        const found = runRes.found ?? 0;
        const merged = runRes.merged ?? 0;
        const blocked = runRes.blocked_scams ?? 0;
        setRadarMsg(
          t(
            `"${topic.name}" রান সম্পন্ন — ${toBnDigits(found)}টি নতুন, ${toBnDigits(merged)}টি মার্জ, ${toBnDigits(blocked)}টি স্ক্যাম ব্লক।`,
            `"${topic.name}" finished — ${found} new, ${merged} merged, ${blocked} scam(s) blocked.`,
          ),
        );
      }
    } catch (e) {
      setRadarErr((e as Error).message);
    } finally {
      setRadarRunningId(null);
    }
  }

  async function createRadarTopic(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setRadarMsg("");
    setRadarErr("");
    const ok = await save(
      "admin/radar",
      "POST",
      {
        name: rName.trim(),
        query: rQuery.trim(),
        sector: rSector,
        include_social: rSocial,
        cadence_hours: Number(rCadence),
        enabled: rEnabled,
      },
      t("নতুন রাডার টপিক যুক্ত হয়েছে", "Radar topic created"),
    );
    if (ok) {
      setRName("");
      setRQuery("");
      setRSector("all");
      setRCadence(12);
      setRSocial(true);
      setREnabled(true);
      setShowAddRadar(false);
      await loadRadar();
    }
  }

  const activeTitle =
    navItems.find((item) => item.id === tab)?.label || t("অ্যাডমিন", "Admin");

  const renderSourceRow = (s: SourceItem) => {
    const isEnabled = s.enabled ?? true;
    return (
      <div className="adminrow" key={s.name}>
        <div>
          <div className="meta">
            {isHttpUrl(s.url) ? (
              <a href={s.url} target="_blank" rel="noreferrer">
                {s.name}
              </a>
            ) : (
              <strong>{s.name}</strong>
            )}
            <span className={"tag " + (s.custom ? "capture" : "personal")}>
              {sourceKindLabel(s.kind, t)}
            </span>
            {s.sector && (
              <span className="tag personal">
                {s.sector === "govt"
                  ? t("সরকারি", "Govt")
                  : t("বেসরকারি", "Non-govt")}
              </span>
            )}
            {s.running && <span className="tag capture">{t("স্ক্যান চলছে", "Scanning")}</span>}
            {!isEnabled && (
              <span className="tag paused">{t("বিরতিতে", "Paused")}</span>
            )}
          </div>
          {s.kind === "search_query" &&
            typeof s.config?.query === "string" &&
            s.config.query.trim() && (
              <small>
                {t("কুয়েরি", "Query")}: {s.config.query}
              </small>
            )}
          {s.kind === "telegram_channel" &&
            typeof s.config?.channel === "string" &&
            s.config.channel.trim() && (
              <small>
                {t("চ্যানেল", "Channel")}: {s.config.channel}
              </small>
            )}
          {s.kind === "ats" &&
            typeof s.config?.provider === "string" && (
              <small>
                ATS: {s.config.provider} /{" "}
                {String(
                  s.config.board_token || s.config.token || s.config.slug || "",
                )}
              </small>
            )}
          <small>
            {s.count} {t("টি পদ", "rows")}
            {s.interval_min
              ? " · " + s.interval_min + t(" মি.", "m")
              : ""}{" "}
            · {s.error || (s.checked ? "OK" : t("অপেক্ষায়", "Pending"))} · {s.checked ? datetime(s.checked) : "—"}
          </small>
          {s.pagination && (
            <small>
              {t("পরবর্তী পৃষ্ঠা", "Next page")} {s.pagination.next_page}
              {s.pagination.total_pages > 0 && " / " + s.pagination.total_pages}
            </small>
          )}
          {Boolean(s.failures) && (
            <small>
              {t("টানা ব্যর্থতা", "Consecutive failures")} {s.failures}
              {s.resume_at ? " · " + t("আবার চালু হবে", "Resumes") + " " + datetime(s.resume_at) : ""}
            </small>
          )}
          {isEnabled &&
            (typeof s.bandit_rate === "number" || Boolean(s.next_due)) && (
              <small className={s.error ? "" : "green"}>
                {s.custom && typeof s.bandit_rate === "number" && (
                  <>
                    {t("ব্যান্ডিট হার", "Bandit hit rate")}:{" "}
                    {t(
                      toBnDigits(Math.round(s.bandit_rate * 100)) + "%",
                      Math.round(s.bandit_rate * 100) + "%",
                    )}
                  </>
                )}
                {s.custom && typeof s.bandit_rate === "number" && s.next_due ? " · " : ""}
                {s.next_due && (
                  <>
                    {s.error ? t("আবার চেষ্টা", "Retry") : t("পরবর্তী চেক", "Next check")} {datetime(s.next_due)}
                  </>
                )}
              </small>
            )}
        </div>
        <div className="watchactions">
          <button
            type="button"
            onClick={() =>
              void save(
                "admin/sources/" + encodeURIComponent(s.name),
                "PUT",
                { enabled: !isEnabled },
                isEnabled
                  ? t("উৎসটি বিরতিতে রাখা হয়েছে", "Source paused")
                  : t("উৎসটি সক্রিয় করা হয়েছে", "Source enabled"),
              )
            }
          >
            {isEnabled ? <Pause /> : <Play />}
            {isEnabled ? t("বিরতি", "Pause") : t("চালু", "Enable")}
          </button>
          {s.custom && (
            <button
              type="button"
              className="icon"
              aria-label={t("উৎস মুছুন", "Delete source")}
              onClick={() => {
                if (
                  confirm(
                    t(
                      `"${s.name}" কাস্টম উৎসটি মুছে ফেলবেন?`,
                      `Delete custom source "${s.name}"?`,
                    ),
                  )
                ) {
                  void save(
                    "admin/sources/" + encodeURIComponent(s.name),
                    "DELETE",
                    undefined,
                    t("উৎস মুছে ফেলা হয়েছে", "Source deleted"),
                  );
                }
              }}
            >
              <Trash2 />
            </button>
          )}
        </div>
      </div>
    );
  };

  return (
    <div className="wrap admin">
      <div className="stack">
        <h2>{t("অ্যাডমিন কনসোল", "Admin console")}</h2>
        {navItems.map(({ id, label, Icon, badge }) => (
          <button
            className={tab === id ? "subactive" : "plain"}
            key={id}
            onClick={() => {
              set(id);
              void reload();
            }}
          >
            <Icon />
            {label}
            {!!badge && <span className="pillcount">{badge}</span>}
          </button>
        ))}
      </div>
      <div className="stack">
        {err && <p role="alert">{err}</p>}
        <h1>{activeTitle}</h1>
        {tab === "sponsors" && <SponsorAdmin t={t} refresh={refresh} />}
        {tab === "users" && (
          <div className="panel">
            <input
              placeholder={t("অ্যাকাউন্ট খুঁজুন", "Search accounts")}
              aria-label={t("অ্যাকাউন্ট খুঁজুন", "Search accounts")}
              value={q}
              onChange={(e) => search(e.target.value)}
            />
            {info?.users
              .filter((u) =>
                (u.name + u.email).toLowerCase().includes(q.toLowerCase()),
              )
              .map((u) => (
                <Person
                  key={u.id + "-" + u.plan + u.pro_until}
                  user={u}
                  save={save}
                  t={t}
                />
              ))}
          </div>
        )}
        {tab === "plans" && (
          <>
            <p>
              {t(
                "অ্যাডমিন ব্যবহারকারীদের Free বা Pro প্ল্যান নির্ধারণ করেন। বিলিং চালু নেই। পরিবর্তন নতুন রিমাইন্ডার, স্কাউট রান ও ব্রিফিংয়ে কার্যকর হবে।",
                "Free and Pro are assigned by an administrator. Billing is off. Changes affect new reminders, scout runs, captures, and future delivery.",
              )}
            </p>
            <div className="cols">
              {state.plans.map((p) => (
                <PlanForm key={p.id} plan={p} save={save} t={t} />
              ))}
            </div>
          </>
        )}
        {tab === "sources" && (
          <div className="panel form">
            <div className="watchactions">
              <button
                disabled={state.syncing}
                className="primary"
                onClick={() => void save("admin/sync", "POST")}
              >
                <RefreshCw />{" "}
                {state.syncing
                  ? t("স্ক্যান চলছে", "Scanning")
                  : t("এখনই স্ক্যান করুন", "Scan now")}
              </button>
              <button
                type="button"
                className="soft"
                aria-expanded={showAddSource}
                onClick={() => {
                  setSelectedPreset(null);
                  setShowAddSource(!showAddSource);
                }}
              >
                <Plus />
                {showAddSource
                  ? t("ফর্ম বন্ধ করুন", "Hide form")
                  : t("নতুন ডাইনামিক উৎস যুক্ত করুন", "Add dynamic source")}
              </button>
            </div>
            <ITDirectory t={t} />
            {presets.length > 0 && (
              <div className="subsection">
                <h3>
                  {t(
                    "প্রস্তাবিত বাংলাদেশি হাব (১ ক্লিকে যুক্ত করুন)",
                    "Recommended BD Hubs (1-click presets)",
                  )}
                </h3>
                <div className="presetgrid">
                  {presets.map((preset) => {
                    const exists = existingSourceNames.has(preset.name);
                    const needsSetup =
                      (["rss", "sitemap", "ai_page"].includes(preset.kind) &&
                        !preset.url?.trim()) ||
                      (preset.kind === "telegram_channel" &&
                        !String(preset.config?.channel || "").trim()) ||
                      (preset.kind === "ats" &&
                        !String(
                          preset.config?.board_token ||
                            preset.config?.token ||
                            preset.config?.slug ||
                            "",
                        ).trim());
                    return (
                      <div className="presetcard" key={preset.name}>
                        <div className="meta">
                          <strong>{preset.name}</strong>
                          <span className="tag capture">
                            {sourceKindLabel(preset.kind, t)}
                          </span>
                          <span className="tag personal">
                            {preset.sector === "govt"
                              ? t("সরকারি", "Govt")
                              : t("বেসরকারি", "Non-govt")}
                          </span>
                        </div>
                        <small>{preset.description}</small>
                        <div className="watchactions">
                          {(!needsSetup || exists) && (
                            <button
                              type="button"
                              className="soft"
                              disabled={exists}
                              onClick={() =>
                                void save(
                                  "admin/sources",
                                  "POST",
                                  {
                                    name: preset.name,
                                    kind: preset.kind,
                                    url: preset.url,
                                    sector: preset.sector,
                                    interval_min: preset.interval_min,
                                    enabled: true,
                                    config: preset.config || {},
                                  },
                                  t(
                                    "প্রিসেট উৎস যুক্ত হয়েছে",
                                    "Preset source added",
                                  ),
                                )
                              }
                            >
                              {exists ? <Check /> : <Plus />}
                              {exists
                                ? t("যুক্ত আছে", "Added")
                                : t("যুক্ত করুন", "Add")}
                            </button>
                          )}
                          {!exists && (
                            <button
                              type="button"
                              className={needsSetup ? "soft" : undefined}
                              onClick={() => {
                                setSelectedPreset(preset);
                                setShowAddSource(true);
                              }}
                            >
                              {t("কাস্টমাইজ", "Customize")}
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}
            {showAddSource && (
              <AddSourceForm
                save={save}
                t={t}
                initialPreset={selectedPreset}
                onAdded={() => {
                  setSelectedPreset(null);
                  setShowAddSource(false);
                }}
              />
            )}
            {customSources.length > 0 && (
              <div>
                <h3>
                  {t("কাস্টম ডাইনামিক উৎস", "Custom dynamic sources")} (
                  {customSources.length})
                </h3>
                {customSources.map(renderSourceRow)}
              </div>
            )}
            <div>
              <h3>
                {t("বিল্ট-ইন উৎস", "Built-in sources")} ({builtinSources.length})
              </h3>
              {builtinSources.map(renderSourceRow)}
            </div>
          </div>
        )}
        {tab === "radar" && (
          <div className="panel form">
            <p>
              {t(
                "স্বয়ংক্রিয় বাংলাদেশ রাডার নির্ধারিত সময় পর পর ওয়েব ও পাবলিক সোশ্যাল পোস্ট ঘুরে যাচাইকৃত বিজ্ঞপ্তি মূল ক্যাটালগে যুক্ত করে।",
                "Autonomous BD Radar rotates across open-web and public social topics on a budget-safe schedule to keep the shared catalog fresh.",
              )}
            </p>
            <div className="statgrid">
              <div className="statcard">
                <small>
                  {t("সক্রিয় সার্চ প্রোভাইডার", "Active search providers")}
                </small>
                <strong>
                  {state.config.search_providers?.length
                    ? state.config.search_providers.join(", ")
                    : state.config.search_provider ||
                      info?.scout_stats?.provider ||
                      "off"}
                </strong>
              </div>
              <div className="statcard">
                <small>{t("দৈনিক বাজেট", "Daily budget")}</small>
                <strong>
                  {info?.scout_stats?.queries_today ?? 0} /{" "}
                  {info?.scout_stats?.daily_budget ?? 0}
                </strong>
              </div>
              <div className="statcard">
                <small>{t("রাডার স্ট্যাটাস", "Radar status")}</small>
                <strong className={state.config.radar_enabled ? "green" : ""}>
                  {state.config.radar_enabled
                    ? t("চালু", "Enabled")
                    : t("অপেক্ষমাণ", "Standby")}
                </strong>
              </div>
            </div>
            <div className="watchactions">
              <button
                type="button"
                className="soft"
                aria-expanded={showAddRadar}
                onClick={() => setShowAddRadar(!showAddRadar)}
              >
                <Plus />
                {showAddRadar
                  ? t("ফর্ম বন্ধ করুন", "Hide form")
                  : t("নতুন রাডার টপিক যুক্ত করুন", "Add Radar Topic")}
              </button>
            </div>
            {showAddRadar && (
              <form
                className="subpanel form"
                onSubmit={(e) => void createRadarTopic(e)}
              >
                <h3>{t("নতুন রাডার টপিক", "Add Radar Topic")}</h3>
                <div className="cols">
                  <label>
                    {t("টপিকের নাম", "Topic name")}
                    <input
                      required
                      maxLength={80}
                      value={rName}
                      onChange={(e) => setRName(e.target.value)}
                      placeholder={t(
                        "যেমন: সরকারি ও টেলিটক",
                        "e.g. Govt & Teletalk",
                      )}
                    />
                  </label>
                  <label>
                    {t("চাকরির ধরন", "Sector")}
                    <select
                      value={rSector}
                      onChange={(e) =>
                        setRSector(
                          e.target.value as "all" | "govt" | "private",
                        )
                      }
                    >
                      <option value="all">{t("সব", "All")}</option>
                      <option value="govt">{t("সরকারি", "Government")}</option>
                      <option value="private">
                        {t("বেসরকারি", "Non-government")}
                      </option>
                    </select>
                  </label>
                </div>
                <label>
                  {t("সার্চ কুয়েরি", "Search query")}
                  <textarea
                    required
                    rows={2}
                    maxLength={400}
                    value={rQuery}
                    onChange={(e) => setRQuery(e.target.value)}
                    placeholder='site:teletalk.com.bd OR site:.gov.bd "নিয়োগ বিজ্ঞপ্তি"'
                  />
                </label>
                <label>
                  {t("ব্যবধান (ঘণ্টা)", "Cadence (hours)")}
                  <select
                    value={rCadence}
                    onChange={(e) => setRCadence(Number(e.target.value))}
                  >
                    <option value={6}>{t("প্রতি ৬ ঘণ্টা", "Every 6h")}</option>
                    <option value={12}>
                      {t("প্রতি ১২ ঘণ্টা", "Every 12h")}
                    </option>
                    <option value={24}>
                      {t("প্রতি ২৪ ঘণ্টা", "Every 24h")}
                    </option>
                    <option value={48}>
                      {t("প্রতি ৪৮ ঘণ্টা", "Every 48h")}
                    </option>
                    <option value={72}>
                      {t("প্রতি ৭২ ঘণ্টা", "Every 72h")}
                    </option>
                  </select>
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={rSocial}
                    onChange={(e) => setRSocial(e.target.checked)}
                  />
                  {t(
                    "পাবলিক সোশ্যাল পোস্ট অন্তর্ভুক্ত করুন",
                    "Include public social posts",
                  )}
                </label>
                <label className="check">
                  <input
                    type="checkbox"
                    checked={rEnabled}
                    onChange={(e) => setREnabled(e.target.checked)}
                  />
                  {t("যুক্ত করার পরপরই চালু রাখুন", "Enable immediately")}
                </label>
                <button className="primary" type="submit">
                  <Sparkles />
                  {t("রাডার টপিক সেভ করুন", "Save Radar Topic")}
                </button>
              </form>
            )}
            {radarErr && <p role="alert">{radarErr}</p>}
            {radarMsg && <small className="green">{radarMsg}</small>}
            {topics.length === 0 ? (
              <div className="empty">
                <Radar />
                <h3>
                  {t(
                    "এখনও কোনো রাডার টপিক নেই",
                    "No Radar topics configured yet",
                  )}
                </h3>
              </div>
            ) : (
              topics.map((topic) => (
                <div className="watchcard" key={topic.id}>
                  <div className="line flush">
                    <strong>{topic.name}</strong>
                    <div className="meta">
                      <span
                        className={
                          "tag " + (topic.enabled ? "scout" : "paused")
                        }
                      >
                        {topic.enabled
                          ? t("চালু", "Active")
                          : t("বিরতিতে", "Paused")}
                      </span>
                      <span className="tag personal">
                        {topic.sector === "govt"
                          ? t("সরকারি", "Govt")
                          : topic.sector === "private"
                            ? t("বেসরকারি", "Non-govt")
                            : t("সব", "All")}
                      </span>
                      {topic.include_social && (
                        <span className="tag capture">
                          {t("সোশ্যালসহ", "Social")}
                        </span>
                      )}
                    </div>
                  </div>
                  <small>{topic.query}</small>
                  <div className="meta">
                    <span>
                      {t(
                        `প্রতি ${toBnDigits(topic.cadence_hours)} ঘণ্টা`,
                        `Every ${topic.cadence_hours}h`,
                      )}
                    </span>
                    <span>
                      {topic.last_run
                        ? t("শেষ রান", "Last run") +
                          " · " +
                          datetime(topic.last_run)
                        : t("এখনও চলেনি", "Not run yet")}
                    </span>
                    {topic.last_status && (
                      <span>
                        {watchStatusLabel(topic.last_status, t)} ·{" "}
                        {topic.last_found} {t("টি নতুন", "last")} ·{" "}
                        {topic.total_found} {t("টি মোট", "total")}
                      </span>
                    )}
                  </div>
                  <div className="watchactions">
                    <button
                      type="button"
                      className="soft"
                      disabled={radarRunningId !== null}
                      onClick={() => void runRadarTopic(topic)}
                    >
                      <Play />
                      {radarRunningId === topic.id
                        ? t("চলছে…", "Running…")
                        : t("এখনই চালান", "Run now")}
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        void save(
                          `admin/radar/${topic.id}`,
                          "PUT",
                          { enabled: !topic.enabled },
                          topic.enabled
                            ? t("রাডার টপিক বিরতিতে রাখা হয়েছে", "Topic paused")
                            : t("রাডার টপিক চালু হয়েছে", "Topic resumed"),
                        ).then(() => loadRadar())
                      }
                    >
                      {topic.enabled ? <Pause /> : <Play />}
                      {topic.enabled
                        ? t("বিরতি", "Pause")
                        : t("চালু", "Resume")}
                    </button>
                    <button
                      type="button"
                      className="icon"
                      aria-label={t("রাডার টপিক মুছুন", "Delete Radar topic")}
                      onClick={() => {
                        if (
                          confirm(
                            t(
                              `"${topic.name}" রাডার টপিকটি মুছে ফেলবেন?`,
                              `Delete Radar topic "${topic.name}"?`,
                            ),
                          )
                        ) {
                          void save(
                            `admin/radar/${topic.id}`,
                            "DELETE",
                            undefined,
                            t("রাডার টপিক মুছে ফেলা হয়েছে", "Topic deleted"),
                          ).then(() => loadRadar());
                        }
                      }}
                    >
                      <Trash2 />
                    </button>
                  </div>
                </div>
              ))
            )}
          </div>
        )}
        {tab === "submissions" && (
          <div className="panel form">
            <p>
              {t(
                "কমিউনিটি ও নিয়োগদাতাদের জমা দেওয়া পাবলিক বিজ্ঞপ্তিগুলো যাচাই করে অনুমোদন বা বাতিল করুন। অনুমোদন করলে এটি সবার তালিকায় যুক্ত হবে।",
                "Review community and employer-submitted public job posts. Approving publishes a verified listing to the shared catalog.",
              )}
            </p>
            {submissions.length === 0 ? (
              <div className="empty">
                <FileCheck2 />
                <h3>
                  {t(
                    "এখনও কোনো সাবমিশন নেই",
                    "No pending submissions yet",
                  )}
                </h3>
              </div>
            ) : (
              submissions.map((sub) => {
                const isEmployer = sub.kind === "employer";
                const baseRoute = isEmployer
                  ? `admin/employer-submissions/${sub.id}`
                  : `admin/submissions/${sub.id}`;
                return (
                  <div className="subcard" key={(sub.kind || "community") + "-" + sub.id}>
                    <div className="line flush">
                      <strong>{sub.title}</strong>
                      <div className="meta">
                        <span
                          className={
                            "tag " + (isEmployer ? "official" : "capture")
                          }
                        >
                          {isEmployer
                            ? t("নিয়োগদাতা", "Employer")
                            : t("কমিউনিটি", "Community")}
                        </span>
                        <span
                          className={
                            "tag " +
                            (sub.status === "approved"
                              ? "verified"
                              : sub.status === "rejected"
                                ? "rejected"
                                : "personal")
                          }
                        >
                          {sub.status === "approved"
                            ? t("অনুমোদিত", "Approved")
                            : sub.status === "rejected"
                              ? t("বাতিল", "Rejected")
                              : t("অপেক্ষমাণ", "Pending")}
                        </span>
                      </div>
                    </div>
                    <small>
                      {sub.org} ·{" "}
                      {sub.sector === "govt"
                        ? t("সরকারি", "Government")
                        : t("বেসরকারি", "Non-government")}{" "}
                      · {t("শেষ সময়", "Deadline")} {dateLabel(sub.deadline)}
                    </small>
                    <small>
                      {t("জমা দিয়েছেন", "Submitted by")}{" "}
                      {sub.submitter || sub.user_email} ·{" "}
                      {datetime(sub.created)}
                    </small>
                    {!!sub.scam_flags?.length && (
                      <div className="meta">
                        {sub.scam_flags.map((flag, idx) => (
                          <span className="tag rejected" key={idx}>
                            <AlertTriangle />
                            {scamFlagLabel(flag, t)}
                          </span>
                        ))}
                      </div>
                    )}
                    {sub.info && <p>{sub.info}</p>}
                    {isHttpUrl(sub.url) && (
                      <a href={sub.url} target="_blank" rel="noreferrer">
                        {t("উৎসের লিংক দেখুন", "View source link")}{" "}
                        <ExternalLink />
                      </a>
                    )}
                    {sub.raw_excerpt && (
                      <div className="excerptbox">
                        <strong>{t("মূল লেখার অংশ", "Raw excerpt")}</strong>
                        <blockquote>{sub.raw_excerpt}</blockquote>
                      </div>
                    )}
                    {sub.status === "pending" && (
                      <div className="watchactions">
                        <button
                          type="button"
                          className="primary"
                          onClick={() =>
                            void save(
                              `${baseRoute}/approve`,
                              "POST",
                              undefined,
                              t(
                                "সাবমিশন অনুমোদন করে পাবলিক করা হয়েছে",
                                "Submission approved and published",
                              ),
                            )
                          }
                        >
                          <Check />
                          {t("অনুমোদন করুন", "Approve")}
                        </button>
                        <button
                          type="button"
                          className="danger"
                          onClick={() =>
                            void save(
                              `${baseRoute}/reject`,
                              "POST",
                              undefined,
                              t("সাবমিশন বাতিল করা হয়েছে", "Submission rejected"),
                            )
                          }
                        >
                          <X />
                          {t("বাতিল করুন", "Reject")}
                        </button>
                      </div>
                    )}
                  </div>
                );
              })
            )}
          </div>
        )}
        {tab === "activity" && (
          <div className="panel form">
            <div className="form">
              <div className="line flush">
                <h3>
                  {t(
                    "রিয়েল-টাইম পুশ ও ভেক্টর RAG",
                    "Real-Time Push & Vector RAG",
                  )}
                </h3>
                {state.config.vector_rag && (
                  <button
                    type="button"
                    className="soft compact"
                    disabled={backfilling}
                    onClick={() => void runBackfill()}
                  >
                    <RefreshCw />
                    {backfilling
                      ? t("ব্যাকফিল চলছে…", "Backfilling…")
                      : t("ভেক্টর ব্যাকফিল", "Backfill vectors")}
                  </button>
                )}
              </div>
              <div className="statgrid">
                <div className="statcard">
                  <small>
                    {t("রিভার্স ভেক্টর RAG", "Reverse Vector RAG")}
                  </small>
                  <strong className={state.config.vector_rag ? "green" : ""}>
                    {state.config.vector_rag
                      ? t(
                          `${toBnDigits(state.ai.vector_jobs ?? 0)}টি চাকরি`,
                          `${state.ai.vector_jobs ?? 0} jobs`,
                        ) +
                        (state.ai.vector_backend
                          ? " · " + state.ai.vector_backend
                          : "")
                      : t("বন্ধ", "Off")}
                  </strong>
                </div>
                <div className="statcard">
                  <small>{t("লাইভ SSE", "Live SSE")}</small>
                  <strong
                    className={state.config.live_sse !== false ? "green" : ""}
                  >
                    {state.config.live_sse !== false
                      ? t("চালু", "Ready")
                      : t("বন্ধ", "Off")}
                  </strong>
                </div>
                <div className="statcard">
                  <small>
                    {t("Exa মনিটর ওয়েবহুক", "Exa Monitors Webhook")}
                  </small>
                  <strong className={state.config.exa_webhook ? "green" : ""}>
                    {state.config.exa_webhook
                      ? t("চালু", "Ready")
                      : t("অপ্রস্তুত", "Off")}
                  </strong>
                </div>
                <div className="statcard">
                  <small>{t("W3C ওয়েবসাব", "W3C WebSub")}</small>
                  <strong className={state.config.websub ? "green" : ""}>
                    {state.config.websub
                      ? t("চালু", "Ready")
                      : t("অপ্রস্তুত", "Off")}
                  </strong>
                </div>
              </div>
            </div>
            <hr />
            {info?.scout_stats && (
              <>
                <h3>
                  {t("AI স্কাউট ও সার্চ কোটা", "AI Scout & search quota")}
                </h3>
                <div className="statgrid">
                  <div className="statcard">
                    <small>{t("সার্চ প্রোভাইডার", "Search provider")}</small>
                    <strong>
                      {info.scout_stats.provider || "off"}
                      {!info.scout_stats.configured &&
                      info.scout_stats.provider !== "off"
                        ? " · " + t("অপ্রস্তুত", "unconfigured")
                        : ""}
                    </strong>
                  </div>
                  <div className="statcard">
                    <small>
                      {t("আজকের সার্চ কুয়েরি", "Search queries today")}
                    </small>
                    <strong>
                      {info.scout_stats.queries_today} /{" "}
                      {info.scout_stats.daily_budget}
                    </strong>
                  </div>
                  <div className="statcard">
                    <small>{t("সক্রিয় AI ওয়াচ", "Active watches")}</small>
                    <strong>{info.scout_stats.active_watches}</strong>
                  </div>
                  <div className="statcard">
                    <small>{t("আজকের স্কাউট রান", "Scout runs today")}</small>
                    <strong>{info.scout_stats.runs_today ?? 0}</strong>
                  </div>
                </div>
                {(info.scout_stats.recent_runs ?? []).length === 0 ? (
                  <small>
                    {t(
                      "এখনও কোনো স্কাউট রান রেকর্ড হয়নি।",
                      "No scout runs recorded yet.",
                    )}
                  </small>
                ) : (
                  <div>
                    {(info.scout_stats.recent_runs ?? []).map((r) => (
                      <div className="adminrow" key={r.id}>
                        <div>
                          <div className="meta">
                            <strong>
                              {t("ব্যবহারকারী #", "User #")}
                              {r.user_id}
                            </strong>
                            <span
                              className={
                                "tag " +
                                (r.error || r.status !== "ok"
                                  ? "rejected"
                                  : "scout")
                              }
                            >
                              {watchStatusLabel(r.status, t)}
                            </span>
                          </div>
                          <small>
                            {datetime(r.started)} · {r.queries_used}{" "}
                            {t("কুয়েরি", "queries")} · {r.pages_read}{" "}
                            {t("পৃষ্ঠা", "pages")} · {r.jobs_found}{" "}
                            {t("টি পদ", "jobs found")}
                          </small>
                          {r.error && (
                            <small className="caution">{r.error}</small>
                          )}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
                <hr />
              </>
            )}
            <div>
              <h3>{t("চ্যানেল ডেলিভারি", "Channel delivery")}</h3>
              {info?.delivery.length === 0 && (
                <p>
                  {t(
                    "এখনও কোনো বাহ্যিক ডেলিভারি চেষ্টা হয়নি।",
                    "No external attempts yet.",
                  )}
                </p>
              )}
              {info?.delivery.map((x) => (
                <p key={x.channel + x.status}>
                  {x.channel} · {x.status} · {x.count}
                </p>
              ))}
            </div>
            <hr />
            <div>
              <h3>{t("সাম্প্রতিক কার্যক্রম", "Recent actions")}</h3>
              {info?.audit.map((a, i) => (
                <div key={i} className="adminrow">
                  <small>
                    {datetime(a.created)} · {a.actor}
                  </small>
                  {a.action}
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
