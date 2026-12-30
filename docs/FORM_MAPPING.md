# MRI request export · field mapping

**Design reference only.** The [public Massachusetts imaging form hosted by Aetna](https://www.aetna.com/content/dam/aetna/pdfs/aetnacom/healthcare-professionals/documents-forms/ma-ct-cta-mri-mra-prior-auth-form.pdf) identifies itself as GR-69749 (12-25). The [source manifest](../data/sources.json) records the retrieval date. This is a partial administrative mapping for the planned JSON export. No insurer has validated this format. The blank form supplies field names and does not establish documentation or coverage requirements.

## Pilot fields

Keep these existing JSON keys in the approved export. Match them to the following locations on page 1. Use only values documented in a synthetic source or explicitly corrected during human review.

| JSON key | Form location | Review check |
| --- | --- | --- |
| `health_plan` | §1 · plan name | Preserve the supplied name. Never infer a plan from a member number. |
| `member_id` | §1 · member identifier | Keep the full string, including leading zeroes. |
| `ordering_provider` | §2 · ordering physician’s name | Use the ordering provider as given. No inference of provider identifiers. |
| `facility` | §3 · facility name | Leave absent if unknown. Never substitute the referring office. |
| `exam` | §4 · exam selection | Reflect the already ordered MRI. Never select or recommend a study. |

Keep `order_id`, `patient_id` and `attachments` as local metadata. They have no direct target among these five fields. An internal patient identifier cannot stand in for a patient name or insurance member identifier. Policy citations, reviewer identity and audit events belong to the review record.

The rest of sections 1–4, including codes and provider identifiers, are outside this first mapping. Leave the clinical portions of sections 5–6 to the clinician. Do not generate reasons for a study or determine whether a patient qualifies.

## Acceptance checks for the reviewed export

- [Order 001](../data/synthetic/mri_order.json) retains `"000742"` as text. Its facility and exam stay distinct from the ordering provider.
- [Order 002](../data/synthetic/mri_order_no_facility.json) has no facility. Preserve the absence and flag it only when supported by the applicable policy. Do not infer a facility from another case.
- For conflicting values, show the sources and request human review. An edit creates a new version. Only the current human-approved version can be downloaded by its own office.
- Compare the export with the reviewed fields and mapped form locations. No automatic filing, PDF filling, insurer contact or eligibility determination.
