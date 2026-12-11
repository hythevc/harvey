# Skills

Skills are editable Markdown files that give the agent foundational sales knowledge. Each agent loads the skills it needs before making decisions.

## How Skills Work

When an agent runs, it calls `brain.load_skills_for_agent("agent_name")` which concatenates the relevant skill files and injects them into the prompt. This means you can change the agent's behaviour by editing these files — no code changes needed.

## Skill → Agent Mapping

| Skill | Scout | Writer | Handler | Sender | LinkedIn |
|-------|-------|--------|---------|--------|----------|
| `prospecting_tactics.md` | x | | | | x |
| `lead_qualification.md` | x | | | | |
| `account_navigation.md` | x | | | | |
| `signal_playbook.md` | x | x | | | |
| `email_frameworks.md` | | x | | x | |
| `sales_methodology.md` | | x | x | | |
| `offer_strategy.md` | | x | x | | |
| `objection_handling.md` | | | x | | |
| `linkedin_outreach.md` | | | | | x |
| `product_knowledge.md` | x | x | x | x | x |
| `competitive_intel.md` | | x | x | | |

## Built-in Skills

- **`prospecting_tactics.md`** — Google dorking queries, company website scraping, trigger events, referral mining
- **`lead_qualification.md`** — BANT screening, ICP scoring, MEDDIC framework, disqualification criteria
- **`account_navigation.md`** — Multi-contact handling, entry point strategy, multi-threading rules
- **`signal_playbook.md`** — Turning buying signals (hiring, tech stack, funding) into the email's first line; which signal wins when there are several
- **`email_frameworks.md`** — Cold email copywriting rules, banned AI patterns, 2026 reply-rate data (length, offer CTAs, cadence, no tracking), 5 frameworks (AIDA, PAS, BAB, QVC, 3Ps)
- **`sales_methodology.md`** — ABC Loop, conversation flow, tone calibration, ethical guidelines
- **`offer_strategy.md`** — Offer ladder by engagement level, closing mechanics, timing rules
- **`objection_handling.md`** — LAARC framework, 4 objection categories with responses
- **`linkedin_outreach.md`** — Connection sequences, messaging templates, rate limits

## Product Skills

`harvey train <url>` generates these for a product. In this fork they are written
by hand for SourceContacts and tracked in git; running `harvey train` can
overwrite them.

- **`product_knowledge.md`** — What SourceContacts sells, what is in a pack, how pricing is handled, who it is for, disqualifiers
- **`competitive_intel.md`** — Alternatives described by type (self-serve contact databases, in-house research), with responses

## Adding or Editing Skills

1. Edit any `.md` file in this directory
2. Changes take effect on the next heartbeat cycle (no restart needed)
3. To add a new skill, create the file and add it to the `skill_map` in `harvey/brain.py`
