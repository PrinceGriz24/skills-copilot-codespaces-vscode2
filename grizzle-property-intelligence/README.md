# Grizzle Property Intelligence

Finds, ranks and tracks potential real estate deals for Grizzle Legacy Holdings LLC. First market: Currituck County, NC.

It needs only Python 3.9+, with nothing to install and no monthly cost. It never sends anything. You approve, and you send.

## Get your ranked list

```
cd grizzle-property-intelligence
python3 -m gpi scan
```

This writes two files to `data/`:

- `dashboard.html`: open it on a phone or computer.
- `leads.csv`: in Google Sheets, use File > Import.

To try it on made-up properties first:

```
python3 -m gpi --db data/demo/demo.sqlite scan --csv samples/parcels_fictional.csv
```

## Work a lead

| Step | Command |
|---|---|
| See everything on lead 12 | `python3 -m gpi show 12` |
| See recent valid sales like it | `python3 -m gpi comps 12` |
| Calculate a real maximum offer | `python3 -m gpi underwrite 12 --arv 220000 --repairs 35000 --basis "3 comps, contractor quote"` |
| Record who can legally sign | `python3 -m gpi verify-authority 12 --name "..." --role "Executor" --evidence "Letters testamentary, file no. ..."` |
| Draft a letter | `python3 -m gpi request 12 outreach` |
| Review and approve | `python3 -m gpi approvals`, then `python3 -m gpi approve 1` |
| Record that you sent it | `python3 -m gpi stage 12 contacted` |
| Request an offer | `python3 -m gpi request 12 offer --amount 120000` |
| Record attorney or title review | `python3 -m gpi record-review 12 --by "..."` |
| Load buyers and match them | `python3 -m gpi buyers-import buyers.csv`, then `python3 -m gpi match 12` |
| Stop all contact | `python3 -m gpi do-not-contact 12` |

## Rules the software enforces

- A possible estate cannot be contacted until you record who has legal authority.
- Offers need real comps and repair figures, a verified signer, and a price at or below the maximum.
- Contracts also need an attorney or title-company review.
- Buyer packages are blocked until the property is under contract. They offer your contract interest, not the property.
- Approvals must be typed by a person. Changing the numbers cancels an approved offer, and a new owner cancels every open approval.

## Know the limits

- **Flags are unverified.** "HEIRS" in an owner name is a reason to check the Clerk of Court's records, not proof of anything.
- **Screening numbers are not offers.** They scale tax value by the median sale-price-to-tax-value ratio of recent valid sales in the same town, and guess repairs from age. Use `comps`, then check condition and size yourself.
- **"Last transfer" is the latest deed**, which can be a family or trust transfer, not only a sale.
- **The county file is a snapshot.** Recent sales may be missing until the county posts a new one.

## Data source

- **Parcels, owners and values:** [NC OneMap](https://www.nconemap.gov/), which the state publishes for free use.
- **Deed dates, prices and valid-sale flags:** Currituck County's public [Tax Parcel Data Download](https://currituckcountync.gov/tax/tax-data/).

Counties may attach commercial-use limits to electronic GIS copies under [G.S. 132-10](https://ncleg.gov/EnactedLegislation/Statutes/HTML/BySection/Chapter_132/GS_132-10.html). Currituck's download page showed none when this was built. Have your attorney confirm, and check each new county's terms first.

Lead data includes real names and addresses. It stays in `data/`, which git ignores.

## Settings and tests

Price band, scoring weights and deal allowances are in `config.json`. To add counties: `"counties": ["Currituck", "Camden", "Pasquotank"]`. Those two will scan from NC OneMap, but deed dates and comps need a reader for each county's own file.

```
python3 -m unittest
```

This is a research tool, not legal advice or an appraisal. Have an NC real estate attorney review your contracts and process before your first outreach.
