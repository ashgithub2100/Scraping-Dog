# CivicPulse AI plan review

The strongest demo is one Jaipur incident whose advisory changes as better evidence arrives. Show the original notice, the affected area, and a later update that narrows the area or confirms restoration.

## Mistakes to fix

1. **Correct both scoring examples.** The verification example totals **91.25**, and the severity example totals **77.0**. Define how the 0–1 source weights feed the 0–100 verification scale, how missing inputs are handled, and where severity bands begin and end. Record the evidence behind each score and make unresolved critical contradictions a publication gate.
2. **Remove report growth from the severity formula.** Use it to prioritize investigation. Copies of the same notice can inflate report volume while the disruption stays the same. Label severity unknown if the available evidence cannot establish the impact.
3. **Separate verification, service status, and processing progress.** A verified incident can be scheduled, ongoing, or resolved. Internal stages such as `VERIFYING` and `ACTIONABLE` describe the pipeline. Define the follow-up for each outcome, including partial verification and a pending human review.
4. **Compare claims within the same time window and area.** A morning outage and a noon restoration notice can both be accurate. A maintenance notice can confirm the schedule while the actual interruption and restoration remain unconfirmed. Attribute syndicated copies to their original source when checking independence.
5. **Move publication decisions out of the recommendation agent.** Let the agent draft sourced advice. Have the backend apply publication rules for evidence freshness, location precision, critical conflicts, and material changes since the previous alert.
6. **Prepare for an empty live search.** Use a clearly labeled replay of a real public notice and a follow-up for the demo. Show a live scan separately, including how the dashboard distinguishes an empty result from failed source checks.

## Suggested additions

- **Claim-level evidence.** Store the supporting excerpt, URL, timestamp, and affected area for each key claim. A source can confirm which neighborhoods are affected while leaving the restoration time unknown.
- **Jaipur source registry.** Record the responsible authority, notice page, coverage area, and expected update cadence for each category. Check official notice pages directly and use Scrapingdog search to find other evidence. Test Hindi and English queries and alternate locality spellings. [Scrapingdog Google Search API documentation](https://www.scrapingdog.com/documentation/google-search-api/)
- **Freshness and map precision.** Show when the system last checked the sources and whether the affected area is a road segment, locality, or broader region. Use that precision to determine who should receive alerts.
- **Correction and restoration updates.** Recheck active incidents even when discovery finds nothing new. Route corrections and confirmed restoration updates to the original audience. Deduplicate notifications for the same incident update.
- **Small labeled evaluation set.** Include stale articles, syndicated copies, similar locality names, planned work, partial restoration, and failed scrapes. Track false alerts, missed incidents, duplicate alerts, and unsupported recommendations before tuning the weights.

## Recommended 24-hour scope

Pick one incident category based on which Jaipur authority publishes accessible notices and follow-up updates. Keep discovery, verification, and recommendation as distinct stages, and use a deterministic coordinator for state transitions and publication rules. Demo an incident card with supporting excerpts, an affected area, and one meaningful status change. Add the map and other categories after that flow works end to end.
