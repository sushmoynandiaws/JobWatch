import { useEffect, useRef } from "react";

type Page = { view: string; ready: Promise<boolean>; sent: Set<string> };
let active: Page | undefined;
const storageKey = "jw-audience";
const windowMs = 30 * 86400 * 1000;
export const pendingView = () => active?.ready;

async function record(body: Record<string, string>) {
  try {
    const response = await fetch("/api/sponsorship/traffic", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-JobWatch": "1" },
      body: JSON.stringify(body),
      keepalive: true,
    });
    return response.ok;
  } catch {
    return false;
  }
}

// Count actual route visits. Polling, filters, dialogs and switching browser tabs
// must not manufacture additional views.
export function usePageView(route: string | null) {
  useEffect(() => {
    if (
      !route ||
      !crypto.randomUUID ||
      navigator.webdriver ||
      navigator.doNotTrack === "1" ||
      (navigator as Navigator & { globalPrivacyControl?: boolean })
        .globalPrivacyControl
    )
      return;
    function start() {
      if (active || document.visibilityState !== "visible") return;
      try {
        const [lastId, lastTime] = (
          localStorage.getItem(storageKey) || ""
        ).split(":");
        const visitor =
          lastId && Date.now() - Number(lastTime) < windowMs
            ? lastId
            : crypto.randomUUID();
        localStorage.setItem(storageKey, visitor + ":" + Date.now());
        const view = crypto.randomUUID();
        active = {
          view,
          ready: record({ kind: "view", visitor, view }),
          sent: new Set(),
        };
      } catch {
        // With storage blocked, skip measurement instead of overcounting visitors.
      }
    }
    start();
    document.addEventListener("visibilitychange", start);
    return () => {
      active = undefined;
      document.removeEventListener("visibilitychange", start);
    };
  }, [route]);
}

export async function adEvent(
  campaign: string | undefined,
  kind: "impression" | "click",
) {
  const page = active;
  if (!campaign || !page) return;
  const key = campaign + kind;
  if (page.sent.has(key)) return;
  page.sent.add(key);
  if (
    !(await page.ready) ||
    !(await record({ view: page.view, campaign, kind }))
  )
    page.sent.delete(key);
}

export function useImpression(campaign?: string) {
  const ref = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el || !campaign || !window.IntersectionObserver) return;
    let timer: number | undefined;
    let inView = false;
    const update = () => {
      window.clearTimeout(timer);
      if (inView && document.visibilityState === "visible") {
        timer = window.setTimeout(() => {
          if (document.visibilityState === "visible" && inView)
            void adEvent(campaign, "impression");
        }, 1000);
      }
    };
    const observer = new IntersectionObserver(
      (entries) => {
        const latest = entries[entries.length - 1];
        inView = latest.isIntersecting && latest.intersectionRatio >= 0.5;
        update();
      },
      { threshold: 0.5 },
    );
    observer.observe(el);
    document.addEventListener("visibilitychange", update);
    return () => {
      observer.disconnect();
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [campaign]);
  return ref;
}
