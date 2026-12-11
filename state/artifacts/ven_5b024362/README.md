# GrantPilot

Offline-first grant proposal drafting for small and 1-person nonprofits.

## Architecture
- **Core**: Python stdlib-only logic for grant matching and rule-based compliance checking.
- **Web**: HTML5/CSS/JS frontend using native browser APIs.
- **Storage**: Persistent drafts stored in `localStorage` keys `grantpilot.draft.v1` and `grantpilot.checklist.v1`.

## Setup & Testing
To run the test suite, ensure Python 3.11+ is installed:
`python3 -m pytest tests/test_grantpilot.py`

## Disclaimer
Free Beta. No guarantee of funding, compliance, eligibility, or award. Verify funder guidelines; this is not legal or financial advice.

## Pricing
- **Free Beta**: Full feature set at $0.
- **Pro**: $29/mo (Notify-me interest test only).
- **Team**: $79/mo (Deferred).