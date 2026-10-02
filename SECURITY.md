# Security policy

## Reporting a vulnerability

Please do not open a public issue for security problems. Report them privately through
[GitHub private vulnerability reporting](https://github.com/picklens/picklens/security/advisories/new)
or by email to security@picklens.ai. Include steps to reproduce and the impact you see.

We acknowledge reports within three working days and keep you updated until a fix ships. We credit
reporters who want to be named.

## Scope

Of particular interest:

- bypassing API key checks, reaching `/admin` with a user key, or cross-site requests against the admin;
- making PickLens fetch private, local or reserved network addresses (SSRF, DNS rebinding, redirects);
- prompt injection that makes PickLens itself act on instructions found in fetched pages;
- leaking keys, personal data or another user's calls through the API, MCP endpoint or call journal.

## Site owners

If you run a website and want PickLens to stop reading it, write to the address above or open an issue.
We honour removal requests.
