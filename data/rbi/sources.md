# RBI sources

The RBI documents ResolveIQ cites. The PDFs live in `data/raw/rbi/`, which is
git-ignored, so only this list is committed. Links are to rbi.org.in.

> **PDFs: to be downloaded in Stage 4 (RBI site CAPTCHA blocks automated download).**
> When that happens, open each PDF link in a browser, save it under the local
> file name given, and record its SHA-256 below (`sha256sum data/raw/rbi/*.pdf`).

| # | Document | Reference | Date | Local file |
|---|----------|-----------|------|------------|
| 1 | Reserve Bank – Integrated Ombudsman Scheme, 2021 | CEPD.PRD.No.S873/13.01.001/2021-22 | 12 Nov 2021 | `rbi_integrated_ombudsman_scheme_2021.pdf` |
| 2 | Harmonisation of Turn Around Time (TAT) and customer compensation for failed transactions using authorised Payment Systems | RBI/2019-20/67, DPSS.CO.PD No.629/02.01.014/2019-20 | 20 Sept 2019 | `rbi_tat_compensation_failed_txns_2019.pdf` |
| 3 | Customer Protection – Limiting Liability of Customers in Unauthorised Electronic Banking Transactions | RBI/2017-18/15, DBR.No.Leg.BC.78/09.07.005/2017-18 | 6 July 2017 | `rbi_customer_liability_unauthorised_txns_2017.pdf` |
| 4 | Reserve Bank – Integrated Ombudsman Scheme, 2026 | not recorded (in force 1 July 2026) | 2026 | `rbi_integrated_ombudsman_scheme_2026.pdf` |
| 5 | Reserve Bank of India (Commercial Banks - Responsible Business Conduct) Directions, 2025 | RBI/DOR/2025-26/170 (updated 1 Oct 2026) | 28 Nov 2025 | `rbi_commercial_banks_responsible_business_conduct_2025.pdf` |
| 6 | Reserve Bank of India (Commercial Banks – Credit Cards and Debit Cards: Issuance and Conduct) Directions, 2025 | RBI/DOR/2025-26/155 (updated 1 Oct 2026) | 28 Nov 2025 | `rbi_commercial_banks_credit_debit_cards_2025.pdf` |

> **Clause text for retrieval (Stage 4):** `config/rbi_clauses.yaml` holds short
> extracts. Docs 2 and 3 are verbatim from their HTML notification pages
> (read 29 Nov 2026). The Ombudsman scheme's clauses are only in the PDF, so
> those entries are paraphrases marked `verbatim: false`. Replace them with PDF
> text once the PDFs are downloaded.

## 4. Integrated Ombudsman Scheme, 2026

- FAQ page: <https://www.rbi.org.in/commonman/english/scripts/FAQs.aspx?Id=3407>
- Scheme PDF: <https://rbidocs.rbi.org.in/rdocs/content/pdfs/SCHEME16012026_A.pdf> (open in a browser; CAPTCHA)
- PDF status: downloaded. SHA-256: `f119574982a073819d2286c3d016ef10e1fbeebed8e23864e40e885d950901b6`
- **What we use it for:** the escalation route for complaints received from
  1 July 2026. It repealed the 2021 scheme (clause 20). The customer may go to
  the Ombudsman if unhappy with the reply, or with no reply after 30 days (or a
  longer time set by RBI, NPCI or card network rules), within the next 90 days
  (clause 10). Clauses 9, 10(1)(e)-(g) and 20 are quoted in `config/rbi_clauses.yaml`.
- **Which scheme a case gets:** `retrieve.py` uses the date the bank received
  the complaint (India time): before 1 July 2026, the 2021 scheme. Note that
  clause 20(2) itself speaks of complaints received under the 2021 scheme, that
  is, by the Ombudsman. Using the bank's date is this project's choice.

## 5. Responsible Business Conduct Directions, 2025

- Page: <https://www.rbi.org.in/Scripts/BS_ViewMasDirections.aspx?id=13140>
- PDF: <https://rbidocs.rbi.org.in/rdocs/notification/PDFs/170MD.PDF> (open in a browser; CAPTCHA)
- PDF status: downloaded, "Updated as on October 1, 2026". SHA-256: `7352c4e12185215788d22cbd53390ca86a13527fa74d5349590d8437aa4f01cb`
- **What we use it for:** fee and card replies. Paragraph 63(2) (compensate where
  the bank is at fault), 81(3) and 81(7) (service charges), 159, 160 and 209
  (minimum balance), 327 (loan fee disclosure) and 348(5) (nothing outside the
  Key Facts Statement, for retail and MSME term loans sanctioned from 1 Oct 2024).
  `clause_selection.py` picks the paragraph; all quotes were checked against the PDF.
