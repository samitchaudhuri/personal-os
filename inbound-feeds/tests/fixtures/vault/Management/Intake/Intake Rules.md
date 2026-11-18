---
created: 2026-08-10
status: active
tags:
  - mgmt
  - intake
---

# Intake Rules

Automated pull will land far more mail than we want written into Team, Portfolios, or Decisions. These rules decide what becomes an intake candidate. The Connect → Pull → Filter → Store path lives on [[Inbound Feeds Connectors]]; this note owns Filter content only. How a candidate may change a note in those folders lives on [[Updating Management Knowledge with Observations and Patterns]].

We keep one global rules file for now. When a second Account, Slack, or Calendar Filter needs different keep/drop lists, we split. Until then, Connect wiring (Cloud project, OAuth client, Account, Gmail vs Calendar API) stays on [[Inbound Feeds Connectors]] and does not fork these rules.

v1 pull Accounts are ULC Gmail and Personal Gmail, one global rules file. Slack and meeting-transcript auto-pull wait.

## Two ends of the ledger

| End | When it runs | Question it answers | Consumer |
| --- | --- | --- | --- |
| Ingress | After Pull, before Store | May this message become an intake candidate? | Desktop pull script (`os-intake-build`) |
| Process | During [[Batch Intake]] | May this candidate update Team / Work / Decisions / Context / Playbooks? | Intake workflow |

Ingress stays wider than Process. Prefer Store-and-skip over drop-forever when unsure; Process can still discard with a one-line reason in the run summary. Once stored, we examine the candidate against the brain and skip when the content repeats what is already there.

## Ingress (message → candidate files)

### Keep

Keep when any one of these matches:

