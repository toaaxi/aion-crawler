# Security policy

## Supported version

Only the latest state of the `main` branch receives fixes. This is a 0.x project maintained by one person, so no response time is promised.

## Report a vulnerability

Please do not open a public issue for a vulnerability.

1. Open the **Security** tab of this repository on GitHub.
2. Choose **Report a vulnerability**.
3. Describe the problem, the steps to reproduce it and the effect. Remove any key or personal data.

If the button is not there, open an issue that only says "security contact needed", without any detail.

## What counts

- A way to make the crawler reach a private or local address, except the known limit below
- A key that appears in an output, a log or a file
- A command executed from a URL, a search query or the content of a page
- A way around robots.txt, the pace or the refusal of a host

## Already known

- A public DNS name that points to a private address is not detected. The README lists this limit. Do not offer the tool as a service to people you do not trust.

## Good practice

- Keep keys in environment variables. Never commit them.
- `output/failures.jsonl` and `storage/` contain the URLs that you read. Check them before you share them.
