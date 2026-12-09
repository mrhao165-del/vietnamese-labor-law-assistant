# Case Intake v1.1 development and holdout datasets

`case_intake_dev.jsonl` (`10` records) and `case_intake_holdout_draft.jsonl` (`12` records) contain
the raw user-message source, typed expected facts and candidate issues, metric metadata, and
human-review status for Release `v1.1`. Following external independent human review by `Trần Phú Hào`
(`10/10` PASS on dev; `8 PASS / 4 CORRECTED` on holdout) and live evaluation, every record is frozen
with `human_validated=true` and `review_status=PASS` (`frozen_final=true` in `metadata.json` and
`holdout_draft_metadata.json`).

Live opt-in measurements on `gemini-3.1-flash-lite` are stored under
`evaluation/results/decision_support/v1_1/` (`v1_1_live_intake_dev.json`,
`v1_1_live_intake_holdout.json`, and `offline_workflow_verification.json`).
