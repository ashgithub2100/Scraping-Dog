# CivicPulse AI plan review

The strongest demo is one Jaipur incident whose advisory changes as better evidence arrives. Show the original notice, the affected area, and a later update that narrows the area or confirms restoration.

## Mistakes to fix

1. **Correct both scoring examples.** The verification example totals **91.25**, and the severity example totals **77.0**. Define how the 0–1 source weights feed the 0–100 verification scale, how missing inputs are handled, and where severity bands begin and end. Record the evidence behind each score and make unresolved critical contradictions a publication gate.
2. **Remove report growth from the severity formula.** Use it to prioritize investigation. Copies can inflate report volume while the disruption stays the same. Removing the growth term leaves weights totaling 0.90. To retain a 100-point scale, divide the remaining weighted sum by 0.90. The example becomes 68.5 / 0.90 = **76.11**, compared with **77.0** under the original formula. Label severity unknown if the available evidence cannot establish the impact.
3. **Separate verification, service status, and processing progress.** A verified incident can be scheduled, ongoing, or resolved. Internal stages such as `VERIFYING` and `ACTIONABLE` describe the pipeline. Define the follow-up for each outcome, including partial verification and a pending human review.
4. **Compare claims within the same time window and area.** A morning outage and a noon restoration notice can both be accurate. A maintenance notice can confirm the schedule while the actual interruption and restoration remain unconfirmed. Attribute syndicated copies to their original source when checking independence.
5. **Move publication decisions out of the recommendation agent.** Let the agent draft sourced advice. Have the backend apply publication rules for evidence freshness, location precision, critical conflicts, and material changes since the previous alert.
6. **Prepare for an empty live search.** Use a clearly labeled replay of a real public notice and a follow-up for the demo. Show a live scan separately, including how the dashboard distinguishes an empty result from failed source checks.

## Suggested additions

