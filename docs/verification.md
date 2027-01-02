# JobWatch BD verification

Checked on 31 December 2026, Dhaka time. The production frontend was built with Vite. The local application returned HTTP 200 for its HTML, script and stylesheet. Logged-out admin access returned HTTP 401.

## All-subject update

The expanded scan returned 487 open listings across 57 feeds from ten sites. The 21 additional feeds included nursing, office support, skilled trades, production and retail. Chrome checked that **All subjects** with no other filters returned all 487 records. Switching back to All subjects cleared selected and typed subject filters. The mobile dialog fit a 390-pixel viewport.

The test also combined Agriculture with the custom Bangla subject আন্তর্জাতিক সম্পর্ক. The ActionAid Youth-hub role matched the English phrase International Relations on page 2. Separate tests checked unlisted fields and rules for matching professions without inferring degree eligibility. The 21 automated tests passed.

[বাংলা প্রোফাইল](evidence/all-subjects-bn.png) · [English preferences](evidence/subjects.png)

## Earlier catalogue snapshot

The Chrome test used a local snapshot of 398 distinct active records, classified as 76 government and 322 non-government. All 36 feeds across ten sites returned readable listings. The database retains earlier imports until their deadlines. Totals differ because of overlap, aggregation, expiration and refresh timing. The two categories follow source labels and may misclassify individual employers.

