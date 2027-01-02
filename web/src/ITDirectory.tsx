import { useEffect, useState } from "react";
import { ExternalLink, Pause, Play, RefreshCw } from "lucide-react";
import { api, datetime, isHttpUrl, type SourceItem, type Translate } from "./api";

type Directory = {
  total: number;
  limit: number;
  companies: {
    id: string;
    name: string;
    website: string;
    checked: number;
    status: string;
    boards: (Partial<SourceItem> & { url: string })[];
  }[];
};

function discoveryLabel(status: string, t: Translate) {
  switch (status) {
    case "linked": return t("ক্যারিয়ার লিংক পাওয়া গেছে", "Career link found");
    case "pending": return t("যাচাই বাকি", "Queued for discovery");
    case "no_website": return t("ওয়েবসাইট পাওয়া যায়নি", "No website listed");
    case "no_link_found": return t("ক্যারিয়ার লিংক খুঁজে পাওয়া যায়নি", "No career link found");
    case "robots_denied": return t("সাইটটি স্ক্যানের অনুমতি দেয়নি", "Crawling restricted");
    case "redirect_review": return t("অন্য ডোমেইনে পাঠাচ্ছে", "Redirect needs review");
    default: return t("পুনরায় যাচাই হবে", "Retry scheduled") + " · " + status;
  }
}

export function ITDirectory({ t }: { t: Translate }) {
  const [term, search] = useState("");
  const [view, filter] = useState("all");
  const [page, move] = useState(1);
  const [data, show] = useState<Directory>();
  const [revision, reload] = useState(0);
  const [error, report] = useState("");
  const [saving, busy] = useState(false);
  const [editing, edit] = useState("");
  const [link, changeLink] = useState("");

  useEffect(() => {
    let stale = false;
    const params = new URLSearchParams({ q: term, view, page: String(page) });
    const timer = setTimeout(() => {
      report("");
      api<Directory>("admin/it-companies?" + params)
        .then(result => { if (!stale) show(result); })
        .catch(e => { if (!stale) report(e.message); });
    }, term ? 300 : 0);
    return () => { stale = true; clearTimeout(timer); };
  }, [term, view, page, revision]);

  async function toggle(name: string, enabled: boolean) {
    busy(true);
    try {
      await api("admin/sources/" + encodeURIComponent(name), "PUT", { enabled });
      reload(n => n + 1);
    } catch (e) {
      report((e as Error).message);
    } finally {
      busy(false);
    }
  }

  async function addLink(id: string) {
    busy(true);
    try {
      await api("admin/it-companies/" + encodeURIComponent(id) + "/links", "POST", { url: link.trim() });
      edit("");
      changeLink("");
      move(1);
      reload(n => n + 1);
    } catch (e) {
      report((e as Error).message);
    } finally {
      busy(false);
    }
  }

  return (
    <section className="itdir form">
      <div className="line flush">
        <h3>{t("বাংলাদেশের আইটি কোম্পানি", "Bangladesh IT companies")}</h3>
        <button type="button" className="icon" aria-label={t("আবার দেখুন", "Refresh directory")} onClick={() => reload(n => n + 1)}>
          <RefreshCw />
        </button>
      </div>
      <div className="itdirfilters">
        <input type="search" value={term} placeholder={t("নাম বা ওয়েবসাইট খুঁজুন", "Search name or website")}
          aria-label={t("কোম্পানি খুঁজুন", "Find a company")}
          onChange={e => { search(e.target.value); move(1); }} />
        <select value={view} aria-label={t("লিংকের অবস্থা", "Discovery status")}
          onChange={e => { filter(e.target.value); move(1); }}>
          <option value="all">{t("সব কোম্পানি", "All companies")}</option>
          <option value="linked">{t("ক্যারিয়ার লিংক আছে", "Has career link")}</option>
          <option value="missing">{t("লিংক পাওয়া বাকি", "No link yet")}</option>
          <option value="pending">{t("যাচাই বাকি", "Pending discovery")}</option>
          <option value="retry">{t("পুনরায় যাচাই", "Needs retry")}</option>
        </select>
      </div>
      {error && <small role="alert">{error}</small>}
      {!data && !error && <small>{t("তালিকা আসছে…", "Loading directory…")}</small>}
      {data && (
        <>
          <small aria-live="polite">{data.total}{t("টি কোম্পানি", " companies")}</small>
          {data.companies.map(c => (
            <article key={c.id}>
              <div className="meta">
                {isHttpUrl(c.website) ? <a href={c.website} target="_blank" rel="noreferrer">{c.name} <ExternalLink /></a> : <strong>{c.name}</strong>}
                {!c.id.startsWith("dir-") && <span className="tag personal">BASIS {c.id}</span>}
                <button type="button" className="plain itdiradd" aria-expanded={editing === c.id}
                  onClick={() => { edit(editing === c.id ? "" : c.id); changeLink(""); report(""); }}>
                  {editing === c.id ? t("বাতিল", "Cancel") : t("+ লিংক যোগ করুন", "+ Add link")}
                </button>
              </div>
              {editing === c.id && (
                <form className="itdirfilters" onSubmit={e => { e.preventDefault(); void addLink(c.id); }}>
                  <input type="url" required pattern="https://.+" value={link} maxLength={1000}
                    aria-label={t("ক্যারিয়ার পেজের ঠিকানা", "Career page URL")}
                    placeholder="https://company.com/careers" onChange={e => changeLink(e.target.value)} />
                  <button type="submit" className="primary" disabled={saving}>{t("সংরক্ষণ", "Save")}</button>
                </form>
              )}
              {(!c.boards.length || c.status !== "linked") &&
                <small>{discoveryLabel(c.status, t)}{c.checked ? " · " + datetime(c.checked) : ""}</small>}
              {c.boards.map(b => (
                <div key={b.url} className="adminrow">
                  <div>
                    {isHttpUrl(b.url) && <a href={b.url} target="_blank" rel="noreferrer">{b.url.replace(/^https?:\/\//, "")}</a>}
                    <small>
                      {b.enabled === false ? t("বিরতিতে", "Paused") :
                        b.error || (["needs_review", "pagination_retry", "detail_retry"].includes(String(b.config?.scan_status)) ? t("পেজ যাচাই দরকার", "Review page") :
                          b.success ? b.count + t("টি পদ পড়া গেছে", " parsed roles") : t("স্ক্যান বাকি", "Awaiting scan"))}
                      {b.checked ? " · " + datetime(b.checked) : ""}
                    </small>
                  </div>
                  {b.name && <div className="watchactions">
                    <button type="button" disabled={saving} onClick={() => void toggle(b.name!, !b.enabled)}>
                      {b.enabled ? <Pause /> : <Play />}
                      {b.enabled ? t("বিরতি", "Pause") : t("চালু", "Enable")}
                    </button>
                  </div>}
                </div>
              ))}
            </article>
          ))}
          {data.total > data.limit && <div className="line flush">
            <button type="button" disabled={page <= 1} onClick={() => move(page - 1)}>{t("আগে", "Previous")}</button>
            <span>{page} / {Math.ceil(data.total / data.limit)}</span>
            <button type="button" disabled={page * data.limit >= data.total} onClick={() => move(page + 1)}>{t("পরে", "Next")}</button>
          </div>}
        </>
      )}
    </section>
  );
}
