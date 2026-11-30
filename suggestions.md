# CivicPulse data audit

Reviewed the committed Jaipur scenario, evaluation labels, locality registry, synthetic history, and source-classification configuration on [main at 2299a27](https://github.com/ashgithub2100/Scraping-Dog/tree/2299a27e10015e51521bc614d4fd794010e0bce7). The review checks agreement between repository records and their stated evidence. The scenario is fictional. Geographic accuracy, live service status, and real-world source reliability were outside this check.

## Findings

| Priority | Record | Evidence and consequence | Suggested correction |
| --- | --- | --- | --- |
| High | Synthetic pages P6 and P7 | P6 says “since morning” but its extraction records 06:30. P7 says “this morning” but records 06:00. Neither page gives an exact start time. In particular, P6 appears to corroborate the precise time on P5 even though the resident never supplied it. | Preserve the date and the original phrase. Leave the exact start unknown unless supported by that page. Check the two pages independently before incident merging. |
| High | Source registry | Rules for utility and traffic-agency keywords match anywhere in the URL before publisher-domain rules run. An ordinary publisher writing about an agency can therefore receive the agency’s authority weight. | Assign authority using reviewed hostnames and, where necessary, specific paths on those hosts. Test that a news article mentioning a utility retains its publisher class. |
| Medium | Hindi extraction case E02 | The publication date, 30 November 2026, is a Monday. The text says service stopped Friday at 06:00 and calls Monday the second day. The label skips start-time scoring, leaving conflicting evidence inside a normal extraction case. | If Friday is intended, change the title and body to say fourth calendar day. If the second day is intended, change Friday to Sunday. Then label the supported start time, or explicitly designate this as a conflicting-date case. |
| Medium | Synthetic restoration page P14 | The source reports restoration in Sitapura at 09:25. Its extraction places 09:25 in `event_start` with `event_end: null`. P10 separately places the planned start at 09:00. Consumers reading the fields as an outage interval can mistake restoration time for onset. | Give the restoration observation its own effective time. Preserve the planned start separately and leave actual onset unknown unless confirmed. Test that the 09:25 update affects Sitapura alone. |
| Medium | Synthetic pages P1–P3 | The source material describes restoration by noon as an expectation. The extraction stores noon in `event_end` while marking the incident ongoing. The end timestamp alone cannot distinguish a forecast from a confirmed restoration. | Record an estimated restoration time separately from the observed end. Include a replay check after noon where the estimate expires and the last confirmed status stays visible. |

The page IDs refer to the [synthetic scenario](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/fixtures/scenarios/jaipur-synthetic.yaml). E02 is in the [evaluation cases](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/evals/cases.yaml). Publisher classification uses the [source registry](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/app/config/sources.yaml) and [matching order](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/app/services/sources.py).

## Coverage suggestions

- **Test source attribution with multiple sources in one stance case.** S01–S06 each supply one source. Add one fixture containing an original notice, a copy, and a later correction with distinct IDs. Reverse their order and require each judgment to retain the correct source and effective time.
- **Check the explicit hour in archive case E09.** The text gives 08:00 on 12 March 2024, but the case uses date-only scoring. Score the hour in E09 and keep E10 as the date-only archive example.
- **Regenerate the demo recordings after fixture edits.** Verify the corrected values in both the source YAML and replay output so the demo and evaluation use the same interpretation.

## Checks that passed

The gazetteer contains 55 records and 55 distinct locality IDs. All three synthetic history records reference an existing locality, and none ends before it starts. These are structural checks on the [gazetteer](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/app/data/jaipur_localities.json) and [history seed](https://github.com/ashgithub2100/Scraping-Dog/blob/2299a27/backend/app/data/demo_seed.json).
