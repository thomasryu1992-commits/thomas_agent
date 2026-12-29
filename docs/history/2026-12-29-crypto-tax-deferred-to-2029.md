# Crypto income tax moved to 2029: the dates in the allocation and rebalancing documents are corrected

- **What changed outside:** the National Assembly passed an Income Tax Act amendment on 2026-12-02 that moves the
  start of crypto income tax from 2027-01-01 to 2029-01-01. The rate (22%) and the 2.5M KRW deduction stay, and a
  net loss can be carried forward three years. Source: Financial News, 2026-12-02. The promulgated text was not read.
- **What was wrong here:** `TOTAL_ASSET_ALLOCATION_V0.1.md` §8 and `REBALANCING_PROPOSAL_V0.1.md` §2.5 said "from
  2027", and §8.6 asked for proof of holdings at 2026-12-31.
- **What the code did:** `rebalance.tax_kind` returns `tax_free` for BTC spot with no year check. Its comment said the
  year rule was the caller's to apply, and no caller applies one. Without the deferral the plan would have labelled a
  2027 BTC sale tax-free by mistake. With it the label is right through 2028. Only the comment changes.
- **Open:** the year rule is due before 2029-01-01. The reference date for the deemed acquisition price is reported as
  2028-12-31, from a bill and commentary only. Whether the CARF exchange of overseas exchange records still starts in
  2027 was not checked.