- **Later:** paragraphs 64 to 76 (customer liability) are replaced for
  transactions from 1 January 2027. Not handled yet.

## 6. Credit Cards and Debit Cards Directions, 2025

- Page: <https://www.rbi.org.in/scripts/BS_ViewMasDirections.aspx?id=13155>
- PDF: <https://rbidocs.rbi.org.in/rdocs/notification/PDFs/155MD.PDF> (open in a browser; CAPTCHA)
- PDF status: downloaded, "Updated as on October 1, 2026". SHA-256: `912d4cafbc1c616d15d0801d98a9f174be5c5591ccc00147ee2afbececb4f2b3`
- **What we use it for:** a card charged twice, only once the complaint is past
  its resolution deadline (`RBI_RESOLUTION_DAYS`, 30 days from receipt): paragraph
  85 (the card issuer compensates for its own fault where the grievance is not
  redressed in time). Before that, only paragraph 63(2) of document 5 is cited.
  Only its first sentence is quoted: the rest still names the 2021 scheme.

## 1. Integrated Ombudsman Scheme, 2021

> Repealed from 1 July 2026. Kept for complaints received before that date.

- Notification page: <https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=12192&Mode=0>
- Scheme PDF: <https://rbidocs.rbi.org.in/rdocs/content/pdfs/RBIOS2021_121121.pdf>
- Amended text (later version on the same page): <https://rbidocs.rbi.org.in/rdocs/content/pdfs/RBIOS2021_121121_A.pdf>
- Amendments of 5 Aug 2022: <https://rbidocs.rbi.org.in/rdocs/content/pdfs/RBIOS2021_amendments05082022.pdf>
- PDF status: to be downloaded in Stage 4 (RBI site CAPTCHA blocks automated download). SHA-256: pending.
- **What we use it for:** it is the escalation route for complaints against
  RBI-regulated entities, and its ground for a complaint is "deficiency in
  service". It merged the Banking Ombudsman (2006), NBFC Ombudsman (2018) and
  Digital Transactions Ombudsman (2019) schemes. ResolveIQ's draft replies tell
  the customer they can escalate to cms.rbi.org.in if the bank doesn't resolve
  the complaint.

## 2. TAT and compensation for failed transactions (Sept 2019)

- Circular page: <https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=11693>
- PDF: <https://rbidocs.rbi.org.in/rdocs/notification/PDFs/CIRCULAR677EC931A7A65E4D99AA957D8E85BC0A2A.PDF>
- PDF status: to be downloaded in Stage 4 (RBI site CAPTCHA blocks automated download). SHA-256: pending.
- **What we use it for:** the auto-reversal deadlines and the per-day
  compensation owed on failed transactions (T = transaction date, calendar
  days). For example, ATM debited but cash not dispensed: reverse by T+5,
  then Rs 100 per day of delay. Failed UPI with the beneficiary not credited:
  reverse by T+1, then Rs 100 per day. `services/mock-bank/plant.py` implements
  these rules (`UPI_TAT_DAYS`, `ATM_TAT_DAYS`, `COMPENSATION_PER_DAY`).

## 3. Customer liability in unauthorised electronic transactions (July 2017)

- Circular page: <https://www.rbi.org.in/Scripts/NotificationUser.aspx?Id=11040>
- PDF: <https://rbidocs.rbi.org.in/rdocs/notification/PDFs/NOTI15D620D2C4D2CA4A33AABC928CA6204B19.PDF>
- PDF status: to be downloaded in Stage 4 (RBI site CAPTCHA blocks automated download). SHA-256: pending.
- **What we use it for:** fraud and unauthorised-debit complaints. The customer
  has zero liability when the bank is at fault, or when there is a third-party
  breach that the customer reports within 3 working days. Liability is limited
  for reports made in 4 to 7 working days. The bank must shadow-credit the
  amount within 10 working days of the report, and resolve the complaint
  within 90 days.
