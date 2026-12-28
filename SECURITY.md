# Security policy

## Reporting

Use the **Report a vulnerability** form on the Security tab of this repository on GitHub. It is
private. Please do not open a public issue for a hole.

## Supported versions

Only the newest release gets fixes.

## What HMBI protects

- A person's events, tasks, documents and connected accounts. Another person's item is not
  found (404), not refused.
- Every request carries HMC's token, which HMBI checks itself on every route. It does not
  rely on a reverse proxy in front of it.
- Passwords and the bot token that HMBI stores are sealed in its database with a key from
  `SECRET_KEY`, and scrubbed from logs.
- Documents are sent to a hosted model only when the household has switched that on.
- Every outbound fetch goes through one guard: https only, public addresses only, checked again
  on every request.
- Unsafe requests need a header a foreign web page cannot send. Pages are served with a strict
  content security policy and cannot be framed.
- `/metrics` answers private callers, or a caller with the metrics token. A caller from the
  internet gets 404.

## What is accepted

- An administrator in HMC can see what HMC lets an administrator see, and approves who may use
  the Telegram bot.
- Source drop-ins are code. When an administrator turns them on, they run with the app's data and
  network. Install only ones you trust.
- A letter read from a connected school service may be shown to the school as read.
- Losing `SECRET_KEY` loses the sealed secrets; they must be entered again.
