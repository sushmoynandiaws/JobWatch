"""Exercise the complete directory -> careers -> matching path in an isolated fixture."""

import json
import os
import sys
import tempfile
from pathlib import Path

import httpx
import pytest
from sqlalchemy import select


@pytest.fixture()
def directory(monkeypatch):
    if "app.db" not in sys.modules:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(tmp) / "it.db")
            os.environ["WORKERS"] = "0"
            from app import it_directory as directory

            yield from _database(directory, monkeypatch)
    else:
        from app import it_directory as directory

        yield from _database(directory, monkeypatch)


def _database(directory, monkeypatch):
    from app import db

    assert db.engine.dialect.name == "sqlite"
    db.Base.metadata.drop_all(db.engine)
    db.init()
    monkeypatch.setattr(
        directory.net_guard, "resolve_host_ips", lambda _: ["93.184.216.34"]
    )
    monkeypatch.setattr(directory.net_guard, "_pace_host", lambda *_: None)
    yield directory


def test_directory_fixture_and_pauses(directory, tmp_path, monkeypatch):
    d = directory
    path = tmp_path / "it.csv"
    path.write_text(
        "id,name,website,careers\n03-09-017,Test Software,https://test.example,https://test.example/careers\n",
        encoding="utf8",
    )
    assert d.bootstrap(path) == 1
    assert d.bootstrap(path) == 0
    with d.Session.begin() as tx:
        board = tx.scalar(select(d.Source))
        assert board.kind == "career"
        board.enabled = False
    assert d.crawl.run(custom=True, careers=True, force=True) == []
    with d.Session.begin() as tx:
        employer = tx.get(d.ITCompany, "03-09-017")
        assert not d.register(tx, [employer])
        assert tx.get(d.Source, board.name).enabled is False

    def fetch(client, path):
        if path.startswith("/get-member-list"):
            return dict(
                meta=dict(current_page=1, last_page=1),
                data=[
                    dict(membership_no="GE-98-08-001", company_name="New Company"),
                    dict(membership_no="bad/url", company_name="Bad path"),
                ],
            )
        assert path == "/get-company-profile/GE-98-08-001"
        return {
            "member": {
                "website": "example.org",
                "membership_no": "GE-98-08-001",
                "email": "not saved",
            }
        }

    monkeypatch.setattr(d, "_directory_get", fetch)

    def page(client, url, **kw):
        assert url == "https://example.org/"
        return url, b'<a href="/careers">Careers</a>', "text/html", None, None

    monkeypatch.setattr(d.it_careers, "fetch_page", page)
    assert d.refresh(pages=1)["new_members"] == 1
    assert d.refresh(pages=1)["registered"] == 1
    with d.Session() as tx:
        assert tx.query(d.ITCompany).count() == 2
        entry = tx.get(d.ITCompany, "GE-98-08-001")
        assert entry.boards == ["https://example.org/careers"]
        assert entry.website == "https://example.org/"
        assert tx.query(d.Source).count() == 2
        assert not tx.get(d.Source, board.name).enabled


def test_bounded_careers_and_duplicate_replay(directory, monkeypatch, tmp_path):
    d = directory
    base = "https://example.org/careers"
    path = tmp_path / "seed.csv"
    path.write_text(f"id,name,website,careers\n01-01-111,ACME,,{base}\n")
    d.bootstrap(path)
    hits = []

    def fetch(client, url, **kw):
        hits.append(url)
        n = int(url.split("=")[-1]) if "?" in url else 1
        body = f"""
        <article><h3>Software Engineer {n}</h3>Dhaka Full time
         <a href="/jobs/dev-{n}">View details</a></article>
        <article><h3>Software Engineer Oslo</h3>Kathmandu Full time
         <a href="/jobs/oslo">View details</a></article>
        <article><h3>Sales Engineer – Solar</h3>Dhaka Full time
         <a href="/jobs/sales">View details</a></article>
        <article><h3>Software Developer</h3>Closed Dhaka
         <a href="/jobs/inactive">View details</a></article>
        <article><h3>Data Scientist</h3>Dhaka Deadline: 23 Sep 2017
         <a href="/jobs/expired">Apply now</a></article>
        <a href="https://company.easy.jobs/">Join Us</a>
        """
        if n < 6:
            body += f'<a rel="next" href="?page={n + 1}">Next</a>'
        return url, body.encode(), "text/html", None, None

    monkeypatch.setattr(d.it_careers, "fetch_page", fetch)
    assert not d.crawl.run(custom=True, force=True)
    r = d.crawl.run(custom=True, careers=True)
    assert not r[0]["error"]
    assert len(d.crawl.new_ids(r)) == 4
    assert not d.crawl.run(custom=True, careers=True)
    assert hits == [base] + [base + f"?page={n}" for n in range(2, 5)]
    assert len(d.crawl.new_ids(d.crawl.run(custom=True, careers=True, force=True))) == 2
    assert not d.crawl.new_ids(d.crawl.run(custom=True, careers=True, force=True))
    assert d.register_embedded(r) == 1
    assert d.register_embedded(r) == 0
    from app import db, matching

    with d.Session() as tx:
        jobs = list(tx.scalars(select(db.Job)))
        assert len(jobs) == 6
        assert all(
            j.info.startswith("Rolling ATS opening") and j.closes is None for j in jobs
        )
        assert all("CSE / IT" in matching.job_categories(j.title) for j in jobs)


