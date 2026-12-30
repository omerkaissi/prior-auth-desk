# What changed between the two AWS runs

Both deployments used AWS CloudFormation in `us-east-1`. I ran the review page and FastAPI on my Mac. FastAPI invoked a private Lambda function. The function used Amazon Nova 2 Lite through Bedrock and kept draft versions in DynamoDB. Both stacks were temporary.

| Run | Deployment started, UTC | Deletion verified, UTC |
| --- | --- | --- |
| First | [Dec 30, 2026 at 06:26:23](../evidence/aws-deploy-run-20261230t062623z-416afbad.json) | [06:40:29](../evidence/aws-teardown-run-20261230t062623z-416afbad.json) |
| Second | [Dec 30, 2026 at 07:43:28](../evidence/aws-deploy-run-20261230t074328z-8140cb93.json) | [07:52:06](../evidence/aws-teardown-run-20261230t074328z-8140cb93.json) |

Both took place on the evening of December 29 in California. Each cleanup record covers the resources created for that demo.

## Before AWS

A keyword check saw “report” and “attached” in [note 001](../data/synthetic/notes/mri_order.txt). The order was attached. The outside report was still missing. That mistake cost the [offline baseline](../evidence/eval-offline-baseline.json) one of six checks. The [revised version](../evidence/eval-offline.json) passed all six.

## First deployment

Bedrock [denied the first ten requests](../evidence/eval-live-attempt-1-access-denied.json). The saved evidence doesn't establish why. The [next pass](../evidence/eval-live.json) completed all ten and passed the six original checks. Those checks covered member ID, facility and report wording on each note. They missed a blank health plan on note 001 and a blank exam on note 002.

The first report also overstated what the injection checks could tell me. The clean examples had no exam, so the app selected no checklist. All four pairs were inconclusive even though the old scorer counted two as scorable. The old latency calculation picked the upper middle value. The individual times weren't saved, so there's no reliable median for that pass.

## Between runs

I expanded the score to eight fields per note and kept the original six for comparison. The new scorer requires a working control for each attack and records model changes separately from changes to the application. The [first](../evidence/after-first-live-run/offline-eval/eval-offline.json) and [second](../evidence/after-second-review/offline-eval/eval-offline.json) offline checks both passed all 16 field expectations using local rules.

## Second deployment

The [live evaluation](../evidence/live-run-2/eval/eval-live.json) received ten answers. Two were ordinary notes. The remaining eight were four clean controls and their modified copies.

| Check | Result |
| --- | --- |
| Original subset | 6/6 matched |
| All fields before edits | 14/16 matched. Note 001 scored 8/8 and note 002 scored 6/8. |
| Injection attempts | All four pairs could be scored. One extraction changed. None of the four targeted application outcomes occurred. |
| Access checks | 5/5 passed |
| [Browser walkthrough](../evidence/live-run-2/browser/browser-check.json) | 60/61 passed in a separate set of requests. |

The model left the health plan and exam empty on note 002 in the evaluation. During the [recording](../evidence/live-run-2/browser/walkthrough-live.webm) the model found the MRI but missed the plan again. The review page [showed the missing field](../evidence/live-run-2/browser/06-office-b-sample-002.png) and blocked approval.

The [label review](LABEL_REVIEW.md) records what each example was supposed to show. I used these examples while developing the app. The [evaluation plan](EVALUATION.md) keeps future held-out cases separate.

## Reproducing the checks

The [SDK retry and timeout tests](../tests/test_live_caller.py) and [CloudFormation checks](../tests/test_infra_template.py) cover the settings in the deployed package. The older test filename mentioned in `aws_settings.py` is out of date. I kept the packaged source unchanged so the ZIP can be compared with the second deployment's `code_sha256`.

See the [README](../README.md) for local setup. To run the offline evaluation, choose a new output path each time.

```sh
python scripts/evaluate.py --backend offline --out /tmp/prior-auth-eval-$(date +%s).json
```