- **Claim-level evidence.** Store the supporting excerpt, URL, timestamp, and affected area for each key claim. A source can confirm which neighborhoods are affected while leaving the restoration time unknown.
- **Jaipur source registry.** Record the responsible authority, notice page, coverage area, and expected update cadence for each category. Check official notice pages directly and use Scrapingdog search to find other evidence. Test Hindi and English queries and alternate locality spellings. [Scrapingdog Google Search API documentation](https://www.scrapingdog.com/documentation/google-search-api/)
- **Freshness and map precision.** Show the last successful retrieval separately from the latest attempt. A failed noon refresh must preserve the 09:00 evidence timestamp. Show whether the affected area is a road segment, locality, or broader region and use that precision to route alerts.
- **Correction and restoration updates.** Recheck active incidents even when discovery finds nothing new. Notify newly affected sectors when coverage expands, send restoration updates to the recovered sector, and send corrections to recipients of the superseded claim. Deduplicate notifications for each update and audience.
- **Small labeled evaluation set.** Include stale articles, syndicated copies, similar locality names, planned work, partial restoration, and failed scrapes. Track false alerts, missed incidents, duplicate alerts, and unsupported recommendations before tuning the weights.

## Recommended 24-hour scope

Pick one incident category based on which Jaipur authority publishes accessible notices and follow-up updates. Keep discovery, verification, and recommendation as distinct stages, and use a deterministic coordinator for state transitions and publication rules. Demo an incident card with supporting excerpts, an affected area, and one meaningful status change. Add the map and other categories after that flow works end to end.

## Deeper design review

| Gap in the plan | Failure case | Suggested rule |
| --- | --- | --- |
| Corroboration has a score but no claim-specific rule | A utility notice and two articles quoting it score like three independent confirmations. A genuine first-party schedule might have only one source. | Track which source each claim came from, including upstream attribution. Accept a relevant first-party notice for the plan it announces. Require separate evidence for observed impact or restoration. |
| Deduplication happens before detailed verification | Two nearby closures get merged, or a restoration update replaces the original outage evidence. | Deduplicate source copies separately from incident matching. Keep each observation, allow ambiguous matches to remain pending, and make merges reversible. |
| The incident schema has one place and one status | One of three neighborhoods regains service, and the dashboard closes the entire incident. | Store affected areas individually, with status, effective timestamp, and evidence per area. Publish the remaining disruption after partial restoration. |
| Detection and publication times cannot describe the whole event | An old article is reindexed today, or an advisory with an expected end time becomes a false restoration. | Record planned start/end, observed event time, publication time, and retrieval time separately. Preserve an unknown value when the document omits a time. Use Jaipur local time to interpret dates. |
| The recheck loop lacks limits and a stopping rule | An unverified report consumes credits indefinitely, or a confirmed outage goes stale while new incidents keep arriving. | Give active incidents their own recheck queue. Set retry limits and expiry rules by state, track failed source checks, and expose the last successful check. |
| The extraction example asks for JSON but returns the model's raw result | Malformed fields enter the database, or a webpage instruction influences a later tool call. The first 12,000 characters can also omit the relevant notice. | Validate structured output against a schema and check excerpts against the retrieved content. Extract relevant sections or process long documents in chunks. Treat page text as untrusted data and keep fetching and publication privileges outside the extraction step. |
| Recommendation requests repeat the same official-directory searches | Every incident costs extra credits and can surface a different complaint URL. | Maintain a reviewed directory for official channels by category and jurisdiction. Fetch fresh incident-specific instructions when needed and link to the notice that supports them. |
| A single scan has no defined partial-failure behavior | Search succeeds, scraping times out, and a retry creates a duplicate incident or notification. | Record outcomes per source and stage. Use bounded retries, preserve previously verified evidence, and deduplicate notifications by incident, published update, and audience. |

For the first frontend, expose evidence status, affected area, last check, and timeline together. Keep the planned, interrupted, and restored states independently visible in the demo so the verification and publication rules can be evaluated before adding live notifications.

## Implementation findings on main

These findings come from static review of commits [687697f](https://github.com/ashgithub2100/Scraping-Dog/commit/687697f) and [24c710f](https://github.com/ashgithub2100/Scraping-Dog/commit/24c710f). The examples below describe regression checks for the proposed fixes.

| Priority | Finding | Correction and regression check |
| --- | --- | --- |
| P1 | **Undated pages can become fresh incidents.** The extraction prompt uses the scan date to interpret “tomorrow” when the publication date is missing. An archived notice can acquire a different outage date on every scan. | Resolve relative dates against a reliable source timestamp. Preserve the wording and return an unknown event date when the anchor is missing. Scan the same undated notice on two days and verify that neither scan invents a date. |
| P2 | **Extraction replay ignores inputs that affect the answer.** Production hashes the URL and page body even though the serialized prompt also includes the title, page date, and scan date. The replay lookup also omits the prompt version. The second commit refreshed the demo cassettes for v2, but the key still permits mismatches. | Include the exact serialized prompt and prompt version in the replay key. With a fixed clock, confirm an identical request replays and a changed date or version misses. |
| P2 | **The backend launcher uses one developer’s absolute paths.** Both the Python executable and application directory point inside a specific Windows desktop checkout. | Resolve the environment and application directory relative to the checkout. Launch from a second directory, including one with spaces. |
| P1 | **An unknown eval case can produce an empty PASS.** Selecting only `E99` scores zero cases. Every metric is absent and the pass predicate accepts all of them. | Reject unknown IDs before model calls and require at least one selected case to be scored. Check both an unknown ID alone and a mixture of valid and unknown IDs. |
| P1 | **A failed extraction can pass a negative case.** E11 expects no incidents. A model exception also produces an empty list, so a run of E11 alone can report a call failure and still pass. A missing saved prediction can have the same effect. | Track valid empty responses, call failures, and missing predictions separately. Simulate each for E11 and require a nonzero exit for incomplete runs. |
| P2 | **The stance eval can credit the wrong source.** It scores the first returned judgment without checking its ID. A correct label attached to an unknown ID earns credit even though production discards it. | Match judgments by source ID. Check unknown, missing, duplicate, and reordered judgments, including a case with two sources. |
| P2 | **Equal incident counts hide substitutions.** One invented power outage replacing one expected road closure earns full count-based detection credit and zero false positives even when their locations also differ. | Count unmatched predictions as false positives and unmatched expected incidents as misses. Verify that this substitution yields one of each. Report count agreement separately. |