def test_robots_public_https_and_discovery(directory):
    c = directory.it_careers
    html = """
      <a href="/blog/job-opportunities">Careers</a>
      <a href="/jobs/trainee">Software Developer</a>
      <a href="https://example.org.evil.net/careers">Careers</a>
      <a href="https://127.0.0.1/careers">Join us</a>
      <a href="https://name:pass@example.org/careers">Jobs</a>
      <a href="http://www.example.org/careers">Careers</a>
      <iframe src="https://jobs.lever.co/example"></iframe>
    """
    assert c.discover(html, "https://example.org/") == [
        "https://jobs.lever.co/example",
        "https://www.example.org/careers",
    ]
    calls = []

    def handle(req):
        calls.append(req.url.path)
        return httpx.Response(200, text="User-agent: *\nDisallow: /careers\n")

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(PermissionError):
            c.fetch_page(client, "https://example.org/careers")
    assert calls == ["/robots.txt"]


def test_verified_dates_restricted_job_and_shared_url(directory):
    c = directory.it_careers

    def ld(title, **kwargs):
        return {
            "@type": "JobPosting",
            "title": title,
            "url": "/jobs",
            "jobLocation": {"address": {"addressLocality": "Dhaka"}},
            **kwargs,
        }

    postings = [
        ld("Cloud Engineer", datePosted=c.today()),
        ld("Web Developer", validThrough="2099-10-15"),
        ld("CEO", validThrough="2099-10-15"),
        ld("Data Analyst", validThrough="2010-04-04", datePosted=c.today()),
        ld("AI Engineer", datePosted="2013-04-04"),
    ]
    body = '<script type="application/ld+json">' + json.dumps(postings) + "</script>"
    rows, _ = c.parse_page(body, "https://example.com/careers", "Board", "Employer")
    assert {r["title"] for r in rows} == {"Cloud Engineer", "Web Developer"}
    assert next(r for r in rows if r["title"] == "Cloud Engineer")["info"].startswith(
        "Rolling ATS opening"
    )
    assert (
        next(r for r in rows if r["title"] == "Web Developer")["deadline"]
        == "2099-10-15"
    )
    assert len({r["id"] for r in rows}) == 2


def test_actual_detail_link_and_past_deadline(directory, monkeypatch):
    c = directory.it_careers

    def fetch(client, url, **kw):
        pages = {
            "https://acme.example/careers": '<a href="/jobs/1">Software Engineer</a><a href="/jobs/2">AI Engineer</a>',
            "https://acme.example/jobs/1": "<main>Software Engineer, Dhaka. Requirements: Python. Apply by January 31, 2098</main>",
            "https://acme.example/jobs/2": "<main>AI Engineer, Dhaka. Requirements: PyTorch. Deadline: 24 September 2021</main>",
        }
        return url, pages[url].encode(), "text/html", None, None

    monkeypatch.setattr(c, "fetch_page", fetch)
    rows, _ = c.fetch_career(None, "ACME", "https://acme.example/careers", {})
    assert [(r["title"], r["deadline"]) for r in rows] == [
        ("Software Engineer", "2098-01-31")
    ]


def test_job_cards_must_not_borrow_the_first_title(directory):
    body = """<main><div>
      <div><h3>UI/UX Designer</h3> Dhaka <a href="/opening/design">View details</a></div>
      <div><h3>PHP Developer</h3> Dhaka <a href="/opening/php">View details</a></div>
      <div><h3>IT Support</h3> Dhaka <a href="/coming-soon?feature=apply">Apply now</a></div>
    </div></main>"""
    roles, _ = directory.it_careers.parse_page(
        body, "https://example.org/jobs", "Board", "Company"
    )
    assert [role["title"] for role in roles] == ["UI/UX Designer", "PHP Developer"]


def test_directory_seed_is_public_and_valid(directory):
    import csv

    with directory.SEED.open(encoding="utf8") as handle:
        rows = list(csv.DictReader(handle))
    assert len({r["id"] for r in rows}) == len(rows)
    assert sum(bool(directory.MEMBER.fullmatch(r["id"])) for r in rows) >= 2800
    assert sum(bool(r["careers"]) for r in rows) > 200
    for r in rows:
        assert r["name"]
        for link in (r["website"] + " " + r["careers"]).split():
            assert directory.it_careers.clean_url(link) == link
    assert directory.bootstrap() > 200
    assert directory.bootstrap() == 0
