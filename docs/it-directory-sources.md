# Bangladesh IT employer directory

The seed contains public business names, membership identifiers and public URLs only. Compiled on 2 January 2027. Career links are leads for periodic checks. Membership does not confirm a vacancy, a Bangladesh work location or the current legal status of an employer.

* [BASIS member directory](https://basis.org.bd/member-list) supplies the membership numbers, employer names and public company websites. A profile URL is https://basis.org.bd/company-profile/ followed by the membership number. The crawler refreshes pages incrementally and ignores contact fields.
* [BDDevs community directory](https://github.com/maxim-nizhar/awesome-directory-of-bangladeshi-software-companies) (maxim-nizhar) under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The seed extracts name and website facts, normalizes and combines them with public employer links, and omits salary reports, addresses and staff information. See [third-party notices](https://github.com/maxim-nizhar/awesome-directory-of-bangladeshi-software-companies/blob/main/THIRD_PARTY_NOTICES.md) for the original [MBSTU community project](https://github.com/MBSTUPC/tech-companies-in-bangladesh).
* [Bangladesh Tech Companies](https://github.com/imran-binhasan/bangladesh-tech-companies) (imran-binhasan) provides additional website leads. The MIT notice is below.
* Public career page leads were cross-checked against [TechShilpo](https://techshilpo.com/jobs/companies/) and [Abu Hurayra’s Bangladesh section](https://www.hurayraiit.com/qa-careers/), alongside existing boards in the JobWatch catalog. The international remote-only directory section is excluded.

## Operations

Run python -m app.it_directory with the same database as the web app. It imports the seed on version change, resumes BASIS pagination, checks up to 32 company sites, and schedules up to 64 due boards per run. The existing swarm workflow invokes this pass every 15 minutes when scheduled, and on manual all-group runs. This is a batch interval. The time between two visits to any single company depends on the queue, adaptive timing and network failures.

Each board has a lease and pause state. Directory updates retain manual links and pauses. Admin → Sources → Bangladesh IT companies allows search, status filtering, adding a public HTTPS hiring page and suspending a board. Non-directory ATS catalog entries continue through the standard crawler. Check errors and empty results independently. Access restrictions, failed redirects, JavaScript-only content, login-only content, unlinked notices, images, unlabelled PDFs and vacancies removed between visits can leave gaps. Admin-added links are fetched on the next due batch.

HTML jobs need technical role evidence. Explicit past dates and closed cards are skipped. A missing stated deadline is treated as a rolling opening, with a 30-day internal review window. Re-check the employer before applying. The automated checks cannot establish every eligibility rule, location or whether a form still accepts applications. No request to submit an application is made.

## Notices

MIT License

Copyright (c) 2018 MBSTU Programming Community
Copyright (c) 2025 Emran

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
