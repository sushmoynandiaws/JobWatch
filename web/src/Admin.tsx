import { useEffect, useState, type FormEvent } from "react";
import {
  Check,
  ExternalLink,
  Eye,
  FileCheck2,
  History,
  Layers3,
  Pause,
  Play,
  Plus,
  Radio,
  RefreshCw,
  Trash2,
  Users,
  X,
} from "lucide-react";
import {
  api,
  dateLabel,
  datetime,
  isHttpUrl,
  watchStatusLabel,
  type Controls,
  type Plan,
  type SourceItem,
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

type AdminTab = "users" | "plans" | "sources" | "submissions" | "activity";

function normalizePlan(plan: Plan): Plan {
  return {
    id: plan.id,
    email: Boolean(plan.email),
    telegram: Boolean(plan.telegram),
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
}: {
  save: Save;
  t: Translate;
  onAdded: () => void;
}) {
  const [name, setName] = useState("");
  const [kind, setKind] = useState<
    "rss" | "sitemap" | "ai_page" | "search_query"
  >("rss");
  const [url, setUrl] = useState("");
  const [sector, setSector] = useState<"govt" | "private">("private");
  const [intervalMin, setIntervalMin] = useState(60);
  const [urlRegex, setUrlRegex] = useState("");
  const [enabled, setEnabled] = useState(true);
  const [testing, setTesting] = useState(false);
  const [testErr, setTestErr] = useState("");
  const [preview, setPreview] = useState<SourceTestResult | null>(null);

  const buildConfig = () => {
    const cfg: Record<string, unknown> = {};
    if (kind === "sitemap" && urlRegex.trim()) {
      cfg.pattern = urlRegex.trim();
      cfg.url_pattern = urlRegex.trim();
    }
    if (kind === "search_query" && url.trim()) {
      cfg.query = url.trim();
    }
    return cfg;
  };

  async function runPreview() {
    if (!url.trim()) {
      setTestErr(
        kind === "search_query"
          ? t("সার্চ কুয়েরি লিখুন।", "Enter a search query first.")
          : t("উৎসের HTTPS লিংক লিখুন।", "Enter a source URL first."),
      );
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
          url: kind === "search_query" ? "" : url.trim(),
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
    setTestErr("");
    const ok = await save(
      "admin/sources",
      "POST",
      {
        name: cleanName,
        url: kind === "search_query" ? "" : url.trim(),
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
      setPreview(null);
      setTestErr("");
      onAdded();
    }
  }

  return (
    <form className="subpanel form" onSubmit={(e) => void submit(e)}>
      <h3>{t("নতুন ডাইনামিক উৎস যুক্ত করুন", "Add dynamic source")}</h3>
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
              setKind(
                e.target.value as
                  | "rss"
                  | "sitemap"
                  | "ai_page"
                  | "search_query",
              );
              setPreview(null);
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
          </select>
        </label>
      </div>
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
    default:
      return t("বিল্ট-ইন", "Built-in");
  }
}

export function Admin({
  state,
  update,
  t,
}: {
  state: State;
  update: Save;
  t: Translate;
}) {
  const [tab, set] = useState<AdminTab>("users"),
    [info, load] = useState<Controls>(),
    [q, search] = useState(""),
    [err, error] = useState(""),
    [showAddSource, setShowAddSource] = useState(false);

  const reload = () =>
    api<Controls>("admin")
      .then((data) => {
        load(data);
        error("");
      })
      .catch((e) => error((e as Error).message));

  useEffect(() => {
    void reload();
  }, []);

  const save: Save = async (...args) => {
    const ok = await update(...args);
    if (ok) await reload();
    return ok;
  };

  const submissions = info?.submissions || [];
  const pendingCount = submissions.filter((x) => x.status === "pending").length;
  const customSources = state.sources.filter((s) => s.custom);
  const builtinSources = state.sources.filter((s) => !s.custom);

  const navItems: {
    id: AdminTab;
    label: string;
    Icon: typeof Users;
    badge?: number;
  }[] = [
    { id: "users", label: t("ব্যবহারকারী", "Users"), Icon: Users },
    { id: "plans", label: t("প্ল্যান", "Plans"), Icon: Layers3 },
    { id: "sources", label: t("উৎস", "Sources"), Icon: Radio },
    {
      id: "submissions",
      label: t("সাবমিশন", "Submissions"),
      Icon: FileCheck2,
      badge: pendingCount,
    },
    { id: "activity", label: t("কার্যক্রম", "Activity"), Icon: History },
  ];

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
          <small>
            {s.count} {t("টি পদ", "rows")}
            {s.interval_min
              ? " · " + s.interval_min + t(" মি.", "m")
              : ""}{" "}
            · {s.error || "OK"} · {s.checked ? datetime(s.checked) : "—"}
          </small>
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
                onClick={() => setShowAddSource(!showAddSource)}
              >
                <Plus />
                {showAddSource
                  ? t("ফর্ম বন্ধ করুন", "Hide form")
                  : t("নতুন ডাইনামিক উৎস যুক্ত করুন", "Add dynamic source")}
              </button>
            </div>
            {showAddSource && (
              <AddSourceForm
                save={save}
                t={t}
                onAdded={() => setShowAddSource(false)}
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
        {tab === "submissions" && (
          <div className="panel form">
            <p>
              {t(
                "ব্যবহারকারীরা পাবলিক বিজ্ঞপ্তি হিসেবে জমা দেওয়া পোস্টগুলো যাচাই করে অনুমোদন বা বাতিল করুন। অনুমোদন করলে এটি সবার তালিকায় যুক্ত হবে।",
                "Review user-submitted public job posts. Approving publishes a verified copy to the shared catalog.",
              )}
            </p>
            {submissions.length === 0 ? (
              <div className="empty">
                <FileCheck2 />
                <h3>
                  {t(
                    "এখনও কোনো কমিউনিটি সাবমিশন নেই",
                    "No community submissions yet",
                  )}
                </h3>
              </div>
            ) : (
              submissions.map((sub) => (
                <div className="subcard" key={sub.id}>
                  <div className="line flush">
                    <strong>{sub.title}</strong>
                    <span
                      className={
                        "tag " +
                        (sub.status === "approved"
                          ? "verified"
                          : sub.status === "rejected"
                            ? "rejected"
                            : "capture")
                      }
                    >
                      {sub.status === "approved"
                        ? t("অনুমোদিত", "Approved")
                        : sub.status === "rejected"
                          ? t("বাতিল", "Rejected")
                          : t("অপেক্ষমাণ", "Pending")}
                    </span>
                  </div>
                  <small>
                    {sub.org} ·{" "}
                    {sub.sector === "govt"
                      ? t("সরকারি", "Government")
                      : t("বেসরকারি", "Non-government")}{" "}
                    · {t("শেষ সময়", "Deadline")} {dateLabel(sub.deadline)}
                  </small>
                  <small>
                    {t("জমা দিয়েছেন", "Submitted by")} {sub.user_email} ·{" "}
                    {datetime(sub.created)}
                  </small>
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
                            `admin/submissions/${sub.id}/approve`,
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
                            `admin/submissions/${sub.id}/reject`,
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
              ))
            )}
          </div>
        )}
        {tab === "activity" && (
          <div className="panel form">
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
