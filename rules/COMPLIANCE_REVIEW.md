# Rule review worksheet

**This is not a compliance sign-off.** It records a desk check made on
2026-12-24 against public sources, partly secondary summaries, by an AI
assistant. A qualified compliance professional must confirm every line, decide
the open items and then approve each file with `src.tools.approve_rules`.

## Checked and applied (all make screening stricter or correct a citation)

| Item                                            | Change                                                       | Source                                                                                                                                                                      |
| ----------------------------------------------- | ------------------------------------------------------------ | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| FATF call for action: KP, IR, MM                | High risk everywhere                                         | [FATF](https://www.fatf-gafi.org/en/countries/black-and-grey-lists.html)                                                                                                    |
| FATF increased monitoring (18 countries)        | Adds risk, does not flag alone                               | same                                                                                                                                                                        |
| EU high risk third countries (26, including RU) | High risk for EU                                             | [Regulation (EU) 2026/83](https://eur-lex.europa.eu/legal-content/EN/TXT/PDF/?uri=OJ:L_202600083), [summary](https://www.smart-oversight.com/eu-high-risk-third-countries/) |
| UAE AML law                                     | Decree-Law 20 of 2018 was repealed by 10 of 2025             | [CMS](https://cms.law/en/are/legal-updates/operationalising-the-new-uae-aml-law-a-deep-dive-into-the-new-2025-executive-regulations)                                        |
| US disclosures                                  | Removed a claim of OFAC screening; reporting applies to cash | [31 CFR 1010.311](https://www.law.cornell.edu/cfr/text/31/1010.311)                                                                                                         |
| GB `sar_threshold`                              | Removed: unused, and no such legal threshold is known        | needs confirmation                                                                                                                                                          |

## Confirmed values

| Value            | Note                                                                                                                                                                           |
| ---------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| US 10,000 USD    | Law covers cash of more than this amount. The engine applies it to all payments at or above it, which is stricter.                                                             |
| SG 20,000 SGD    | The cash report duty found applies to precious stone and metal dealers ([MLaw](https://acd.mlaw.gov.sg/transaction-based-requirements)). Confirm what applies to your licence. |
| AE 55,000 AED    | Due diligence trigger for occasional transactions, not a cash report.                                                                                                          |
| GB high risk EDD | Since SI 2026/621, mandatory EDD is limited to FATF call for action countries ([legislation](https://www.legislation.gov.uk/uksi/2026/621/note/made)).                         |

## Open decisions (not changed, because they would loosen screening)

1. **US blocks SY.** The US comprehensive Syria programme ended on 2025-07-01
   (Executive Order 14312). Targeted sanctions remain.
2. **GB blocks SY, BY and RU; EU blocks SY.** These appear to be risk appetite
   choices rather than total legal bans. Confirm they are intended.
3. **GB cash threshold of 7,500 GBP** is below the statutory 10,000.
4. **GB, US and AE high risk lists** contain countries beyond the sources above.

## Gaps the rule files cannot fix

- **Sanctions screening is limited.** Applicants are screened against an OFAC
  format list you supply. Verified customers are not re-screened when the list
  changes, and AML counterparties and companies are not screened.
- Regional embargoes (Crimea, Donetsk, Luhansk) cannot be expressed with
  country codes.
- Daily and single transaction limits are internal policy, with no legal source
  checked. KYC tiers, `sar_threshold` and crypto thresholds are not enforced.
- The EU travel rule for crypto has no general 1,000 EUR threshold; that figure
  relates to self hosted wallet checks. Review before using the field.
- Not checked: age limits, data retention, and the EU AML Regulation due to
  apply from July 2027.