- A participant (From, To, or Cc) matches a vault note in [[People]] whose frontmatter includes `types: contact` (match on display name or on an email recorded on that note). That is the hard always-include set. It covers `Management/Team/` and `References/` contacts (family, advisors) and skips thin People stubs without `contact` (for example celebrity or author notes). Adding or removing `contact` on a People note changes the allowlist; folder path does not matter.
- A message from a watched sender that mentions a watched subject in its subject line or body. Watched senders are the domains under [[#Watched sender domains]] plus the business domains of everyone in our contact list, so a new person at a known franchise or vendor domain qualifies before they have a People note. Consumer mail domains such as gmail.com never count as contact domains. Watched subjects are the words and phrases under [[#Watched subject words]]. `intake.py` reads both lists from this note on every run, so edit them here and nothing else. The subject list also feeds the marketing drop below, because a short message with an unsubscribe footer survives when its body holds a watched subject.
- Any message in a thread where we sent a message ourselves, because our reply turns a cold thread into a conversation. Gmail marks our own messages with the SENT label. The calendar, marketing, and receipt drops run before this check, so replying to a promo does not keep the promo. Added 2026-09-28 after the 9/22 Personal Gmail pull dropped our reply to a recruiter and lost the [[Cloudbees Opening]] thread.
- Texts mirrored into an intake batch with a People contact on the thread (same keep logic as email once the text is in a batch).

### Drop

Drop at ingress when the message is clearly noise:

- Bulk marketing, drip, and newsletter mail (unsubscribe footers, open-tracking pixels as sole substance, stage-congratulation templates with no thread history involving us).
- Pure calendar RSVP or “invitation updated” with no body substance.
- Automated receipts and payment confirmations with no dispute or decision attached.
- Cold outreach whose only participants sit outside People contacts and outside ULC / Sequel / known vendor domains above, in a thread where we have not sent a message.

### Borderline → Store with `needs_review: true`

- New sender in a known vendor or franchise domain, not yet a People contact.
- Thread that mixes franchise ops with household or personal legal (for example living-trust managers for HoldCo).
- Attachment packs that look like formation or site material with no matching People contact yet.

### Watched sender domains

One domain per bullet, lowercase, no `@`. Contact domains from [[People]] are added at run time and do not belong here.

- sequelbrands.com
- ultimatelongevitycenters.com

### Watched subject words

One word or phrase per bullet. Each entry matches as a whole word or phrase, ignoring case, so `site` does not match website. Write spelling variants as separate bullets.

- decision
- deadline
- loi
- letter of intent
- site
- build-out
- buildout
- please reply
- please confirm
- please review
- please advise
- need a reply
- needs a reply
- entity
- formation
- lease
- compliance
- franchise
- counsel
- invoice
- amendment
- operating agreement
- articles of organization
- holdco
- opco

## Process (candidates → Management brain)

### Act on

- Facts that change Status, Coaching Focus, KPIs, Risks, or a dated observation on a Team or Portfolio file.
- Decisions with options and a choice, or a clear pending choice → `Management/Decisions/`.
- Boss, org, or political context → `Management/Context/`.
- Anchored “When X I do Y” moves only when the input states the move.
- Cross-source reinforcement: when the same fact appears in email and a meeting note (or later Slack), prefer one brain write that cites both sources.

### Skip

Leave the candidate in the batch and note the skip in the run summary when:

- Logistics already on the calendar with no new decision (time confirmations, “talk Saturday”).
- Duplicate of a fact already on the Team or Portfolio file with no delta.
- Marketing or template prose that survived ingress but carries no operator action.
- Speculative advice with no ask and no decision (file under Context only if it changes how we operate).

### Triangulation (v1 stub)

| Source | v1 role |
| --- | --- |
| ULC Gmail | Primary ingress |
| Meeting notes (`Notes/*Meeting*`) | Process-time cross-check; do not auto-pull into Intake batches yet |
| Slack | Deferred until after Gmail Filter → Store works |
| Personal Gmail | Second Account; same global rules until we learn we need a split |

When email and a meeting disagree, surface a Conflict in Step 2 of [[Batch Intake]]; do not auto-resolve. If the candidate should update a note, [[Updating Management Knowledge with Observations and Patterns]] assigns Automatic or Confirmation.

## Implementation notes for `os-intake-build`

Prefer post-pull evaluation against this markdown file over a fragile Gmail search as the only Filter. An optional API query may narrow Pull for cost or noise; Keep / Drop / Borderline above remain authoritative.

Store layout, intake batch file types, and token paths live on [[Inbound Feeds Connectors#Design stubs]]. Do not write refresh tokens or client secrets into this note.

Exclude this file, [[Intake Ledger]], and [[Updating Management Knowledge with Observations and Patterns]] from weekly batch ingestion in [[Batch Intake]].

## Decision log

- 2026-08-10: Spec opened and closed for `os-intake-rules-spec`. Both ledger ends; ingress wider than process; hard always-include is [[People]] notes with `types: contact` (not Team folder alone); global rules until a second Account or source forces a split. Path locked on [[Inbound Feeds Connectors]]; Dave 7/30 on [[2026-07-30 Meeting with Dave Kline#Decisions]].
- 2026-08-10: Always-include widened from `Management/Team/` to [[People]] + `contact` so References contacts (family, advisors) match on personal and ULC mail; thin People stubs without `contact` stay out.
- 2026-08-12: Update modes moved to [[Updating Management Knowledge with Observations and Patterns]] (`os-slow-fast-brain` closed). This note stays keep/drop only.
- 2026-08-13: Personal Gmail pull uses this same global file. Split only if the two Accounts start needing different keep/drop lists.
- 2026-11-18: Merged the franchise-ops and vendor keep rules into one watched-sender plus watched-subject rule, to match `intake.py`, which already tests a known sender domain together with a subject or body keyword. Wording change only, no change to what the pull keeps.
- 2026-11-18: Moved the two watchlists out of `intake.py` into [[#Watched sender domains]] and [[#Watched subject words]] on this note. The script reads them on every run and stops with an error if a list is missing or empty. Day-one lists reproduce the old `FRANCHISE_DOMAINS` and `SUBSTANCE` exactly, with the `build-?out`, `need(s) a reply` and `please (…)` patterns written out as separate entries. Verified on 862 fixture messages before and after, no change in what the pull keeps. Contact-derived domains and the consumer mail exclusion are unchanged.
