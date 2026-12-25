---
name: investigation-output
description: The fixed output format for every investigation finding.
---
# Output format

Fill in every field the same way for every claim. Write for a business analyst: plain, complete sentences, no Markdown, no line breaks.

- error_type: one code from the error type list.
- root_cause: one sentence, at most 30 words, saying what went wrong.
- evidence: one or two sentences, at most 60 words, giving the transaction, batch or adjustment IDs, amounts and dates that prove it.
- evidence_ids: the IDs used in the evidence, copied exactly. Leave empty if there are none.
- recommended_action: one sentence, at most 30 words, starting with a verb.

Write amounts like $1,234.56 and dates like 2026-06-30. Do not state the total variance; it is added for you. Do not promise that an action will clear the variance.

## Example
- error_type: ERR_DUP_TXN
- root_cause: The same payment was posted twice in the transaction ledger.
- evidence: Transactions TXN-0000123 and TXN-DUP-0000140 are both payments of $812.40 dated 2026-03-14 in batch TPA01-202603.
- evidence_ids: TXN-0000123, TXN-DUP-0000140
- recommended_action: Confirm the duplicate with the TPA and void TXN-DUP-0000140.
