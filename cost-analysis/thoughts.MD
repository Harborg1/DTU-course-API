# DTU Study Agent: Cost and Hosting Analysis

## Summary

The **model selected in Copilot Studio** is the largest cost driver, not the number of tool calls. Switching from the `Auto` model setting to a fixed model (ChatGPT 6 Luna) cut the cost of the same question from **13.1 to 5 credits** (≈ 60%). Reducing tool calls to one per question also helps, but less than expected.

At ~5 credits per question, the estimated cost falls from **$5,000–12,500** to roughly **$2,500 per semester**, provided this holds across question types (not yet verified).

## Measurements (November 2026)

| Question | Model | Tool calls | Credits |
|---|---|---|---|
| Find courses in artificial intelligence from DTU Compute at the MSc level | Auto | 2 (estimated) | ~13 |
| Hvad handler kurset Deep Learning om? | Auto | 2 (estimated) | ~15 |
| Hvad er læringsmålene i kurset "Introduction to artificial intelligence"? | Auto | 1 | 13.1 |
| "Okay, tak for hjælpen" (no tool call) | Auto | 0 | 0.5 |
| Hvad er læringsmålene i kurset "Introduction to artificial intelligence"? | ChatGPT 6 Luna | 1 | 5 |

Findings:

- With one tool call, the fixed rates (~2 credits for the generated answer, ~5 per agent action) predict ~7 credits. Under `Auto`, the actual cost was 13.1.
- A message with no tool call cost 0.5 credits, which matches no fixed rate. This indicates that `Auto` routes to a model billed **per token** (premium/reasoning tier).
- Under token billing, every message pays for the agent instructions, the tool schemas, the conversation history and the tool responses. Large tool responses therefore cost more, and they keep costing on every later message in the same conversation.

## Billing model

Rates as cited by third-party sources (not verified against Microsoft Learn or DTU's agreement):

| Event | Credits |
|---|---|
| Generative answer | 2 |
| Agent action (tool call) | 5 |
| Tenant graph grounding | 10 |
| Premium / reasoning model | 10 per 1,000 tokens |

Price per credit: ~$0.01 pay-as-you-go, ~$0.008 with prepaid capacity packs.

Internal users with a Microsoft 365 Copilot licence reportedly do not consume credits for internal agents. This could change the estimate significantly and should be checked with DTU IT.

## Cost estimate

**2,500 users × 25 questions per semester** = 62,500 questions.

| Setup | Credits per question | Estimated cost per semester |
|---|---|---|
| Auto model, several tool calls | 10–25 | $5,000–12,500 |
| Fixed model (Luna), one tool call | ~5 | ~$2,500 |

The Luna figure is based on a single question and must be confirmed with the test set in `docs/copilot_studio.md`.

## Short term: no platform change

In order of expected effect:

1. **Use a fixed model outside the premium/reasoning tier.** Done: Luna. Verify answer quality on the full test set before relying on it.
2. **One tool call per question.** Done: `include` on list-returning tools and updated agent instructions, so the agent no longer calls `get_course` after a search.
3. **Smaller tool responses.** Not done. Lower the default summary `limit` in `search_courses` (currently 10) and consider shortening descriptions in search results. This matters most if the model is billed per token.
4. **Shorter agent instructions.** Not done. The instructions are sent with every message.

## Hosting

The MCP server runs on **Vercel** and the database on **Supabase**. Both may have limits at scale, which should be verified by a load test:

- Vercel: function concurrency, 60-second time limit, cold starts
- Supabase: connection limits depending on plan

Moving to **Azure** (Container Apps + Azure Database for PostgreSQL) would give:

- DTU ownership of the service
- EU data residency under DTU agreements
- Entra ID authentication
- Operational handover to DTU IT

> **Note:** Moving the backend to Azure does **not** reduce credit consumption by itself. Credits are charged by Copilot Studio regardless of where the backend runs.

## Long term: cost at scale

Replacing Copilot Studio with an **Azure OpenAI model** and a **DTU-hosted chat frontend** could reduce running costs further at the same volume:

| Setup | Estimated cost per semester |
|---|---|
| Copilot Studio (Auto model) | $5,000–12,500 |
| Copilot Studio (fixed model, one tool call) | ~$2,500 |
| Azure OpenAI + own frontend | $200–2,000 |

With the lower Copilot Studio estimate, the gap is smaller than first assumed, which weakens the case for building and operating an own frontend. It should still be evaluated with a **pilot** that compares answer quality on the same test questions.

---

*All prices are approximate list prices and should be verified against DTU's actual agreements.*