| Public source | Rows read during the test scan |
|---|---:|
| [BDJobs Live](https://www.bdjobslive.com/bdjobs-circular/new-job-circular-in-bangladesh) across 27 overlapping feeds | 405 |
| [BD Govt Job](https://bdgovtjob.net/category/government-jobs-circular/) | 34 |
| [The Business Standard](https://www.tbsnews.net/jobs) | 12 |
| [BITAC Teletalk](https://bitac.teletalk.com.bd/bitac2026/) | 1 |
| [University of Dhaka](https://jobs.du.ac.bd/) | 12 |
| [icddr,b](https://career.icddrb.org/) | 3 |
| [Eastern University](https://easternuni.edu.bd/career) | 1 |
| [Presidency University](https://pu.edu.bd/careers) | 8 |
| [ActionAid Bangladesh](https://jobs.actionaidbd.org/vacancy) | 12 |
| [UNICEF Bangladesh](https://jobs.unicef.org/sitemap.xml) | 4 |

## Circular processing

The local E5 model indexed 398 titles. The [coverage panel](evidence/coverage.png) shows the attachment check for all 398 records. Counts refer to listings, including positions sharing the same document. These checks measure processing coverage. They cannot establish a market-wide recall rate.

| Outcome | Listings |
|---|---:|
| Position-specific excerpt from PDF text | 17 |
| Position-specific excerpt from local OCR | 15 |
| Attachment read but requirements uncertain | 60 |
| Public HTML excerpt | 305 |
| No supported attachment or readable requirements section | 1 |

Of 92 records with attachments, 75 used OCR only, 14 used PDF text only and 3 used both. Of the 60 uncertain records, 35 came from BDJobs Live, 24 from BD Govt Job and one from DU. Scanned multi-position tables, ads without degree details and ambiguous headings limit automatic extraction. These records remain visible. A listing can still match from title and metadata alone.

- [BITAC evidence](evidence/evidence.png) shows the scanned page 1, serial 02, grade 9, OCR confidence 82 and an original-document link. The title, qualifications summary and grade also have a manually reviewed mapping. The OCR contains transcription errors.
- [IBA match](evidence/iba.png) shows the Bangla keyword অর্থনীতি, Economics and a 3.60 profile matching a grade 9 position in Dhaka. The subject and 3.50 threshold came from the [original circular](https://jobs.du.ac.bd/storage/circular/9lpzuiJaLRmDJBjd8wX2djrky5inYABaks6znxfp.pdf). A 3.00 profile was flagged for review because the circular describes alternatives. The pay range differs between the listing and circular. Salary was excluded from matching.
- The [ActionAid profile match](evidence/actionaid.png) used the keyword International Relations, found only in the [published PDF on page 2](https://jobs.actionaidbd.org/uploads/circular/c4dface22b2dac154eb426e85ae6ab8460b04cd4.pdf#page=2). The live local gateway returned the degree requirement. The server verified it against the source. Two matching passes produced one notice for the test user.
- The Windows CPU gateway accepted authenticated requests and returned HTTP 401 for an unauthenticated model request. Thirteen local model quotes matched the source text. Nineteen other local results were discarded or abstained. Regional language OCR can still make mistakes. The underlying verified excerpt is available even if the model fails.
- The previous two limited calls to hosted AgentRouter returned HTTP 400 with content-blocked. The deployment uses local inference without further submissions to that provider. Simulations covered both hosted API formats, rejection of unrelated quotes, HTTP 400, timeouts, scan budgets and document caching. The hosted provider restriction remains unresolved.

## Browser and notification evidence

An isolated Chrome session used a copy of the public catalogue. The test registered a new account and picked CSE / IT with a government grade of 9. It located and saved the [BITAC Assistant Programmer post](https://bitac.teletalk.com.bd/bitac2026/docs/20261213.pdf#page=1), enabled browser notifications, scheduled a custom reminder and refreshed the page before it fired. No test account was left in the main database.

| Check | Observed result |
|---|---|
| Chrome notification permission | Granted in the isolated test browser |
| Browser delivery | Chrome service worker returned “Test notification” and “Reminder · Assistant Programmer” from getNotifications() |
| Reminder persistence | Still scheduled after reload, exactly one reminder notice when due |
| Inbox | Actual job title, employer and deadline appeared |
| SMTP | Local loopback server received the verification code, one match email and one reminder containing the source URL |
| Telegram | Simulated Bot API checked private chat linking, one match, one reminder, retry and cancellation after disconnect |
| Account boundary | A second account could not see a bookmark or delete a reminder belonging to the first |
| Plan access | Admin changed caps, granted Pro, preserved its expiry, tested fallback and suspension |
| Mobile and desktop | No horizontal document overflow at 320, 390, 768, 820, 960 or 1360 pixels |
| Automated run | The Chrome acceptance run passed without JavaScript errors. Additional subject tests are described above |

Actual delivery to a public mail provider or Telegram account remains unverified. The browser test checks Chrome's registered alerts and does not establish that a person saw an operating-system banner. The SMTP test is local and the bot API is mocked.

## Screens from the test

[Desktop](evidence/jobs-1360.png) · [Mobile](evidence/jobs-390.png) · [Matches](evidence/matches.png) · [Schedule](evidence/schedule.png) · [Pending reminder](evidence/reminders.png) · [Delivered reminder](evidence/inbox.png) · [Admin plans](evidence/admin.png)

![Reminder in the test account inbox](evidence/inbox.png)


## Bangladesh crawler verification, 2 January 2027

[Run summary and per-feed counts](evidence/p0-live.json) · [Opt-in live test](../tests/live_crawl.py) · [Scheduler](../app/crawl.py)

The live test ran from 11:28:52 to 11:31:01 in Dhaka. A disposable PostgreSQL 17 instance had both pgvector HNSW indexes. The test read the production adapters' public URLs and used only local test profiles. It did not send external notifications or touch the hosted application database.

| Observation | Result |
| --- | --- |
| Built-in feeds attempted | 61, zero reported fetch errors |
| Canonical listings stored | 1,742 across 133 classified government and 1,609 classified private or NGO |
| Listings with alternate sources | 137 |
| Rule-based subject tags | All 20 groups represented, 194 retained without a tag |
| In-app matches for four independent test profiles | Health 99, Finance / Accounting 154, Education 119, Textile / RMG 284 |
| Injected timeout before reading the Dhaka University feed | 60-second retry scheduled, clock advanced, 14 distinct listings recovered |
| Repeated live university scan | 0 extra listings and 0 extra alerts |
| Local E5 vectors indexed | 1,742. Queries for accountant, medical technologist and textile merchandiser returned corresponding roles. |

A separate two-worker replay used the real [Economics](https://jobs.du.ac.bd/job_details/394) and [Sculpture](https://jobs.du.ac.bd/job_details/397) posts. The replay exposed the first post, then added the second and advanced the scheduler clock by one day. Only one worker inserted the newly visible post. The Education inbox grew from one match to two and stayed at two on a repeat run. The release schedule was simulated.

Feed counts include overlapping category pages. These observations cover one pass of the built-in Bangladesh feeds. The Bdjobs archive checkpoint was page 6 of 92, and the government archive checkpoint was page 3 of 99. Later runs resume there. Counts do not measure recall across the internet, OCR accuracy on every listing, or external delivery rates.
