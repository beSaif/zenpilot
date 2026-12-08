# Guide mode ("Show me"): market research

Status: research, December 2026. Nothing here is built. Numbers come from the linked pages; analyst
market sizes disagree a lot, so treat them as ranges, not facts.

**The idea in one line.** zenpilot already *does* web tasks. Guide mode *teaches* them instead. A
ghost cursor and spotlight point at the real button and say why. zenpilot waits for the user to
click, nudges on a wrong click, offers "Do it for me" per step, and can save the walkthrough for
replay (no AI) or practice. It reads the live accessibility tree, so it works on any site with no
setup by the site owner.

---

## 1. Market

### Digital adoption platforms (DAPs): the incumbents

These put tours and tooltips inside an app. The **app owner** (or the buyer's IT team) builds and
maintains each flow.

| Company | Money | Pricing |
|---|---|---|
| **WalkMe** | SAP bought it for **$14/share, about $1.5B** cash, a 45% premium. [Announced June 2024](https://news.sap.com/2024/06/sap-enters-agreement-to-acquire-walkme/), [closed Sept 2024](https://ir.walkme.com/news-releases/news-release-details/sap-completes-acquisition-walkme). 2023 revenue was **$267M** from about 1,640 customers. [548 of them paid over $100K a year](https://ir.walkme.com/news-releases/news-release-details/walkme-ltd-announces-fourth-quarter-and-full-year-2023-financial). | Quote only. Mid-size deals run **$120K–$400K a year**, or about **$15–30 per user per month** ([Vendr](https://www.vendr.com/marketplace/walkme)). |
| **Whatfix** | **$125M Series E** in Sept 2024, led by Warburg Pincus ([press release](https://whatfix.com/newsroom/press-releases/whatfix-raises-125-million-series-e/)), at a reported [~$900M valuation](https://news.crunchbase.com/venture/whatfix-raise-software-tools-warburg-softbank/). Shipped "ScreenSense" AI agents [in Sept 2025](https://whatfix.com/newsroom/press-releases/whatfix-launches-ai-agents-to-accelerate-business-outcomes-for-enterprises/). | Quote only. |
| **Pendo** | **$2.6B valuation** and $100M ARR in 2021 ([Pendo](https://www.pendo.io/news/pendo-raises-150-million-to-help-companies-deliver-software-that-meets-rising-user-expectations/)). Says it [passed $200M ARR](https://siliconvalleyinvestclub.com/companies/pendo/) by Jan 2024. | Free up to 500 MAUs. Paid plans are roughly [$16K–$142K a year](https://userorbit.com/blog/pendo-pricing-guide), with a typical mid-market deal near $47K. |
| **Userlane** (Munich) | About [$16M raised in total](https://tracxn.com/d/companies/userlane/__CMunWkmFyMUHd4Xr6K_a2yoyypbTb163HfhtjpZ1zkI/funding-and-investors). | Quote only. |
| **Appcues** | Mid-size, VC-backed. | From about **$500/mo** ([Userorbit](https://userorbit.com/blog/pendo-pricing-guide)). |
| **Userpilot** | Mid-size, VC-backed. | **$299/mo** for 2,000 MAUs ([Flook](https://flook.co/blog/appcues-alternatives)). |
| **Chameleon** | Small: a [$1.9M seed](https://www.chameleon.io/blog/chameleon-on-tech-crunch-and-wall-street-journal). | **$279/mo** for 2,000 users ([Flook](https://flook.co/blog/appcues-alternatives)). |

**Key point.** DAPs charge per *app user* (MAU), and the *app vendor* pays. WalkMe and Whatfix also
sell to large firms that buy them for their staff, per employee. Nobody sells to the person who is
stuck.

### How-to capture tools

These record a person's clicks and turn them into a guide with screenshots or a video.

| Company | Money | Pricing |
|---|---|---|
| **Scribe** | **$75M Series C at a $1.3B valuation**, Nov 2025. [5M+ users](https://x.com/scribeceo/status/1988673516623822849) ([TechCrunch](https://techcrunch.com/2025/11/10/scribe-hits-1-3b-valuation-as-it-moves-to-show-where-ai-will-actually-pay-off/)). | **$13/seat/mo** for teams (5-seat minimum), $25 for one person ([Scribe](https://scribe.com/pricing)). |
| **Tango** | VC-backed. Its "Guide Me" in-app walkthrough is Enterprise-only. | **$15–22/user/mo** ([dubble](https://dubble.so/compare/scribe-vs-tango)). |
| **Guidde** | AI video docs. A $15M extension brought it to [$30M raised](https://www.guidde.com/blog/building-the-future-of-digital-adoption). | Per seat. |
| **Clueso** | AI product videos. [$10M Series A](https://www.vcaonline.com/news/2026101304/clueso-raises-10m-series-a-to-build-the-agentic-video-platform-for-businesses/) in 2026, $12M in total. | Per seat. |
| **Loom** | Atlassian [bought it for ~$975M](https://techcrunch.com/2023/10/12/atlassian-to-acquire-former-unicorn-loom-for-975m/) in 2023. It is the default "just record a video" tool. | Per seat. |

**Key point.** Scribe's $1.3B says buyers pay well to *document* how work gets done. But a Scribe
guide is a static page next to the app. It can't see what the user is doing, and it goes stale when
the UI changes.

### AI-native entrants (live, on-screen guidance)

| Who | What it does | Threat to zenpilot |
|---|---|---|
| **Microsoft Copilot Vision "Highlights"** | Say "show me how" and Copilot highlights where to click in a shared app or browser window. [Insiders since May 2025](https://blogs.windows.com/windows-insider/2025/05/12/copilot-on-windows-windows-insiders-can-now-use-vision-with-2-apps-and-new-highlights-feature-with-1-app/). Pixel-based, one app at a time, Windows only. | **High** for Microsoft-stack users (Power BI!). It is the closest idea to ours. |
| **Google Gemini in Chrome** | [Auto browse](https://blog.google/products-and-platforms/products/chrome/gemini-3-auto-browse/) does tasks for you. Mariner's ["Teach and Repeat"](https://www.forbes.com/sites/ronschmelzer/2025/05/20/google-geminis-agent-mode-and-project-mariner-shows-the-future-of-ai-agents/) learns a task from *your* demo, which is the reverse of teaching. Gemini Live screen share talks you through a task but doesn't point. | Medium. Built to *do*, not to *teach*. |
| **OpenAI ChatGPT Atlas** | AI browser with agent mode, [launched Oct 2025](https://www.extremetech.com/internet/openai-launches-ai-browser-chatgpt-atlas-to-rival-google-chrome-perplexity). Perplexity Comet is similar. | Medium. Same "do it for me" framing. |
| **Clicky / heyclicky** | Open-source Mac buddy next to the cursor. It sees the screen, talks, and [points at UI elements](https://www.producthunt.com/products/clicky-2). Runs on Claude. [heyclicky](https://www.heyclicky.com/) adds Windows, a free tier, and Pro/Max plans. | **High on concept**, consumer-focused. Screenshot-based, so pointing is approximate. |
| **Cor "Obi"** | Voice AI that sees the user's screen and guides them through onboarding. [$2M pre-seed](https://www.linkedin.com/posts/mantasaleks_thrilled-to-announce-our-2m-pre-seed-activity-7401757254443802624-D1aX). Sold to SaaS vendors with ["no CSS selectors to maintain"](https://getcor.ai/blog/pendo-alternatives). | Medium. Same pitch, but the vendor has to install it. |
| **Adopt AI** | Turns apps into agents you can talk to. [$6M seed](https://www.prnewswire.com/news-releases/adopt-ai-raises-6m-to-transform-apps-to-agents-302453047.html), May 2025. | Low. Vendor-side, and it acts rather than teaches. |
| **Command AI (CommandBar)** | Amplitude [bought it in Oct 2024](https://techcrunch.com/2024/10/15/amplitude-buys-command-ai-to-bolster-its-app-engagement-offerings/). It is now "Amplitude Guides and Surveys". | Low. Shows that DAP startups end up folded into analytics suites. |
| **Tandem** (usetandem.ai) | Raised a [$3.8M seed](https://www.trysignalbase.com/news/funding/tandem-ai-secures-38m-seed-funding) for in-app AI copilots, then [pivoted](https://usetandem.ai/) to tools for implementation teams. | A warning: in-app copilots sold to vendors are a hard sell. |

**What's still open.** The incumbents need the app owner to install them and an author to build
each flow. Big-tech AI mostly *does* tasks; Copilot Highlights is the exception. Clicky teaches,
but it guesses positions from screenshots and keeps nothing for replay. No one sells a
**browser-side, user-installed teacher that points at exact DOM elements, checks the click, and
turns a session into a replayable lesson**.

### Market size

- DAP market estimates for 2025 run from **$1.2B to $3.0B**, growing 13–22% a year
  ([Fortune BI](https://www.fortunebusinessinsights.com/digital-adoption-platform-market-107609): $1.24B to $4.37B by 2034;
  [MRFR](https://www.marketresearchfuture.com/reports/digital-adoption-platform-market-31704): $3.0B to $22B by 2035;
  [Coherent](https://www.coherentmarketinsights.com/industry-reports/digital-adoption-platform-market): $1.6B in 2026).
  WalkMe's real $267M revenue suggests the low end is closer to true.
- Corporate training is a **$427B** market, and software makes up 66% of it ([Grand View](https://www.grandviewresearch.com/industry-analysis/corporate-training-market-report)).
- Large firms spent on average **$5.1M on digital adoption** in 2025, up from $2.8M in 2023. They
  [wasted $104M on underused tech in 2024](https://ir.walkme.com/news-releases/news-release-details/enterprises-wasted-104m-underused-tech-2024-while-75-workers).
- WalkMe's 2026 study puts the loss at [**51 workdays per employee per year**](https://www.walkme.com/news-releases/enterprises-lose-51-workdays-per-employee-to-technology-friction-annually-despite-record-ai-investment-walkme-global-study-of-3750-finds/)
  from tech friction. 88% of executives think staff have the tools they need; only 21% of workers
  agree. (This is a vendor's study, so expect some bias.)

---

## 2. Who has the pain

Ranked by **pain × willingness to pay**. "Web?" asks whether the app runs fully in a browser tab,
which zenpilot needs.

| # | App | Who | Typical "how do I…" | Evidence | Web? |
|---|---|---|---|---|---|
| 1 | **SAP S/4HANA Fiori / SuccessFactors / Ariba / Concur** | Finance, HR and procurement staff during a rollout | "Post a goods receipt", "approve a PO", "file an expense" | Every S/4 rollout needs Fiori end-user training ([onboarderp](https://onboarderp.com/sap-s4hana-training/)). SAP paid $1.5B for WalkMe for this reason. | Yes (Fiori) |
| 2 | **Workday** | Every employee, plus HR admins | "Change tax withholding", "request time off", "run a headcount report" | Big rollouts; a large consulting and DAP spend. | Yes |
| 3 | **Salesforce** | Sales reps, admins | "Log a call", "build a report", "make a list view" | [55% of CRM rollouts miss their goals](https://www.crmreviews.com/insights/crm-adoption-rate-improvement/), mostly because people don't adopt them. Adoption threads on [Trailblazer](https://trailhead.salesforce.com/trailblazer-community/feed/0D5KX00000al2E60AI). | Yes |
| 4 | **Power BI (service)** | Analysts, managers, career switchers | "Add a slicer", "share a report", "set a refresh schedule" | [30M monthly users](https://community.fabric.microsoft.com/blog/fbc_pbiupdatesblog/power-bi-2025-holiday-recap-a-decade-of-innovation-and-impact/5173964). Whole Udemy and PL-300 prep categories ([Udemy](https://www.udemy.com/topic/microsoft-pl-300/)). | Service yes. **Desktop is a Windows app, not web.** |
| 5 | **ServiceNow** | Employees filing tickets, IT agents | "Raise a request", "find a KB article" | Tier-1 tickets cost about **$22** each, against **$1–4** for self-service ([ScreenMeet](https://www.screenmeet.com/blog/it-help-desk-cost-per-ticket-benchmarks)). | Yes |
| 6 | **Healthcare EHR web portals** (Epic web, athena, Cerner) | Clinicians, front desk | "Reorder a lab", "route an inbox message" | Doctors spend [5.8 hours in the EHR per 8 hours of patient time](https://www.ama-assn.org/practice-management/digital-health/five-physician-specialties-spend-most-time-ehr). | Partly. Epic Hyperspace is mostly a desktop app. HIPAA makes this hard. |
| 7 | **NetSuite** | SMB finance | "Make a saved search", "close the period" | Steep learning curve; a big partner training market. | Yes |
| 8 | **Google Ads / Meta Ads Manager** | Small business owners, junior marketers | "Set up conversion tracking", "make a lookalike audience" | ["Is Meta Ads Manager built to confuse?"](https://www.reddit.com/r/DigitalMarketing/comments/1lx8gwy/is_meta_ads_manager_built_to_confuse_or_am_i_just/) Money is at stake on every click. | Yes. **Google captchas automated browsers.** |
| 9 | **Google Analytics 4** | Marketers, site owners | "Where's my bounce rate?", "make an exploration" | Years of ["what do you hate most about GA4"](https://www.reddit.com/r/SEO/comments/1fdenje/what_do_you_hate_most_about_ga4/) threads. | Yes (Google) |
| 10 | **QuickBooks Online** | Small business owners, bookkeepers | "Reconcile the bank", "categorize Shopify payouts" | Constant [r/quickbooksonline](https://www.reddit.com/r/quickbooksonline/comments/1vqrsvm/how_do_you_handle_bank_reconciliation_in/) how-to threads. | Yes |
| 11 | **AWS / Azure consoles** | Developers, students | "Set up an S3 bucket policy", "make a budget alert" | Mistakes cost money and cause security holes; there is a huge certification market. | Yes |
| 12 | **Jira / Confluence admin** | Team leads, new admins | "Change a workflow", "add a custom field" | Admin screens are deep and seldom used, so people forget them between uses. | Yes |
| 13 | **HubSpot** | Marketers at small firms | "Build a workflow", "set up a form" | HubSpot Academy exists because of this. | Yes |
| 14 | **Shopify admin** | New merchants | "Set up shipping zones", "add a discount" | Every setup is a one-off, so people never get practice. | Yes |
| 15 | **Tableau (Cloud/Public)** | Analysts, students | "Make a dual-axis chart" | The authoring UI is dense. | Web authoring is limited; Desktop is the main tool. |
| 16 | **Government portals** (tax, visas, benefits) | Citizens, especially seniors and immigrants | "Fill the W-4 estimator", "renew a visa" | The [IRS Withholding Estimator](https://www.irs.gov/individuals/tax-withholding-estimator) takes "about 25 minutes". Among people 65+, confidence with telehealth drops to [77%](https://www.aarp.org/pri/topics/technology/internet-media-devices/digital-literacy-skills/). | Yes. Low willingness to pay; sell via nonprofits and government. |
| 17 | **Canvas / Moodle LMS** | Teachers, students | "Set up a quiz", "grade with a rubric" | Every semester brings new staff and TAs. | Yes |
| 18 | **Excel / Sheets on the web** | Everyone | "Make a pivot table", "use XLOOKUP" | The largest how-to category on YouTube. | Yes |
| 19 | **Banking portals** | Seniors, small businesses | "Set up a wire", "add a payee" | High fear of mistakes; scams. | Yes. **Risky: never "do it for me" here.** |
| 20 | **Figma** | Non-designers (PMs, marketers) | "Make an auto-layout", "export assets" | Mostly a canvas, so the accessibility tree is thin. | Partly |

**Top 5 to lead with:** SAP Fiori/SuccessFactors rollouts, Workday, Salesforce, Power BI service,
and ServiceNow self-service. Enterprises pay for these today, through DAPs and training firms.
For B2C, lead with **Power BI, Excel, Ads Managers and QuickBooks**: people already pay for courses
on them.

---

## 3. Feature requirements

### What guided tours do well
- **Spotlight plus a short tooltip** on the real element. Users understand it right away.
- **Short flows.** Chameleon's benchmark of millions of tours found drop-off rises sharply
  [after 4 steps](https://www.chameleon.io/patterns/tours).
- **Checklists and progress** ("3 of 5 done").
- **Analytics.** Admins see where users drop off.
- **Branching** on what's on screen ("if the dialog is open, skip ahead").

### What users and buyers hate
- **Tours break when the UI changes.** Flows are tied to CSS selectors and need constant fixing
  ([RFP.wiki on WalkMe](https://www.rfp.wiki/hr-office/digital-adoption-platforms/userflow/walkme); WalkMe's own
  [support pages](https://support.walkme.com/knowledge-base/split-or-error-handling-step-not-working-correctly/)
  are full of selector fixes). Competitors now sell "no selectors to maintain" ([Cor](https://getcor.ai/blog/pendo-alternatives)).
- **Forced, generic tours** that pop up on login and get dismissed.
- **Authoring cost.** Someone has to build every flow; WalkMe projects run $10K–$100K+ just to
  deploy ([Nimbia](https://nimbia.ai/compare/walkme-pricing)).
- **Price.** $50K–$400K a year puts DAPs out of reach of small firms and individuals.
- **Static docs go stale.** Scribe and Loom guides drift from the real UI and don't know where
  the user is.
- **Only the vendor can install them.** You can't get a WalkMe tour for an app your company
  didn't buy one for.

### What a live AI approach fixes
- **No authoring.** The user asks; the guide is made on the spot from the live accessibility tree.
- **Doesn't break.** Each step re-reads the page, so a moved button is just found again.
- **Works anywhere.** Any site, with no vendor install.
- **Answers *this* user's question,** not a generic tour.
- **Knows when you're off track.** Wrong-click nudges come from comparing the clicked element with
  the target.

### Prioritized features for zenpilot guide mode

T = table stakes. D = differentiator.

1. **Spotlight plus ghost cursor on the exact element**, scrolled into view (T).
2. **One short step at a time with a "why"** in plain words (T).
3. **Wait for the real click or keystroke, then advance on its own** (D: most AI tools only *say* what to do).
4. **Wrong-click nudge** without blocking the user. "That's *Filters*; we want *Format*" (D).
5. **"Do it for me" on any step**, using zenpilot's existing actions (D: no one else mixes teaching and doing).
6. **Recover when the page changes**: re-find the target by role and name, and re-plan if it's gone (D).
7. **Save a walkthrough as a replayable lesson with no AI**: role and name anchors, with fallbacks (D: cheap and shareable).
8. **Practice mode ("now you try")**: replay with hints hidden, scored by checking the clicks (D).
9. **Ask in plain words** ("how do I add a slicer?") and get a plan before the first step (T).
10. **Pause, back, and skip**, with progress shown as "Step 3 of 6" (T).
11. **Never act on sensitive steps** (payments, submit, delete) without an explicit OK. Reuse zenpilot's stop-before-submit rule (T for trust).
12. **Share a lesson** as a file or link that a teammate replays in their own browser (D: a growth loop).
13. **Redact private data** from saved lessons and logs: field values and names (T for B2B).
14. **Team library and analytics**: which lessons get used and where people get stuck (T for B2B, later).
15. **Voice narration and captions**, with keyboard-only and screen-reader-friendly controls (D for accessibility).

---

## 4. Go-to-market angles

### B2C
- **Career switchers and students learning Power BI, Excel, SQL tools or GA4.** They already pay
  $15–$130 for Udemy courses ([PL-300 courses](https://www.udemy.com/topic/microsoft-pl-300/)).
  Pitch: "a tutor that sits in your real tool." Price: **$10–15/mo**, or a free tier of
  3 guided sessions a day.
- **Small business owners** in Meta Ads, QuickBooks or Shopify. Every click spends money, so they
  will pay to avoid mistakes. Price: about **$19/mo**.
- **Seniors and their families** on government, health and banking portals. Huge need, low
  willingness to pay. Reach them through libraries, AARP-style groups and digital-inclusion
  grants: [90% of adults 50+ back state digital-skills programs](https://www.aarp.org/pri/topics/technology/internet-media-devices/digital-literacy-skills/).

### B2B
- **Onboarding and change management at SAP, Workday or Salesforce rollouts.** This is the money.
  The buyer is the CIO or HRIS lead, or the systems integrator (Accenture, Deloitte). Pitch:
  "WalkMe-style guidance for any internal app, with zero flows to build." Price: **$3–8 per
  employee per month**, well below WalkMe's $15–30.
- **IT support deflection.** Each how-to ticket that becomes a guided session saves about $20
  ([ScreenMeet](https://www.screenmeet.com/blog/it-help-desk-cost-per-ticket-benchmarks)).
  Plug in at the ServiceNow or Jira Service Management portal: "Show me how" instead of "open a
  ticket".
- **Saved lessons as an IT asset.** IT records once (an AI session approved by a human) and
  thousands replay at no AI cost. This competes with Scribe ($13/seat) by being *live* on the page.

### Training companies and course creators
- Sell **lesson packs** (for example "Power BI: 20 practice lessons") that play on the real tool.
  Revenue share with creators. Selling a tutor that sits in the learner's real app is new.

### Accessibility
- Spotlight plus voice plus "do it for me" helps people with low vision, motor or cognitive
  impairments. The accessibility-tree approach suits this, and it is good PR. **But** it doesn't
  replace a screen reader, and the overlay must not break one.

### Pricing summary
| Tier | Price | Includes |
|---|---|---|
| Free | $0 | 3 guided sessions a day, unlimited replay of saved lessons |
| Learner | $12/mo | Unlimited guided sessions, practice mode |
| Team | $8/user/mo | Shared library, redaction, SSO later |
| Enterprise | $3–8/employee/mo | Admin, analytics, self-hosted or bring-your-own model |

### Risks
- **Privacy.** Guide mode reads enterprise pages: customer records, salaries, patient data. It
  needs: page text sent only for the active tab, field values redacted by default, a
  zero-retention model option, a bring-your-own-key or on-prem model, and a clear data-flow
  diagram for security reviews.
- **Locked into the browser.** zenpilot is Zen/Firefox only today, and enterprises run Chrome or
  Edge. **A Chrome/Edge extension is a must for B2B.** The accessibility tree is available there
  too (`chrome.debugger` or CDP `Accessibility.getFullAXTree`).
- **Enterprise buying.** Expect SSO/SAML, SOC 2, deployment through managed browser policy, and
  allow-lists for which sites may be guided. That means 6–12 months before the first big contract.
- **Platform risk.** Microsoft (Copilot Highlights) and Google could ship "show me" free in Edge
  and Chrome. The moat has to be saved lessons, practice, team libraries and working across
  browsers and apps, not the pointing itself.
- **Accuracy.** Pointing at the wrong button erodes trust fast. Canvas apps (Figma, parts of
  Power BI visuals) have thin accessibility trees, so a screenshot fallback is needed.
- **LLM cost per guided session (estimate).** Assume one model call per step: a pruned
  accessibility-tree snapshot of ~5K tokens, ~3K of system and tools (cached), ~1K of history, and
  ~200 output tokens. A 10-step session is **~90K input + ~2K output tokens**.
  - Sonnet-class at [$2/$10 per M](https://www.sentra.app/articles/claude-api-pricing): **~$0.20 per session** (less with caching).
  - Haiku 5.5 at [$0.10/$0.50 per M](https://www.anthropic.com/claude/haiku): **~$0.01 per session**.
  - Wrong-click checks need no model call (compare element ids), and replay costs **$0**.
  - A heavy learner doing 5 sessions a day on Sonnet costs about $30 a month, too much for a $12
    plan. **Use Haiku for step-following and Sonnet only for planning or when stuck.** That brings
    it to roughly $1–3 a month.

---

## 5. Demo scenarios (public pages, no login)

Each takes 30–60 s. Avoid Google sites (captchas). Check each URL in Zen before shooting.

1. **Power BI: "How do I filter this report to one region?"**
   [playground.powerbi.com/sampleReportEmbed](https://playground.powerbi.com/sampleReportEmbed)
   is Microsoft's public sample report (see the [Embedded demo](https://playground.powerbi.com/embedded-demo)).
   The spotlight goes on the slicer, then a wrong click on a chart gets a nudge, then "Do it for
   me" on the last step. *This hits the owner's Power BI example head-on.* Risk: the report is a
   canvas in an iframe, so check how much the accessibility tree shows. Backup: any public
   "Publish to web" report on `app.powerbi.com/view?r=…` (many government dashboards use these).
2. **Grafana: "Show me how to change the time range and add a panel."**
   [play.grafana.org](https://play.grafana.org/) is official, no login, and lets anyone
   [create dashboards in a sandbox folder](https://community.grafana.com/t/creating-a-new-dashboard-anonymously-on-play-grafana-org/117562).
   It reads as "enterprise observability tool" and is rich in ARIA. **Best overall demo.**
3. **IRS Tax Withholding Estimator: "Walk me through this, I'm 67."**
   [apps.irs.gov/app/tax-withholding-estimator](https://apps.irs.gov/app/tax-withholding-estimator)
   is a 7-step government form. It needs no login and [saves nothing](https://www.irs.gov/individuals/tax-withholding-estimator).
   It's an emotional, seniors and accessibility story, with clean labelled form controls.
4. **Tableau Public: "How do I see the data behind this chart?"**
   [public.tableau.com/app/discover](https://public.tableau.com/app/discover). Pick a Viz of the
   Day, then guide to the tooltip, the "download" menu and changing a filter.
5. **Wikipedia: "Show me who changed this paragraph."** Any article → View history → compare two
   revisions. It is universal and familiar, and good for "saved lesson, replayed by a friend".
6. **GitHub: "How do I find when this line was changed?"** Any public repo → file → Blame → open
   the commit. Shows off developer onboarding.
7. **FRED (St. Louis Fed): "Add inflation to this chart."**
   [fred.stlouisfed.org](https://fred.stlouisfed.org/): Edit Graph → Add Line. A dense,
   finance-style UI with no login, and good for "practice mode".
8. **OpenStreetMap: "Show the cycling map layer and find a route."**
   [openstreetmap.org](https://www.openstreetmap.org/): Layers → Cycle Map → Directions. Visual
   and quick.

**Best three for the video:** play.grafana.org (dense pro UI, robust ARIA), the Power BI
playground sample report (matches the Power BI pitch; check its accessibility tree first), and the
IRS Withholding Estimator (human story, clean forms).
